"""Read-only clients for free, keyless public crypto data.

Stdlib only. Every source has its own minimum gap between calls, a 429 backoff
(double the gap, max 20 s), and can save one raw answer per call to disk so the
field mapping in ``fields.py`` is always checked against a real sample.
Nothing here can place an order or sign anything.
"""

from __future__ import annotations

import json
import time
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any

UA = "ATS-crypto-desk/0.1 (paper research)"

GECKO = "https://api.geckoterminal.com/api/v2"
DEXSCREENER = "https://api.dexscreener.com"
RUGCHECK = "https://api.rugcheck.xyz/v1"
GOPLUS = "https://api.gopluslabs.io/api/v1"
HYPERLIQUID = "https://api.hyperliquid.xyz/info"
FNG = "https://api.alternative.me/fng/"
COINGECKO = "https://api.coingecko.com/api/v3"

# minimum seconds between calls per host (stays under each free limit)
_GAP = {
    "api.geckoterminal.com": 6.0,  # free tier throttles hard; ~10/min stays clear of 429s
    "api.dexscreener.com": 0.25,  # 300/min
    "api.rugcheck.xyz": 1.0,
    "api.gopluslabs.io": 1.0,
    "api.hyperliquid.xyz": 0.2,
    "api.alternative.me": 1.0,
    "api.coingecko.com": 2.5,  # demo-free ~30/min
}


class SourceError(RuntimeError):
    pass


class Http:
    def __init__(self, raw_dir: Path | None = None, timeout: float = 20.0) -> None:
        self.raw_dir = raw_dir
        self.timeout = timeout
        self._last: dict[str, float] = {}
        self._gap = dict(_GAP)

    def _wait(self, host: str) -> None:
        gap = self._gap.get(host, 1.0)
        dt = time.monotonic() - self._last.get(host, 0.0)
        if dt < gap:
            time.sleep(gap - dt)
        self._last[host] = time.monotonic()

    def request(self, url: str, body: dict | None = None, save_as: str | None = None) -> Any:
        host = url.split("/")[2]
        data = json.dumps(body).encode() if body is not None else None
        headers = {"User-Agent": UA, "Accept": "application/json"}
        if data is not None:
            headers["Content-Type"] = "application/json"
        for attempt in range(4):
            self._wait(host)
            req = urllib.request.Request(url, data=data, headers=headers)
            try:
                with urllib.request.urlopen(req, timeout=self.timeout) as resp:
                    payload = json.loads(resp.read().decode())
                    if self.raw_dir and save_as:
                        self.raw_dir.mkdir(parents=True, exist_ok=True)
                        (self.raw_dir / f"{save_as}.json").write_text(json.dumps(payload)[:2_000_000])
                    return payload
            except urllib.error.HTTPError as exc:
                if exc.code == 429:
                    self._gap[host] = min(self._gap.get(host, 1.0) * 2, 20.0)
                    continue
                if exc.code >= 500 and attempt < 2:
                    time.sleep(2)
                    continue
                raise SourceError(f"{host} HTTP {exc.code}") from exc
            except (urllib.error.URLError, TimeoutError, json.JSONDecodeError) as exc:
                if attempt < 2:
                    time.sleep(2)
                    continue
                raise SourceError(f"{host}: {exc}") from exc
        raise SourceError(f"{host}: rate limited")


class Sources:
    """Named calls. Each returns the provider's raw JSON (no guessing)."""

    def __init__(self, http: Http | None = None) -> None:
        self.http = http or Http()

    # --- GeckoTerminal -------------------------------------------------
    def gecko_new_pools(self, page: int = 1) -> Any:
        return self.http.request(f"{GECKO}/networks/solana/new_pools?page={page}", save_as=f"gecko_new_{page}")

    def gecko_trending(self, duration: str = "1h", page: int = 1) -> Any:
        return self.http.request(
            f"{GECKO}/networks/solana/trending_pools?duration={duration}&page={page}",
            save_as=f"gecko_trending_{duration}_{page}",
        )

    def gecko_dex_pools(self, dex: str = "pumpswap", page: int = 1, sort: str = "h24_tx_count_desc") -> Any:
        return self.http.request(
            f"{GECKO}/networks/solana/dexes/{dex}/pools?sort={sort}&page={page}", save_as=f"gecko_{dex}_{page}"
        )

    def gecko_ohlcv_5m(self, pool: str, limit: int = 1000) -> Any:
        return self.http.request(
            f"{GECKO}/networks/solana/pools/{pool}/ohlcv/minute?aggregate=5&limit={limit}&currency=usd",
            save_as="gecko_ohlcv_sample",
        )

    # --- DexScreener ---------------------------------------------------
    def dexscreener_tokens(self, mints: list[str]) -> Any:
        if not mints or len(mints) > 30:
            raise ValueError("1..30 mints per call")
        return self.http.request(f"{DEXSCREENER}/tokens/v1/solana/{','.join(mints)}", save_as="dexscreener_tokens")

    # --- safety --------------------------------------------------------
    def rugcheck_report(self, mint: str) -> Any:
        return self.http.request(f"{RUGCHECK}/tokens/{mint}/report", save_as="rugcheck_report")

    def goplus_solana(self, mint: str) -> Any:
        return self.http.request(
            f"{GOPLUS}/solana/token_security?contract_addresses={mint}", save_as="goplus_solana"
        )

    # --- market --------------------------------------------------------
    def fear_greed(self) -> Any:
        return self.http.request(f"{FNG}?limit=2", save_as="fng")

    def coingecko_prices(self) -> Any:
        return self.http.request(
            f"{COINGECKO}/simple/price?ids=bitcoin,solana&vs_currencies=usd&include_24hr_change=true",
            save_as="coingecko_simple",
        )

    def hyperliquid(self, body: dict) -> Any:
        return self.http.request(HYPERLIQUID, body=body, save_as=f"hyperliquid_{body.get('type')}")

    def hl_candles(self, coin: str, interval: str, start_ms: int, end_ms: int) -> Any:
        return self.hyperliquid(
            {"type": "candleSnapshot", "req": {"coin": coin, "interval": interval, "startTime": start_ms, "endTime": end_ms}}
        )
