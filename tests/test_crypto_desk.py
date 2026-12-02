import unittest

from ats.crypto.backtest import portfolio, simulate_pool, stats, Trade
from ats.crypto.fields import Audit, Candle, PoolSnap, parse_ohlcv, parse_rugcheck
from ats.crypto.paper import buy_fill, sell_fill
from ats.crypto.rules import (
    Book, Entry, audit_fail, open_position, regime, scanner_kill, score, size_order, step_exits,
)
from ats.crypto.settings import Settings

T0 = 1_796_000_000


def c(i, o, h, l, cl, v=10_000.0):
    return Candle(T0 + i * 300, o, h, l, cl, v)


def snap(**kw):
    base = dict(pool="P", name="X", mint="M", dex="pumpswap", created_at=None, price_usd=1.0,
                liquidity_usd=30_000, h1_change_pct=50, vol_m5=5_000, vol_h1=40_000,
                buys_m5=50, sells_m5=40, buyers_h1=120, sellers_h1=60)
    base.update(kw)
    return PoolSnap(**base)


GOOD_AUDIT = Audit(True, True, 100.0, 18.0, 0.5, 3.0, False, False, False, False, False, ())


class SettingsTests(unittest.TestCase):
    def test_out_of_range_refused_and_logged(self):
        s = Settings()
        with self.assertRaises(ValueError):
            s.set("stop_pct", 80)
        s.set("stop_pct", 20)
        self.assertEqual(s.stop_pct, 20)
        self.assertEqual(s.change_log[-1]["old"], 25)

    def test_risk_per_trade_capped_at_3(self):
        with self.assertRaises(ValueError):
            Settings().set("risk_per_trade_pct", 5)


class RegimeTests(unittest.TestCase):
    def test_missing_data_is_red(self):
        self.assertEqual(regime(Settings(), None, 0, 0, 0, 50), "RED")

    def test_fear_is_red_calm_is_green(self):
        s = Settings()
        self.assertEqual(regime(s, 0.1, 0.1, 0.2, 0.2, 12), "RED")
        self.assertEqual(regime(s, 0.1, 0.1, 0.2, 0.2, 55, 30), "GREEN")
        self.assertEqual(regime(s, 0.1, 0.1, 0.2, 0.2, 55, 3), "QUIET")


class KillAuditScoreTests(unittest.TestCase):
    def test_kills(self):
        s = Settings()
        self.assertIn("liq", scanner_kill(s, snap(liquidity_usd=14_200), 30))
        self.assertEqual(scanner_kill(s, snap(liquidity_usd=None), 30), "no data: liquidity")
        self.assertEqual(scanner_kill(s, snap(), 3), "pool too young")
        self.assertIn("too late", scanner_kill(s, snap(h1_change_pct=240), 30))
        self.assertIsNone(scanner_kill(s, snap(), 30))

    def test_audit_fail_closed(self):
        s = Settings()
        self.assertIsNone(audit_fail(s, GOOD_AUDIT))
        missing = Audit(True, True, None, 18.0, 0.5, 3.0, False, False, False, False, False, ())
        self.assertEqual(audit_fail(s, missing), "no data: LP not locked")
        hook = Audit(True, True, 100.0, 18.0, 0.5, 3.0, False, True, False, False, False, ())
        self.assertEqual(audit_fail(s, hook), "transfer hook")

    def test_score_parts(self):
        sc, parts = score(Settings(), snap())
        self.assertGreaterEqual(sc, 70)
        sc2, _ = score(Settings(), snap(sells_m5=200))
        self.assertLess(sc2, sc)

    def test_parse_rugcheck_excludes_pool(self):
        rep = {"mintAuthority": None, "freezeAuthority": None, "rugged": False, "creatorBalance": 0,
               "token": {"supply": 1000}, "insiderNetworks": None,
               "markets": [{"pubkey": "POOL", "lp": {"lpLockedPct": 100}}],
               "topHolders": [{"owner": "POOL", "pct": 80}, {"owner": "a", "pct": 5}, {"owner": "b", "pct": 4}],
               "token_extensions": {}, "transferFee": {"pct": 0}, "risks": []}
        a = parse_rugcheck(rep, "POOL")
        self.assertAlmostEqual(a.top10_ex_pool_pct, 9)
        self.assertEqual(a.lp_locked_pct, 100)
        self.assertEqual(a.insiders_pct, 0.0)
        self.assertIsNone(audit_fail(Settings(), a))


class GovernorTests(unittest.TestCase):
    def book(self, **kw):
        b = Book(equity=100, cash=100, peak_equity=100, day_start_equity=100)
        for k, v in kw.items():
            setattr(b, k, v)
        return b

    def test_size_math(self):
        s = Settings()
        usd, why = size_order(s, self.book(), Entry("dip", 1.0), 85, 50_000)
        self.assertEqual((usd, why), (8.0, "ok"))  # 100 * 2% / 25%
        usd, _ = size_order(s, self.book(), Entry("dip", 1.0), 75, 50_000)
        self.assertEqual(usd, 4.0)

    def test_caps_and_halts(self):
        s = Settings()
        b = self.book(equity=10_000, cash=10_000, peak_equity=10_000, day_start_equity=10_000)
        self.assertEqual(size_order(s, b, Entry("dip", 1), 90, 20_000)[0], 25)  # ticket cap
        self.assertEqual(size_order(s, self.book(), Entry("dip", 1), 90, None)[1], "no data: liquidity")
        self.assertEqual(size_order(s, self.book(open_positions=3), Entry("dip", 1), 90, 1e6)[1], "max open positions")
        self.assertEqual(size_order(s, self.book(equity=93), Entry("dip", 1), 90, 1e6)[1], "daily loss stop")
        b = self.book(equity=79)
        self.assertIn("halted", size_order(s, b, Entry("dip", 1), 90, 1e6)[1])
        self.assertEqual(b.halted, "max drawdown")
        self.assertEqual(size_order(s, self.book(equity=40, day_start_equity=40, peak_equity=40, cash=40),
                                    Entry("dip", 1), 75, 1e6)[1], "under min ticket")


