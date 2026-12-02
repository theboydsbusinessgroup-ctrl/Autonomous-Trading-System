"""Replay the rules on real 5-minute candles, with costs, and judge honestly.

What makes this stricter than a chart replay:
- fees, slippage and price impact on both sides (paper.py)
- pessimistic intrabar order: stop before take inside the same candle
- limit entries only fill if a later candle trades through the limit
- one entry per pool (no re-buying the same coin to recover a loss)
- a random-entry baseline with the same exits: a strategy that cannot beat
  random entries on the same coins has no edge, whatever its win rate
- chronological split: first half vs second half of trades (out-of-sample)
- bootstrap confidence interval on the average trade
"""

from __future__ import annotations

import random
import statistics
from dataclasses import dataclass, asdict

from .fields import Candle
from .paper import buy_fill, sell_fill
from .rules import STRATS, Book, Entry, open_position, size_order, step_exits
from .settings import Settings

PENDING_CANDLES = 6  # an unfilled limit waits 30 minutes, then is dropped
REF_USD = 10.0


@dataclass
class Trade:
    pool: str
    name: str
    strat: str
    entry_ts: int
    exit_ts: int
    entry_px: float
    ret: float  # net return on the position, after all costs (0.10 = +10%)
    exit_reason: str
    peak_x: float


def _close_out(s: Settings, pos, px: float, frac: float, liq: float) -> float:
    tokens = pos.tokens * frac
    pos.tokens -= tokens
    return sell_fill(s, px, tokens, liq)


def simulate_pool(
    s: Settings,
    pool: str,
    name: str,
    cs: list[Candle],
    strats: tuple[str, ...] = ("wave", "dip", "trend"),
    entry_fn=None,
    liq_assumed: float | None = None,
) -> Trade | None:
    """At most one trade per pool. entry_fn overrides strategies (baseline)."""
    if len(cs) < 14:
        return None
    liq = liq_assumed or s.min_liquidity_usd
    start = cs[0].ts
    pending: Entry | None = None
    pending_left = 0
    pending_high60 = 0.0
    pos = None
    proceeds = 0.0
    for i, c in enumerate(cs):
        if pos is None:
            if pending is not None:
                if c.open < pending_high60 * (1 - s.crash_pct / 100):
                    pending = None
                elif c.low <= pending.limit_price:
                    px = min(pending.limit_price, c.open)
                    _, tokens = buy_fill(s, px, REF_USD, liq)
                    pos = open_position(s, pending, px, REF_USD, c.ts, tokens)
                    # the fill candle itself can still stop us out
                    if c.low <= pos.stop_px:
                        proceeds += _close_out(s, pos, pos.stop_px, 1.0, liq)
                        return Trade(pool, name, pos.strat, c.ts, c.ts, px, proceeds / REF_USD - 1, "stop", 1.0)
                    continue
                else:
                    pending_left -= 1
                    if pending_left <= 0:
                        pending = None
                if pending is None and entry_fn is not None:
                    return None
                continue
            e = None
            if entry_fn is not None:
                e = entry_fn(s, cs, i, start)
            else:
                for name_ in strats:
                    e = STRATS[name_](s, cs, i, start)
                    if e:
                        break
            if e:
                pending, pending_left = e, PENDING_CANDLES
                pending_high60 = max(x.high for x in cs[max(0, i - 11) : i + 1])
            continue
        for reason, frac, px in step_exits(s, pos, c):
            proceeds += _close_out(s, pos, px, frac, liq)
            if frac >= 1.0 or pos.tokens <= 1e-18:
                return Trade(
                    pool, name, pos.strat, pos.opened_ts, c.ts, pos.entry_px,
                    proceeds / REF_USD - 1, reason, pos.peak_px / pos.entry_px,
                )
    if pos is not None:  # still open at the end of data: mark to last close
        proceeds += _close_out(s, pos, cs[-1].close, 1.0, liq)
        return Trade(pool, name, pos.strat, pos.opened_ts, cs[-1].ts, pos.entry_px,
                     proceeds / REF_USD - 1, "end of data", pos.peak_px / pos.entry_px)
    return None


def random_entry_factory(seed: int):
    rng = random.Random(seed)

    def entry(s: Settings, cs: list[Candle], i: int, start: int) -> Entry | None:
        age = (cs[i].ts - start) / 60
        if age < s.min_pool_age_min or age > s.max_pool_age_min:
            return None
        if sum(c.volume for c in cs[max(0, i - 11) : i + 1]) < s.alive_vol_1h_usd:
            return None
        if rng.random() < 0.08:
            return Entry("random", cs[i].close)
        return None

    return entry


