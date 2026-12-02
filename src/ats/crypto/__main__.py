"""CLI. Paper only: there is no command that places an order.

  python -m ats.crypto collect --pages 5      # cache pools + 5m candles
  python -m ats.crypto backtest               # replay cached data, print report
  python -m ats.crypto market                 # regime right now
  python -m ats.crypto scan                   # one live paper scan of new pools
"""

from __future__ import annotations

import argparse
import json
import sys
import time
from datetime import datetime, timezone
from pathlib import Path

from .backtest import evaluate
from .fields import parse_gecko_pool, parse_ohlcv, parse_rugcheck
from .rules import audit_fail, regime, scanner_kill, score
from .settings import Settings
from .sources import Http, SourceError, Sources

DATA = Path("data/crypto")


def _src() -> Sources:
    return Sources(Http(raw_dir=DATA / "raw"))


def collect(pages: int, include_trending: bool) -> None:
    src = _src()
    pools: dict[str, dict] = {}
    for page in range(1, pages + 1):
        for item in src.gecko_dex_pools("pumpswap", page).get("data", []):
            pools[item["attributes"]["address"]] = item
    if include_trending:
        for dur in ("1h", "6h", "24h"):
            for item in src.gecko_trending(dur).get("data", []):
                if (item.get("relationships", {}).get("dex", {}).get("data") or {}).get("id") == "pumpswap":
                    pools[item["attributes"]["address"]] = item
    out = DATA / "candles"
    out.mkdir(parents=True, exist_ok=True)
    now = datetime.now(timezone.utc)
    young = {}
    for addr, item in pools.items():
        snap = parse_gecko_pool(item)
        # 1000 five-minute candles = 83h: only pools whose whole life fits
        if snap.created_at and (now - snap.created_at).total_seconds() / 3600 <= 82:
            young[addr] = item
    print(f"{len(pools)} pools found, {len(young)} young enough to replay whole", file=sys.stderr)
    index = []
    for n, (addr, item) in enumerate(young.items(), 1):
        f = out / f"{addr}.json"
        if not f.exists():
            try:
                f.write_text(json.dumps(src.gecko_ohlcv_5m(addr)))
            except SourceError as exc:
                print(f"skip {addr}: {exc}", file=sys.stderr)
                continue
        snap = parse_gecko_pool(item)
        index.append({"pool": addr, "name": snap.name, "created_at": snap.created_at.isoformat() if snap.created_at else None,
                      "liquidity_now": snap.liquidity_usd})
        if n % 10 == 0:
            print(f"{n}/{len(young)} pools cached", file=sys.stderr)
            (DATA / "index.json").write_text(json.dumps(index, indent=1))
    (DATA / "index.json").write_text(json.dumps(index, indent=1))
    print(f"cached {len(index)} pools")


def load(root: Path = DATA) -> list:
    index = json.loads((root / "index.json").read_text())
    data = []
    for row in index:
        if not row.get("pool"):
            continue
        f = root / "candles" / f"{row['pool']}.json"
        if not f.exists():
            continue
        cs = parse_ohlcv(json.loads(f.read_text()))
        if not cs:
            continue
        # Only replay pools whose whole life is in the sample, so "age" is real.
        if row.get("created_at"):
            created = int(datetime.fromisoformat(row["created_at"]).timestamp())
            if cs[0].ts - created > 600:
                continue
        data.append((row["pool"], row["name"], cs))
    return data


def backtest(out: Path | None, root: Path = DATA) -> dict:
    s = Settings()
    res = evaluate(s, load(root))
    report = {k: v for k, v in res.items() if k != "trades"}
    print(json.dumps(report, indent=1, default=str))
    if out:
        out.write_text(json.dumps(res, indent=1, default=str))
    return res


def _pct(cs: list, minutes: int) -> float | None:
    if len(cs) < 2:
        return None
    end = cs[-1]
    target = end["t"] - minutes * 60_000
    past = min(cs, key=lambda c: abs(c["t"] - target))
    return (float(end["c"]) / float(past["c"]) - 1) * 100


def market() -> dict:
    src = _src()
    now = int(time.time() * 1000)
    out = {}
    for coin in ("BTC", "SOL"):
        cs = src.hl_candles(coin, "15m", now - 5 * 3600_000, now)
        out[f"{coin.lower()}_1h"] = _pct(cs, 60)
        out[f"{coin.lower()}_4h"] = _pct(cs, 240)
        out[f"{coin.lower()}_px"] = float(cs[-1]["c"]) if cs else None
    fng = src.fear_greed()
    out["fng"] = float(fng["data"][0]["value"])
    out["mode"] = regime(Settings(), out["btc_1h"], out["sol_1h"], out["btc_4h"], out["sol_4h"], out["fng"])
    out["as_of"] = datetime.now(timezone.utc).isoformat(timespec="seconds")
    print(json.dumps(out, indent=1))
    return out


def scan(pages: int) -> None:
    """One pass over the newest pools: every kill with its reason, audits and
    scores for survivors. Prints decisions; never buys."""
    s, src = Settings(), _src()
    now = datetime.now(timezone.utc)
    for page in range(1, pages + 1):
        for item in src.gecko_new_pools(page).get("data", []):
            p = parse_gecko_pool(item)
            age = (now - p.created_at).total_seconds() / 60 if p.created_at else 0
            why = scanner_kill(s, p, age)
            if why is None and p.mint:
                why = audit_fail(s, parse_rugcheck(src.rugcheck_report(p.mint), p.pool))
            if why is None:
                sc, parts = score(s, p)
                why = "PASS" if sc >= s.min_score else f"score {sc}"
            print(f"{p.name[:28]:28} age {age:5.0f}m liq {p.liquidity_usd or 0:>10,.0f}  {why}")


def main(argv: list[str] | None = None) -> None:
    ap = argparse.ArgumentParser(prog="ats.crypto")
    sub = ap.add_subparsers(dest="cmd", required=True)
    c = sub.add_parser("collect")
    c.add_argument("--pages", type=int, default=5)
    c.add_argument("--no-trending", action="store_true")
    b = sub.add_parser("backtest")
    b.add_argument("--out", type=Path)
    b.add_argument("--data", type=Path, default=DATA, help="data/crypto (collect) or data/recorder (unbiased)")
    sub.add_parser("market")
    sc = sub.add_parser("scan")
    sc.add_argument("--pages", type=int, default=2)
    a = ap.parse_args(argv)
    if a.cmd == "collect":
        collect(a.pages, not a.no_trending)
    elif a.cmd == "backtest":
        backtest(a.out, a.data)
    elif a.cmd == "market":
        market()
    else:
        scan(a.pages)


if __name__ == "__main__":
    main()