class ExitTests(unittest.TestCase):
    def test_stop_before_take_in_same_candle(self):
        s = Settings()
        p = open_position(s, Entry("dip", 1.0), 1.0, 10, T0)
        ev = step_exits(s, p, c(1, 1.0, 2.5, 0.7, 2.0))
        self.assertEqual(ev[0][0], "stop")

    def test_take_then_trail(self):
        s = Settings()
        p = open_position(s, Entry("dip", 1.0), 1.0, 10, T0)
        ev = step_exits(s, p, c(1, 1.0, 2.1, 0.95, 2.0))
        self.assertEqual(ev[0][0], "take")
        step_exits(s, p, c(2, 2.0, 4.0, 1.9, 3.9))
        ev = step_exits(s, p, c(3, 3.9, 3.9, 2.0, 2.7))
        self.assertEqual(ev[0][0], "trail")
        self.assertAlmostEqual(ev[0][2], 4.0 * 0.65)

    def test_stop_gap_fills_at_open(self):
        s = Settings()
        p = open_position(s, Entry("dip", 1.0), 1.0, 10, T0)
        ev = step_exits(s, p, c(1, 0.5, 0.55, 0.48, 0.52))
        self.assertEqual(ev[0][2], 0.5)
        p = open_position(s, Entry("dip", 1.0), 1.0, 10, T0)
        ev = step_exits(s, p, c(1, 0.9, 0.95, 0.1, 0.2))
        self.assertEqual(ev[0][2], 0.2)  # rug candle: out at its close, not the stop line

    def test_dead_money(self):
        s = Settings()
        p = open_position(s, Entry("dip", 1.0), 1.0, 10, T0)
        ev = []
        for i in range(1, 40):
            ev = step_exits(s, p, c(i, 1.0, 1.02, 0.99, 1.01))
            if ev:
                break
        self.assertEqual(ev[0][0], "dead money")


class CostAndReplayTests(unittest.TestCase):
    def test_round_trip_costs_money(self):
        s = Settings()
        _, tokens = buy_fill(s, 1.0, 10, 50_000)
        back = sell_fill(s, 1.0, tokens, 50_000)
        self.assertLess(back, 9.6)  # ~5% round trip at defaults
        self.assertGreater(back, 9.3)

    def test_rug_print_cleaned(self):
        from ats.crypto.fields import clean_candles
        cs = clean_candles([Candle(0, 1, 1.1, 0.9, 1, 5000), Candle(300, 1, 50000, 1, 1, 0.03),
                            Candle(600, 50000, 50000, 0.001, 0.002, 0.04)])
        self.assertEqual(cs[1].high, 1)
        self.assertEqual(cs[2].open, 1)
        self.assertEqual(cs[2].close, 1)  # dust 500x drop kept at previous close

    def test_parse_ohlcv_sorts_oldest_first(self):
        raw = {"data": {"attributes": {"ohlcv_list": [[2, 1, 1, 1, 1, 1], [1, 1, 1, 1, 1, 1], [3, "x", 1, 1, 1, 1]]}}}
        self.assertEqual([x.ts for x in parse_ohlcv(raw)], [1, 2])

    def test_dip_replay_take_and_trail(self):
        s = Settings()
        cs = [c(0, 1.0, 1.0, 0.9, 1.0, 30_000)]
        cs += [c(i, 0.9 + i * 0.1, 1.0 + i * 0.1, 0.89 + i * 0.1, 1.0 + i * 0.1, 30_000) for i in range(1, 12)]  # impulse to 2.1
        cs += [c(12, 2.1, 2.1, 1.65, 1.8, 30_000)]  # dip fills at 2.0*0.85=1.70
        cs += [c(13, 1.8, 3.8, 1.79, 3.7, 30_000), c(14, 3.7, 6.0, 3.6, 5.9, 30_000),
               c(15, 5.9, 5.9, 3.0, 3.2, 30_000)]
        t = simulate_pool(s, "P", "X", cs, ("dip",))
        self.assertIsNotNone(t)
        self.assertEqual(t.strat, "dip")
        self.assertEqual(t.exit_reason, "trail")
        self.assertGreater(t.ret, 0.5)

    def test_portfolio_respects_governor(self):
        s = Settings()
        trades = [Trade("p%d" % i, "x", "dip", T0 + i, T0 + 10_000, 1.0, -0.27, "stop", 1.0) for i in range(10)]
        r = portfolio(s, trades)
        self.assertEqual(r["taken"], 3)  # max open positions
        self.assertLess(r["return_pct"], 0)
        self.assertEqual(stats([])["n"], 0)


if __name__ == "__main__":
    unittest.main()
