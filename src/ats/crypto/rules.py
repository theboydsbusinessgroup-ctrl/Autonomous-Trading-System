"""Deterministic rules. Pure functions: same inputs, same answer, no I/O.

Order of authority: regime -> kills -> audit -> score -> strategy -> risk
governor (sizing) -> exits. A strategy can only propose an entry; the governor
can shrink or refuse it; exits never wait for anyone.
"""

from __future__ import annotations

from dataclasses import dataclass, field

from .fields import Audit, Candle, PoolSnap
from .settings import Settings

# ---------------------------------------------------------------- regime


def regime(
    s: Settings,
    btc_1h: float | None,
    sol_1h: float | None,
    btc_4h: float | None,
    sol_4h: float | None,
    fng: float | None,
    grads_1h: int | None = None,
) -> str:
    """GREEN, QUIET or RED. Missing BTC/SOL data = RED (fail closed)."""
    if None in (btc_1h, sol_1h, btc_4h, sol_4h):
        return "RED"
    if (
        btc_1h <= s.red_btc_1h_pct
        or sol_1h <= s.red_sol_1h_pct
        or btc_4h <= s.red_4h_pct
        or sol_4h <= s.red_4h_pct
        or (fng is not None and fng <= s.red_fng)
    ):
        return "RED"
    if grads_1h is not None and grads_1h < s.quiet_grads_1h:
        return "QUIET"
    return "GREEN"


# ---------------------------------------------------------------- kills / audit


def scanner_kill(s: Settings, p: PoolSnap, age_min: float) -> str | None:
    """First reason to drop a live pool, or None. Missing data kills."""
    if p.liquidity_usd is None:
        return "no data: liquidity"
    if p.liquidity_usd < s.min_liquidity_usd:
        return f"liq ${p.liquidity_usd:,.0f}"
    if age_min < s.min_pool_age_min:
        return "pool too young"
    if age_min > s.max_pool_age_min:
        return "pool too old for meme strats"
    if p.h1_change_pct is not None and p.h1_change_pct > s.max_h1_change_pct:
        return f"+{p.h1_change_pct:.0f}% in 1h, too late"
    return None


def audit_fail(s: Settings, a: Audit) -> str | None:
    checks = [
        (a.rugged, lambda v: v is False, "rugged"),
        (a.mint_revoked, lambda v: v is True, "mint not revoked"),
        (a.freeze_revoked, lambda v: v is True, "freeze not revoked"),
        (a.transfer_fee, lambda v: v is False, "transfer fee"),
        (a.transfer_hook, lambda v: v is False, "transfer hook"),
        (a.permanent_delegate, lambda v: v is False, "permanent delegate"),
        (a.non_transferable, lambda v: v is False, "non-transferable"),
        (a.lp_locked_pct, lambda v: v >= s.min_lp_locked_pct, "LP not locked"),
        (a.top10_ex_pool_pct, lambda v: v <= s.max_top10_pct, "top 10 too concentrated"),
        (a.creator_pct, lambda v: v <= s.max_dev_pct, "dev holds too much"),
        (a.insiders_pct, lambda v: v <= s.max_insiders_pct, "insiders hold too much"),
    ]
    for value, ok, reason in checks:
        if value is None:
            return f"no data: {reason}"
        if not ok(value):
            return reason
    return None


# ---------------------------------------------------------------- score


def clamp(x: float, lo: float = 0.0, hi: float = 1.0) -> float:
    return max(lo, min(hi, x))


def score(s: Settings, p: PoolSnap) -> tuple[int, dict]:
    """0..100 from public pool stats. Parts logged so every no is explainable."""
    alive = clamp((p.vol_h1 or 0) / s.alive_vol_1h_usd)
    organic = clamp((p.buyers_h1 or 0) / s.organic_buyers_1h)
    if p.sellers_h1 is not None and p.buyers_h1 is not None and p.sellers_h1 > p.buyers_h1:
        organic *= 0.5
    if p.buys_m5 and p.sells_m5 is not None:
        r = p.sells_m5 / p.buys_m5
        flush = 1.0 if r <= 1 else (0.5 if r <= s.flush_ratio else 0.0)
    else:
        flush = 0.0
    chase = clamp((p.h1_change_pct or 0) / s.chase_h1_pct)
    total = round(100 * (alive + organic + flush + (1 - chase)) / 4)
    return total, {"alive": alive, "organic": organic, "flush": flush, "chase": chase}


# ---------------------------------------------------------------- strategies on candles


