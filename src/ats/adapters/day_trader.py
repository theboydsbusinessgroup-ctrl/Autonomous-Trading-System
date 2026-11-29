"""Read-only bridge from day-trader-skill JSON files into ATS domain models.

day-trader-skill (MIT, see third_party/day-trader-skill) runs as Claude skills
in .claude/skills/trader-*. Its scripts write JSON documents under trader/.
This module only parses those documents. It never imports or runs the skill
scripts and never talks to a broker.

Everything fails closed. A document that is not marked paper, an asset that is
not a US equity, a notional (dollar-amount) order, or any field that does not
parse raises DayTraderFormatError instead of producing a model.

Upstream trader-risk verdicts can veto an order but never approve one. Only
the ATS risk governor described in docs/RISK_POLICY.md can approve; until it
exists nothing here authorizes execution.
"""

from __future__ import annotations

import math
import re
from collections.abc import Mapping
from dataclasses import asdict, dataclass
from datetime import datetime, timezone
from decimal import Decimal, InvalidOperation
from typing import Any

from ats.domain.enums import AssetClass, RiskDecisionStatus, Side, TradingMode
from ats.domain.models import AuditEvent, Instrument, RiskDecision, TradeIntent

STRATEGY_PREFIX = "day-trader-skill"
# Same ticker rule as upstream trader-risk/check.py: 1-5 letters, optional
# one- or two-letter class suffix (BRK.B, BF-B). Crypto pairs and option
# symbols (BTCUSD, SPY1C450) do not match.
_SYMBOL = re.compile(r"[A-Z]{1,5}(?:[.\-][A-Z]{1,2})?")
_ORDER_CLASSES = ("", "simple", "bracket")
_SHARES = re.compile(r"\s*(\d+)\s+shares?\s*")
# Each probability is rounded to 4 places upstream, so three of them can sum
# to 1 +/- 0.00015. Anything further off means the document is not what it says.
_PROBABILITY_SUM_TOLERANCE = 0.001


class DayTraderFormatError(ValueError):
    """A day-trader-skill document is missing, malformed, or not paper-only."""


# --------------------------------------------------------------------- helpers


def _mapping(doc: Any, what: str) -> Mapping[str, Any]:
    if not isinstance(doc, Mapping):
        raise DayTraderFormatError(f"{what} must be a JSON object")
    return doc


def _require_creator(doc: Mapping[str, Any], expected: str, what: str) -> None:
    if doc.get("created_by") != expected:
        raise DayTraderFormatError(f"{what} must have created_by {expected!r}, got {doc.get('created_by')!r}")


def _require_paper(doc: Mapping[str, Any], what: str) -> None:
    if doc.get("paper") is not True:
        raise DayTraderFormatError(f"{what} is not marked paper: true; ATS accepts paper documents only")


def _decimal(value: Any, name: str) -> Decimal:
    if value is None or isinstance(value, bool):
        raise DayTraderFormatError(f"{name} is missing or not a number")
    if isinstance(value, float) and not math.isfinite(value):
        raise DayTraderFormatError(f"{name} must be finite")
    try:
        result = Decimal(str(value).strip())
    except (InvalidOperation, ValueError) as exc:
        raise DayTraderFormatError(f"{name} is not a number: {value!r}") from exc
    if not result.is_finite():
        raise DayTraderFormatError(f"{name} must be finite")
    return result


def _optional_decimal(value: Any, name: str) -> Decimal | None:
    return None if value is None else _decimal(value, name)


def _symbol(value: Any) -> str:
    if not isinstance(value, str) or not _SYMBOL.fullmatch(value.strip().upper()):
        raise DayTraderFormatError(f"symbol is not a US equity ticker: {value!r}")
    return value.strip().upper()


def _side(value: Any) -> Side:
    try:
        return Side(value)
    except ValueError as exc:
        raise DayTraderFormatError(f"side must be 'buy' or 'sell', got {value!r}") from exc


