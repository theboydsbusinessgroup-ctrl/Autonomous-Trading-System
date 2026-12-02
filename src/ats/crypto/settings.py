"""Every number the crypto desk uses, in one place.

Each setting has a hard min/max. ``Settings.set`` refuses out-of-range values
and records every accepted change, so a setting can never drift silently and
nothing (an agent, a page, a post) can loosen a rule past its range.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timezone

# name: (default, min, max)
_SPEC: dict[str, tuple[float, float, float]] = {
    # market regime
    "red_btc_1h_pct": (-2.5, -10.0, -0.5),
    "red_sol_1h_pct": (-4.0, -15.0, -1.0),
    "red_4h_pct": (-7.0, -25.0, -2.0),
    "red_fng": (20, 0, 50),
    "quiet_grads_1h": (15, 0, 100),
    # scanner kills
    "min_liquidity_usd": (20_000, 5_000, 1_000_000),
    "max_top10_pct": (25, 5, 60),
    "max_h1_change_pct": (200, 50, 1000),
    "min_pool_age_min": (10, 0, 240),
    "max_pool_age_min": (360, 30, 4320),
    # auditor / holders
    "min_lp_locked_pct": (99, 80, 100),
    "max_dev_pct": (5, 0, 20),
    "max_insiders_pct": (15, 0, 50),
    # analyst score
    "alive_vol_1h_usd": (25_000, 1_000, 1_000_000),
    "organic_buyers_1h": (80, 5, 2_000),
    "flush_ratio": (1.5, 1.0, 5.0),
    "chase_h1_pct": (200, 50, 1000),
    "min_score": (70, 50, 95),
    "full_size_score": (80, 60, 100),
    # sizing (risk governor)
    "risk_per_trade_pct": (2.0, 0.25, 3.0),
    "max_pool_pct": (2.0, 0.5, 5.0),
    "min_ticket_usd": (2, 1, 50),
    "max_ticket_usd": (25, 2, 500),
    "max_open_positions": (3, 1, 6),
    "max_trades_day": (20, 1, 60),
    "daily_loss_stop_pct": (6.0, 1.0, 20.0),
    "max_drawdown_pct": (20.0, 5.0, 40.0),
    # entries
    "dip_pct": (15, 5, 30),
    "crash_pct": (35, 20, 60),
    "impulse_x": (2.0, 1.3, 5.0),
    # exits
    "stop_pct": (25, 5, 35),
    "tp_x": (2.0, 1.2, 10.0),
    "tp_sell_pct": (50, 10, 100),
    "trail_pct": (35, 10, 60),
    "timeout_h": (3, 0.5, 24),
    "timeout_gain_pct": (5, 0, 50),
    # costs assumed in PAPER/backtest (each side)
    "fee_pct": (1.0, 0.0, 5.0),
    "slippage_pct": (1.5, 0.0, 10.0),
}


@dataclass
class Settings:
    values: dict[str, float] = field(default_factory=lambda: {k: v[0] for k, v in _SPEC.items()})
    change_log: list[dict] = field(default_factory=list)

    def __getattr__(self, name: str) -> float:
        # Only called for attributes not found normally.
        try:
            return self.__dict__["values"][name]
        except KeyError as exc:
            raise AttributeError(name) from exc

    @staticmethod
    def spec(name: str) -> tuple[float, float, float]:
        if name not in _SPEC:
            raise KeyError(f"unknown setting {name!r}")
        return _SPEC[name]

    def set(self, name: str, value: float, who: str = "eric") -> None:
        _, lo, hi = self.spec(name)
        if not (lo <= value <= hi):
            raise ValueError(f"{name}={value} refused: allowed range {lo}..{hi}")
        old = self.values[name]
        self.values[name] = value
        self.change_log.append(
            {"ts": datetime.now(timezone.utc).isoformat(), "key": name, "old": old, "new": value, "who": who}
        )

    def as_dict(self) -> dict[str, float]:
        return dict(self.values)