@dataclass(frozen=True)
class Entry:
    strat: str
    limit_price: float
    size_mult: float = 1.0
    tp_x: float | None = None
    trail_pct: float | None = None
    timeout_h: float | None = None
    stop_to_entry_after: float | None = None  # e.g. 0.20 -> move stop to entry at +20%


def _vol(cs: list[Candle]) -> float:
    return sum(c.volume for c in cs)


def strat_dip(s: Settings, cs: list[Candle], i: int, pool_start: int) -> Entry | None:
    """First -dip% pullback after a real first impulse (at least impulse_x)."""
    age_min = (cs[i].ts - pool_start) / 60
    if not (s.min_pool_age_min <= age_min <= s.max_pool_age_min):
        return None
    hist = cs[: i + 1]
    first_open = cs[0].open
    last60 = hist[-12:]
    high60 = max(c.high for c in last60)
    high10 = max(c.high for c in hist[-2:])
    if high60 < s.impulse_x * first_open:
        return None
    if _vol(last60) < s.alive_vol_1h_usd:
        return None
    # chase filter: not already up past the late line within the hour
    if last60[0].open > 0 and (cs[i].close / last60[0].open - 1) * 100 > s.max_h1_change_pct:
        return None
    limit = high10 * (1 - s.dip_pct / 100)
    if limit < high60 * (1 - s.crash_pct / 100):
        return None
    return Entry("dip", limit)


def strat_trend(s: Settings, cs: list[Candle], i: int, pool_start: int) -> Entry | None:
    """Slow trend in an older, liquid coin: higher than 1/2/3h ago, no spike candle."""
    if (cs[i].ts - pool_start) / 60 < 120 or i < 36:
        return None
    last12 = cs[i - 11 : i + 1]
    if _vol(last12) < 500_000:
        return None
    px = cs[i].close
    if not (px > cs[i - 12].close and px > cs[i - 24].close and px > cs[i - 36].close):
        return None
    if max(abs(c.close / c.open - 1) for c in last12 if c.open > 0) > 0.15:
        return None
    low60 = min(c.low for c in last12)
    if px > low60 * 1.05:
        return None
    return Entry("trend", px, tp_x=1.5, trail_pct=20, timeout_h=6, stop_to_entry_after=0.20)


def strat_wave(s: Settings, cs: list[Candle], i: int, pool_start: int) -> Entry | None:
    """Second wave: a 3x run 6-48h ago that faded 50%+, now reclaiming with volume."""
    if i < 12 * 12:
        return None
    window = cs[max(0, i - 576) : i - 72]  # 48h..6h ago
    if not window:
        return None
    w_high = max(c.high for c in window)
    w_low = min(c.low for c in cs[max(0, i - 576) : i - 72])
    if w_high < 3 * w_low:
        return None
    recent = cs[i - 72 : i + 1]
    if min(c.low for c in recent) > w_high * 0.5:
        return None
    ma4h = sum(c.close for c in cs[i - 47 : i + 1]) / 48
    vol1h = _vol(cs[i - 11 : i + 1])
    avg_h = _vol(cs[i - 143 : i + 1]) / 12
    px = cs[i].close
    if px <= ma4h or vol1h < 2 * avg_h or vol1h < s.alive_vol_1h_usd:
        return None
    if w_high < px * 1.5:
        return None
    tp = min(s.tp_x, w_high / px)
    high10 = max(c.high for c in cs[i - 1 : i + 1])
    return Entry("wave", high10 * (1 - s.dip_pct / 100), tp_x=tp)


def strat_breakout(s: Settings, cs: list[Candle], i: int, pool_start: int) -> Entry | None:
    """Research only: buy a close above the prior 60-min high on rising volume."""
    age_min = (cs[i].ts - pool_start) / 60
    if not (20 <= age_min <= s.max_pool_age_min) or i < 13:
        return None
    prior = cs[i - 12 : i]
    if cs[i].close <= max(c.high for c in prior):
        return None
    if _vol(cs[i - 11 : i + 1]) < s.alive_vol_1h_usd or cs[i].volume < 2 * (_vol(prior) / 12):
        return None
    if (cs[i].close / cs[i - 12].close - 1) * 100 > s.max_h1_change_pct:
        return None
    return Entry("breakout", cs[i].close)


STRATS = {"dip": strat_dip, "trend": strat_trend, "wave": strat_wave, "breakout": strat_breakout}


