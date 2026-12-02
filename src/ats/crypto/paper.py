"""Paper fills with costs. PAPER and backtests use the same cost model so a
replay can never look better than the desk would actually do.

Buy:  pay usd, receive tokens = usd * (1 - fee) / (px * (1 + slip + impact))
Sell: receive tokens * px * (1 - slip - impact) * (1 - fee)
impact ~ usd / liquidity (constant-product estimate for a small order).
"""

from __future__ import annotations

from .settings import Settings


def impact(usd: float, liquidity_usd: float | None) -> float:
    if not liquidity_usd or liquidity_usd <= 0:
        return 0.05  # unknown liquidity: assume a painful 5%
    return min(usd / liquidity_usd, 0.5)


def buy_fill(s: Settings, px: float, usd: float, liquidity_usd: float | None) -> tuple[float, float]:
    """Returns (effective_price, tokens)."""
    eff = px * (1 + s.slippage_pct / 100 + impact(usd, liquidity_usd))
    tokens = usd * (1 - s.fee_pct / 100) / eff
    return eff, tokens


def sell_fill(s: Settings, px: float, tokens: float, liquidity_usd: float | None) -> float:
    """Returns USD received."""
    gross = tokens * px
    eff = px * max(0.0, 1 - s.slippage_pct / 100 - impact(gross, liquidity_usd))
    return tokens * eff * (1 - s.fee_pct / 100)