def _timestamp(value: Any, name: str) -> datetime:
    if not isinstance(value, str):
        raise DayTraderFormatError(f"{name} is missing")
    text = value.strip()
    if text.endswith("Z"):
        text = text[:-1] + "+00:00"
    try:
        parsed = datetime.fromisoformat(text)
    except ValueError as exc:
        raise DayTraderFormatError(f"{name} is not an ISO timestamp: {value!r}") from exc
    if parsed.tzinfo is None or parsed.utcoffset() is None:
        raise DayTraderFormatError(f"{name} must include a timezone")
    return parsed.astimezone(timezone.utc)


def _probability(value: Any, name: str) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value):
        raise DayTraderFormatError(f"{name} must be a number")
    if not 0.0 <= float(value) <= 1.0:
        raise DayTraderFormatError(f"{name} must be between 0 and 1, got {value!r}")
    return float(value)


def _count(value: Any, name: str, *, required: bool = True) -> int | None:
    if value is None and not required:
        return None
    if type(value) is not int or value < 0:
        raise DayTraderFormatError(f"{name} must be a nonnegative integer, got {value!r}")
    return value


# --------------------------------------------------------------------- orders


def intents_from_orders(
    doc: Any,
    *,
    timestamp: datetime | None = None,
    signal_strength: float = 0.0,
) -> list[TradeIntent]:
    """Turn a trader-budget orders.json document into ATS TradeIntents.

    The upstream document carries no signal strength, so it defaults to 0.0.
    Bracket take-profit prices have no TradeIntent field; they are checked for
    consistency with the stop and then left to the bracket order itself.
    """
    orders_doc = _mapping(doc, "orders document")
    _require_creator(orders_doc, "trader-budget", "orders document")
    _require_paper(orders_doc, "orders document")
    when = timestamp if timestamp is not None else _timestamp(orders_doc.get("created_at"), "created_at")

    orders = orders_doc.get("orders")
    if not isinstance(orders, list) or not orders:
        raise DayTraderFormatError("orders document has no orders")

    intents: list[TradeIntent] = []
    for index, raw in enumerate(orders):
        order = _mapping(raw, f"order #{index}")
        label = f"order #{index}"
        if order.get("notional") is not None:
            raise DayTraderFormatError(f"{label}: notional (dollar-amount) orders are not supported; use whole shares")
        quantity = _decimal(order.get("qty"), f"{label} qty")
        if quantity <= 0 or quantity != quantity.to_integral_value():
            raise DayTraderFormatError(f"{label}: qty must be a positive whole number of shares, got {quantity}")

        asset_class = order.get("asset_class")
        if asset_class not in (None, "us_equity"):
            raise DayTraderFormatError(f"{label}: asset_class must be 'us_equity', got {asset_class!r}")
        order_class_raw = order.get("order_class")
        if order_class_raw is not None and not isinstance(order_class_raw, str):
            raise DayTraderFormatError(f"{label}: order_class must be text, got {order_class_raw!r}")
        order_class = (order_class_raw or "").strip().lower()
        if order_class not in _ORDER_CLASSES:
            raise DayTraderFormatError(f"{label}: order_class must be simple or bracket, got {order_class_raw!r}")

        side = _side(order.get("side"))
        order_type = order.get("type")
        if order_type not in ("market", "limit"):
            raise DayTraderFormatError(f"{label}: type must be 'market' or 'limit', got {order_type!r}")
        limit_price = _optional_decimal(order.get("limit_price"), f"{label} limit_price")
        if order_type == "limit" and limit_price is None:
            raise DayTraderFormatError(f"{label}: limit order without limit_price")
        if order_type == "market" and limit_price is not None:
            raise DayTraderFormatError(f"{label}: market order must not carry limit_price")

        stop_price = _optional_decimal(order.get("stop_loss_stop_price"), f"{label} stop_loss_stop_price")
        take_profit = _optional_decimal(order.get("take_profit_limit_price"), f"{label} take_profit_limit_price")
        # TradeIntent has no take-profit field, so its own price checks never see this one.
        if take_profit is not None and take_profit <= 0:
            raise DayTraderFormatError(f"{label}: take_profit_limit_price must be positive, got {take_profit}")
        has_legs = stop_price is not None or take_profit is not None
        # Upstream treats an order with no order_class but with legs as a bracket.
        is_bracket = order_class == "bracket" or (order_class == "" and has_legs)
        if order_class == "simple" and has_legs:
            raise DayTraderFormatError(f"{label}: simple order must not carry stop or take-profit legs")
        if is_bracket and (stop_price is None or take_profit is None):
            raise DayTraderFormatError(f"{label}: bracket order needs both a stop and a take-profit")
        if is_bracket:
            low, high = (stop_price, take_profit) if side == Side.BUY else (take_profit, stop_price)
            if not low < high:
                raise DayTraderFormatError(f"{label}: stop {stop_price} and take-profit {take_profit} are on the wrong sides")
            if limit_price is not None and not low < limit_price < high:
                raise DayTraderFormatError(
                    f"{label}: limit {limit_price} must sit between the stop {stop_price} and take-profit {take_profit}"
                )

        plan = order.get("plan") if isinstance(order.get("plan"), Mapping) else {}
        setup = plan.get("setup") if isinstance(plan.get("setup"), str) and plan.get("setup") else "unknown"

        try:
            intents.append(
                TradeIntent(
                    instrument=Instrument(symbol=_symbol(order.get("symbol")), asset_class=AssetClass.EQUITY),
                    side=side,
                    quantity=quantity,
                    strategy=f"{STRATEGY_PREFIX}:{setup}",
                    signal_strength=signal_strength,
                    timestamp=when,
                    limit_price=limit_price,
                    stop_price=stop_price,
                )
            )
        except ValueError as exc:
            if isinstance(exc, DayTraderFormatError):
                raise
            raise DayTraderFormatError(f"{label}: {exc}") from exc
    return intents