def apply_red(e: Entry | None) -> Entry | None:
    """RED market: half size, quicker take, tighter trail, shorter clock."""
    if e is None:
        return None
    return Entry(e.strat, e.limit_price, e.size_mult * 0.5, 1.5, 20, 1.5, e.stop_to_entry_after)


# ---------------------------------------------------------------- risk governor


@dataclass
class Book:
    equity: float
    cash: float
    peak_equity: float
    day_start_equity: float
    open_positions: int = 0
    trades_today: int = 0
    halted: str | None = None  # kill switch reason


def size_order(s: Settings, b: Book, e: Entry, score_value: int, liquidity_usd: float | None) -> tuple[float, str]:
    """Dollars to spend, or (0, reason). Authoritative: strategies can't override."""
    if b.halted:
        return 0.0, f"halted: {b.halted}"
    if liquidity_usd is None:
        return 0.0, "no data: liquidity"
    if b.equity <= b.peak_equity * (1 - s.max_drawdown_pct / 100):
        b.halted = "max drawdown"
        return 0.0, "halted: max drawdown"
    if b.equity <= b.day_start_equity * (1 - s.daily_loss_stop_pct / 100):
        return 0.0, "daily loss stop"
    if b.open_positions >= s.max_open_positions:
        return 0.0, "max open positions"
    if b.trades_today >= s.max_trades_day:
        return 0.0, "max trades today"
    if score_value < s.min_score:
        return 0.0, f"score {score_value}"
    risk_usd = b.equity * s.risk_per_trade_pct / 100
    size = risk_usd / (s.stop_pct / 100)
    if score_value < s.full_size_score:
        size *= 0.5
    size *= e.size_mult
    size = min(size, liquidity_usd * s.max_pool_pct / 100, s.max_ticket_usd, b.cash)
    size = round(size, 2)
    if size < s.min_ticket_usd:
        return 0.0, "under min ticket"
    return size, "ok"


# ---------------------------------------------------------------- exits


@dataclass
class Position:
    strat: str
    entry_px: float
    usd_in: float
    opened_ts: int
    tokens: float
    stop_px: float
    tp_x: float
    trail_pct: float
    timeout_h: float
    stop_to_entry_after: float | None
    peak_px: float = 0.0
    tp_done: bool = False
    realized_usd: float = 0.0
    fills: list = field(default_factory=list)


def open_position(
    s: Settings, e: Entry, fill_px: float, usd: float, ts: int, tokens: float | None = None
) -> Position:
    """fill_px is the market price the stop/take are measured from; tokens
    already net of fees and slippage when the paper cost model is used."""
    return Position(
        strat=e.strat,
        entry_px=fill_px,
        usd_in=usd,
        opened_ts=ts,
        tokens=tokens if tokens is not None else usd / fill_px,
        stop_px=fill_px * (1 - s.stop_pct / 100),
        tp_x=e.tp_x or s.tp_x,
        trail_pct=e.trail_pct or s.trail_pct,
        timeout_h=e.timeout_h or s.timeout_h,
        stop_to_entry_after=e.stop_to_entry_after,
        peak_px=fill_px,
    )


def step_exits(s: Settings, p: Position, c: Candle) -> list[tuple[str, float, float]]:
    """Walk one candle. Returns [(reason, fraction_of_remaining, price)].

    Pessimistic intrabar order: the stop is checked before any take or new
    peak inside the same candle, so a candle that touches both counts as a stop.
    """
    out: list[tuple[str, float, float]] = []
    trail_line = p.peak_px * (1 - p.trail_pct / 100) if p.tp_done else None
    line = max(p.stop_px, trail_line or 0.0)
    if c.low <= line:
        px = min(c.open, line)  # gap through the line fills at the open
        if c.close < px:
            px = c.close  # dumping candle: assume we only got out at its close
        out.append(("trail" if trail_line and trail_line >= p.stop_px else "stop", 1.0, px))
        return out
    if not p.tp_done and c.high >= p.entry_px * p.tp_x:
        out.append(("take", s.tp_sell_pct / 100, p.entry_px * p.tp_x))
        p.tp_done = True
    p.peak_px = max(p.peak_px, c.high)
    if p.stop_to_entry_after and p.peak_px >= p.entry_px * (1 + p.stop_to_entry_after):
        p.stop_px = max(p.stop_px, p.entry_px)
    held_h = (c.ts + 300 - p.opened_ts) / 3600
    if held_h >= p.timeout_h and c.close < p.entry_px * (1 + s.timeout_gain_pct / 100) and not p.tp_done:
        out.append(("dead money", 1.0, c.close))
    return out