# ---------------------------------------------------------------- stats


def stats(trades: list[Trade], seed: int = 7) -> dict:
    if not trades:
        return {"n": 0}
    r = [t.ret for t in trades]
    wins = [x for x in r if x > 0]
    losses = [x for x in r if x <= 0]
    rng = random.Random(seed)
    boots = sorted(statistics.fmean(rng.choices(r, k=len(r))) for _ in range(2000))
    return {
        "n": len(r),
        "win_rate": len(wins) / len(r),
        "avg": statistics.fmean(r),
        "median": statistics.median(r),
        "avg_win": statistics.fmean(wins) if wins else 0.0,
        "avg_loss": statistics.fmean(losses) if losses else 0.0,
        "profit_factor": (sum(wins) / -sum(losses)) if losses and sum(losses) < 0 else float("inf"),
        "ci90_avg": (boots[100], boots[1899]),
        "best": max(r),
        "worst": min(r),
    }


def portfolio(s: Settings, trades: list[Trade], start_cash: float = 100.0) -> dict:
    """Run trades in time order through the real risk governor (sizes, caps,
    max open, daily loss stop, drawdown halt). Score is unknown in a candle
    replay, so every trade is treated as a full-score pass (optimistic on
    count, but the governor's dollar caps still apply)."""
    b = Book(equity=start_cash, cash=start_cash, peak_equity=start_cash, day_start_equity=start_cash)
    open_: list[tuple[int, float, float]] = []  # (exit_ts, usd_in, ret)
    curve = [start_cash]
    day = None
    taken = skipped = 0
    for t in sorted(trades, key=lambda x: x.entry_ts):
        # settle positions that closed before this entry
        for ex in [o for o in open_ if o[0] <= t.entry_ts]:
            open_.remove(ex)
            b.cash += ex[1] * (1 + ex[2])
            b.equity += ex[1] * ex[2]
            b.peak_equity = max(b.peak_equity, b.equity)
            b.open_positions -= 1
            curve.append(b.equity)
        d = t.entry_ts // 86400
        if d != day:
            day, b.day_start_equity, b.trades_today = d, b.equity, 0
        usd, _ = size_order(s, b, Entry(t.strat, t.entry_px), 100, s.min_liquidity_usd)
        if usd <= 0:
            skipped += 1
            continue
        taken += 1
        b.cash -= usd
        b.open_positions += 1
        b.trades_today += 1
        open_.append((t.exit_ts, usd, t.ret))
    for ex in sorted(open_):
        b.equity += ex[1] * ex[2]
        b.peak_equity = max(b.peak_equity, b.equity)
        curve.append(b.equity)
    peak, mdd = curve[0], 0.0
    for v in curve:
        peak = max(peak, v)
        mdd = max(mdd, (peak - v) / peak)
    return {
        "start": start_cash,
        "end": round(b.equity, 2),
        "return_pct": round((b.equity / start_cash - 1) * 100, 2),
        "max_drawdown_pct": round(mdd * 100, 2),
        "taken": taken,
        "skipped_by_governor": skipped,
        "halted": b.halted,
    }


def evaluate(s: Settings, data: list[tuple[str, str, list[Candle]]], strats=("wave", "dip", "trend")) -> dict:
    strat_trades = [t for p, n, cs in data if (t := simulate_pool(s, p, n, cs, strats))]
    baseline = []
    for seed in range(5):
        fn = random_entry_factory(seed)
        baseline += [t for p, n, cs in data if (t := simulate_pool(s, p, n, cs, entry_fn=fn))]
    ordered = sorted(strat_trades, key=lambda t: t.entry_ts)
    half = len(ordered) // 2
    by_strat = {}
    for name in sorted({t.strat for t in strat_trades}):
        by_strat[name] = stats([t for t in strat_trades if t.strat == name])
    exits = {}
    for t in strat_trades:
        exits[t.exit_reason] = exits.get(t.exit_reason, 0) + 1
    return {
        "pools": len(data),
        "strategy": stats(strat_trades),
        "by_strat": by_strat,
        "exit_reasons": exits,
        "first_half": stats(ordered[:half]),
        "second_half": stats(ordered[half:]),
        "random_baseline": stats(baseline),
        "portfolio_100": portfolio(s, strat_trades),
        "trades": [asdict(t) for t in ordered],
    }
