"""Raw provider JSON -> typed snapshots. A key that is not in the sample is None.

Mappings were checked against real answers (GeckoTerminal, RugCheck) on
2026-12-02. Missing data is never treated as a pass: checks downstream read
None as "no data" and fail closed.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from typing import Any


def _f(x: Any) -> float | None:
    try:
        return None if x is None else float(x)
    except (TypeError, ValueError):
        return None


def _get(d: Any, *path: str) -> Any:
    for p in path:
        if not isinstance(d, dict):
            return None
        d = d.get(p)
    return d


@dataclass(frozen=True)
class Candle:
    ts: int  # unix seconds, candle open
    open: float
    high: float
    low: float
    close: float
    volume: float  # USD


def parse_ohlcv(payload: Any) -> list[Candle]:
    rows = _get(payload, "data", "attributes", "ohlcv_list") or []
    out = []
    for r in rows:
        if not isinstance(r, list) or len(r) < 6:
            continue
        vals = [_f(v) for v in r[:6]]
        if any(v is None for v in vals) or vals[2] <= 0 or vals[3] <= 0:
            continue
        out.append(Candle(int(vals[0]), vals[1], vals[2], vals[3], vals[4], vals[5]))
    out.sort(key=lambda c: c.ts)  # Gecko returns newest first
    return clean_candles(out)


WICK_MAX = 3.0
DUST_USD = 100.0


def clean_candles(cs: list[Candle]) -> list[Candle]:
    """Remove prices nobody could trade at.

    - an open more than 3x away from the previous close is a bad print: use
      the previous close (pulled-liquidity pools print absurd prices)
    - a candle with under $100 of volume has no tradeable wick: high/low = body
    - otherwise a wick beyond 3x the body is clipped to 3x
    - a close 20x above the previous close (or a dust candle's 20x drop)
      keeps the previous close
    Left alone, these fake 100,000x peaks and impossible stop fills.
    """
    out: list[Candle] = []
    for c in cs:
        o, cl = c.open, c.close
        if out:
            prev = out[-1].close
            if o > 3 * prev or o < prev / 3:
                o = prev
            if cl > 20 * prev or (c.volume < DUST_USD and cl < prev / 20):
                cl = prev  # a 20x close in 5 minutes is a drained-pool print
        top, bot = max(o, cl), min(o, cl)
        if c.volume < DUST_USD:
            hi, lo = top, bot
        else:
            hi, lo = min(c.high, top * WICK_MAX), max(c.low, bot / WICK_MAX)
        out.append(Candle(c.ts, o, max(hi, top), min(lo, bot), cl, c.volume))
    return out


@dataclass(frozen=True)
class PoolSnap:
    pool: str
    name: str
    mint: str | None
    dex: str | None
    created_at: datetime | None
    price_usd: float | None
    liquidity_usd: float | None
    h1_change_pct: float | None
    vol_m5: float | None
    vol_h1: float | None
    buys_m5: int | None
    sells_m5: int | None
    buyers_h1: int | None
    sellers_h1: int | None


def parse_gecko_pool(item: dict) -> PoolSnap:
    a = item.get("attributes", {})
    base = _get(item, "relationships", "base_token", "data", "id")
    created = a.get("pool_created_at")
    tx5 = _get(a, "transactions", "m5") or {}
    tx1 = _get(a, "transactions", "h1") or {}

    def _i(x: Any) -> int | None:
        v = _f(x)
        return None if v is None else int(v)

    return PoolSnap(
        pool=a.get("address") or "",
        name=a.get("name") or "",
        mint=base.split("_", 1)[1] if isinstance(base, str) and "_" in base else None,
        dex=_get(item, "relationships", "dex", "data", "id"),
        created_at=datetime.fromisoformat(created.replace("Z", "+00:00")) if created else None,
        price_usd=_f(a.get("base_token_price_usd")),
        liquidity_usd=_f(a.get("reserve_in_usd")),
        h1_change_pct=_f(_get(a, "price_change_percentage", "h1")),
        vol_m5=_f(_get(a, "volume_usd", "m5")),
        vol_h1=_f(_get(a, "volume_usd", "h1")),
        buys_m5=_i(tx5.get("buys")),
        sells_m5=_i(tx5.get("sells")),
        buyers_h1=_i(tx1.get("buyers")),
        sellers_h1=_i(tx1.get("sellers")),
    )


@dataclass(frozen=True)
class Audit:
    mint_revoked: bool | None
    freeze_revoked: bool | None
    lp_locked_pct: float | None  # for the pool we trade
    top10_ex_pool_pct: float | None
    creator_pct: float | None
    insiders_pct: float | None
    transfer_fee: bool | None
    transfer_hook: bool | None
    permanent_delegate: bool | None
    non_transferable: bool | None
    rugged: bool | None
    danger_risks: tuple[str, ...]


def parse_rugcheck(report: Any, pool: str) -> Audit:
    if not isinstance(report, dict):
        return Audit(None, None, None, None, None, None, None, None, None, None, None, ())
    supply = _f(_get(report, "token", "supply"))
    markets = report.get("markets") or []
    pool_accounts = {pool}
    lp_pct = None
    for m in markets:
        if m.get("pubkey") == pool:
            lp_pct = _f(_get(m, "lp", "lpLockedPct"))
        for k in ("liquidityA", "liquidityB"):
            if m.get(k):
                pool_accounts.add(m[k])
    holders = report.get("topHolders")
    top10 = None
    if isinstance(holders, list):
        people = [h for h in holders if h.get("owner") not in pool_accounts and h.get("address") not in pool_accounts]
        top10 = sum(_f(h.get("pct")) or 0.0 for h in people[:10])
    cbal = _f(report.get("creatorBalance"))
    creator_pct = (cbal / supply * 100) if (cbal is not None and supply) else None
    nets = report.get("insiderNetworks")
    insiders = None
    if isinstance(nets, list) and supply:
        insiders = sum(_f(n.get("currentHolding")) or 0.0 for n in nets) / supply * 100
    elif nets is None and "insiderNetworks" in report:
        insiders = 0.0
    ext = report.get("token_extensions") or {}
    fee = _f(_get(report, "transferFee", "pct"))
    return Audit(
        mint_revoked=report.get("mintAuthority") is None if "mintAuthority" in report else None,
        freeze_revoked=report.get("freezeAuthority") is None if "freezeAuthority" in report else None,
        lp_locked_pct=lp_pct,
        top10_ex_pool_pct=top10,
        creator_pct=creator_pct,
        insiders_pct=insiders,
        transfer_fee=(fee is not None and fee > 0) or bool(ext.get("transferFeeConfig")),
        transfer_hook=bool(ext.get("transferHook")),
        permanent_delegate=bool(ext.get("permanentDelegate")),
        non_transferable=bool(ext.get("nonTransferable")),
        rugged=report.get("rugged"),
        danger_risks=tuple(r.get("name", "") for r in report.get("risks") or [] if r.get("level") == "danger"),
    )