# ----------------------------------------------------------------- risk report


@dataclass(frozen=True)
class UpstreamVerdict:
    """One trader-risk result. Upstream can veto an order but never approve one.

    ``passed`` and ``checked_quantity`` record what trader-risk said, for the
    audit trail and as an input to the ATS risk governor. ``veto`` is a
    REJECTED RiskDecision whenever trader-risk blocked the order or its result
    could not be read; it is None when trader-risk passed it. There is no
    APPROVED decision here on purpose: approval belongs to the ATS governor.
    """

    index: int
    symbol: str
    side: Side
    fingerprint: str | None
    passed: bool
    checked_quantity: Decimal | None
    reason: str
    veto: RiskDecision | None


def verdicts_from_risk_report(report: Any) -> list[UpstreamVerdict]:
    """Read a trader-risk risk.json document into UpstreamVerdicts.

    PASS with a whole share count gives passed=True and no veto. BLOCK, an
    unknown verdict, or a PASS whose quantity cannot be read gives a veto.
    """
    doc = _mapping(report, "risk report")
    _require_paper(doc, "risk report")
    results = doc.get("results")
    if not isinstance(results, list) or not results:
        raise DayTraderFormatError("risk report has no results")

    verdicts: list[UpstreamVerdict] = []
    for position, raw in enumerate(results):
        result = _mapping(raw, f"result #{position}")
        index = _count(result.get("index"), f"result #{position} index")
        symbol = _symbol(result.get("symbol"))
        side = _side(result.get("side"))
        upstream = result.get("verdict")
        fingerprint = result.get("fingerprint") if isinstance(result.get("fingerprint"), str) else None
        reasons = result.get("reasons") if isinstance(result.get("reasons"), list) else []

        amount = result.get("amount")
        match = _SHARES.fullmatch(amount) if isinstance(amount, str) else None
        quantity = Decimal(match.group(1)) if match else None
        whole_shares = quantity is not None and quantity > 0
        checks = {
            "paper": True,
            "upstream_pass": upstream == "PASS",
            "whole_shares": whole_shares,
            "ats_governor_approved": False,
        }

        if upstream == "PASS" and whole_shares:
            passed = True
            reason = "trader-risk PASS (advisory; only the ATS risk governor can approve)"
        elif upstream == "PASS":
            passed = False
            reason = f"trader-risk PASS but amount {amount!r} is not a whole share count"
        elif upstream == "BLOCK":
            passed = False
            reason = "trader-risk BLOCK: " + ("; ".join(str(r) for r in reasons) or "no reason given")
        else:
            passed = False
            reason = f"unknown trader-risk verdict {upstream!r}"

        veto = None if passed else RiskDecision(status=RiskDecisionStatus.REJECTED, reason=reason, checks=checks)
        verdicts.append(
            UpstreamVerdict(
                index=index,
                symbol=symbol,
                side=side,
                fingerprint=fingerprint,
                passed=passed,
                checked_quantity=quantity if whole_shares else None,
                reason=reason,
                veto=veto,
            )
        )
    return verdicts


