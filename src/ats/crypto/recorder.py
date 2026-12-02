"""Forward recorder: the unbiased sample the backtest needs.

Every pumpfun graduation is written down the moment it happens, before anyone
knows whether the coin will run or rug. A day or three later its candles are
fetched. Replaying THAT list can't be survivorship-biased, because the list was
fixed before the outcome existed.

  python -m ats.crypto.recorder listen --minutes 350   # PumpPortal migration stream
  python -m ats.crypto.recorder backfill --max 40       # candles for coins aged 26-80h

Runs free on GitHub Actions (.github/workflows/crypto-recorder.yml) and keeps
its files on the `recorder-data` branch. Read-only: it never trades.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import sys
import time
from datetime import datetime, timezone
from pathlib import Path

from .sources import Http, SourceError, Sources

ROOT = Path("data/recorder")
PUMPPORTAL = "wss://pumpportal.fun/api/data"


def _append(path: Path, row: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a") as f:
        f.write(json.dumps(row) + "\n")


async def _listen(minutes: float, out: Path) -> int:
    import websockets  # optional dependency, only the recorder needs it

    deadline = time.time() + minutes * 60
    n = 0
    backoff = 1
    while time.time() < deadline:
        try:
            async with websockets.connect(PUMPPORTAL, ping_interval=20) as ws:
                await ws.send(json.dumps({"method": "subscribeMigration"}))
                backoff = 1
                while time.time() < deadline:
                    try:
                        msg = await asyncio.wait_for(ws.recv(), timeout=max(1, min(120, deadline - time.time())))
                    except asyncio.TimeoutError:
                        continue
                    data = json.loads(msg)
                    if not isinstance(data, dict) or not data.get("mint"):
                        continue
                    _append(out, {"seen_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
                                  "mint": data["mint"], "raw": data})
                    n += 1
        except Exception as exc:  # network drops: reconnect with backoff
            print(f"reconnect after {type(exc).__name__}: {exc}", file=sys.stderr)
            await asyncio.sleep(backoff)
            backoff = min(backoff * 2, 60)
    return n


def listen(minutes: float, root: Path = ROOT) -> int:
    n = asyncio.run(_listen(minutes, root / "migrations.jsonl"))
    print(f"recorded {n} migrations")
    return n


def backfill(max_n: int, root: Path = ROOT, min_age_h: float = 26, max_age_h: float = 80) -> int:
    src = Sources(Http())
    mig = root / "migrations.jsonl"
    if not mig.exists():
        print("no migrations recorded yet")
        return 0
    idx_path = root / "index.json"
    index = json.loads(idx_path.read_text()) if idx_path.exists() else []
    done = {r["mint"] for r in index}
    tried_path = root / "tried.json"
    tried = set(json.loads(tried_path.read_text())) if tried_path.exists() else set()
    now = datetime.now(timezone.utc)
    todo = []
    for line in mig.read_text().splitlines():
        row = json.loads(line)
        age_h = (now - datetime.fromisoformat(row["seen_at"])).total_seconds() / 3600
        if min_age_h <= age_h <= max_age_h and row["mint"] not in done and row["mint"] not in tried:
            todo.append(row)
    got = 0
    for row in todo[:max_n]:
        mint = row["mint"]
        tried.add(mint)
        try:
            pairs = src.dexscreener_tokens([mint])
        except SourceError as exc:
            print(f"{mint}: {exc}", file=sys.stderr)
            continue
        pairs = pairs if isinstance(pairs, list) else (pairs or {}).get("pairs") or []
        swap = [p for p in pairs if p.get("dexId") == "pumpswap"]
        if not swap:
            # no PumpSwap pool found: note it so it isn't retried
            index.append({"mint": mint, "pool": None, "name": None, "created_at": row["seen_at"], "status": "no pool"})
            continue
        pool = swap[0]["pairAddress"]
        try:
            candles = src.gecko_ohlcv_5m(pool)
        except SourceError as exc:
            print(f"{pool}: {exc}", file=sys.stderr)
            continue
        cdir = root / "candles"
        cdir.mkdir(parents=True, exist_ok=True)
        (cdir / f"{pool}.json").write_text(json.dumps(candles))
        name = (swap[0].get("baseToken") or {}).get("symbol")
        index.append({"mint": mint, "pool": pool, "name": name, "created_at": row["seen_at"], "status": "ok"})
        got += 1
    idx_path.write_text(json.dumps(index, indent=1))
    tried_path.write_text(json.dumps(sorted(tried)))
    print(f"backfilled {got} of {len(todo)} due")
    return got


def main(argv: list[str] | None = None) -> None:
    ap = argparse.ArgumentParser(prog="ats.crypto.recorder")
    sub = ap.add_subparsers(dest="cmd", required=True)
    l_ = sub.add_parser("listen")
    l_.add_argument("--minutes", type=float, default=350)
    b = sub.add_parser("backfill")
    b.add_argument("--max", type=int, default=40)
    a = ap.parse_args(argv)
    if a.cmd == "listen":
        listen(a.minutes)
    else:
        backfill(a.max)


if __name__ == "__main__":
    main()