# ---------------------------------------------------------------- time machine


@dataclass(frozen=True)
class TimeMachineSummary:
    """The headline numbers of a trader-timemachine replay (backtest only)."""

    symbol: str
    setup: str
    replays: int
    seed: int | None
    p_target: float
    p_stop: float
    p_neither: float
    verdict: str
    history_sessions: int | None
    history_triggered: int | None
    history_target: int | None
    history_stop: int | None
    history_close: int | None


def timemachine_summary(doc: Any) -> TimeMachineSummary:
    """Validate a trader-timemachine timemachine.json document and summarize it."""
    tm = _mapping(doc, "time machine document")
    _require_creator(tm, "trader-timemachine", "time machine document")
    plan = _mapping(tm.get("plan"), "time machine plan")
    mc = _mapping(tm.get("mc"), "time machine replay results")

    replays = _count(mc.get("replays"), "replays")
    if replays == 0:
        raise DayTraderFormatError("replays must be positive")
    p_target = _probability(mc.get("p_target"), "p_target")
    p_stop = _probability(mc.get("p_stop"), "p_stop")
    p_neither = _probability(mc.get("p_neither"), "p_neither")
    if abs(p_target + p_stop + p_neither - 1.0) > _PROBABILITY_SUM_TOLERANCE:
        raise DayTraderFormatError("p_target + p_stop + p_neither must add up to 1")

    verdict = tm.get("verdict")
    if not isinstance(verdict, str) or not verdict.strip():
        raise DayTraderFormatError("time machine document has no verdict")

    history = tm.get("history") if isinstance(tm.get("history"), Mapping) else {}
    seed = mc.get("seed")
    setup = plan.get("setup")
    return TimeMachineSummary(
        symbol=_symbol(plan.get("symbol")),
        setup=setup if isinstance(setup, str) and setup else "unknown",
        replays=replays,
        seed=seed if type(seed) is int else None,
        p_target=p_target,
        p_stop=p_stop,
        p_neither=p_neither,
        verdict=verdict.strip(),
        history_sessions=_count(history.get("sessions"), "history sessions", required=False),
        history_triggered=_count(history.get("triggered"), "history triggered", required=False),
        history_target=_count(history.get("target"), "history target", required=False),
        history_stop=_count(history.get("stop"), "history stop", required=False),
        history_close=_count(history.get("close"), "history close", required=False),
    )


def timemachine_audit_event(summary: TimeMachineSummary, *, timestamp: datetime) -> AuditEvent:
    """Record a replay summary as a BACKTEST audit event."""
    if not isinstance(timestamp, datetime) or timestamp.tzinfo is None or timestamp.utcoffset() is None:
        raise ValueError("timestamp must be a timezone-aware datetime")
    return AuditEvent(
        timestamp=timestamp,
        event_type="day_trader.timemachine",
        mode=TradingMode.BACKTEST,
        message=(
            f"{summary.symbol} {summary.setup}: target first {summary.p_target:.1%}, "
            f"stop first {summary.p_stop:.1%}, open at close {summary.p_neither:.1%} "
            f"over {summary.replays} replays. {summary.verdict}"
        ),
        data=asdict(summary),
    )
