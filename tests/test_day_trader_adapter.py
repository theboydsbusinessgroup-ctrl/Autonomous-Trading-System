import copy
import json
import os
import unittest
from datetime import datetime, timezone
from decimal import Decimal

from ats.adapters.day_trader import (
    DayTraderFormatError,
    intents_from_orders,
    timemachine_audit_event,
    timemachine_summary,
    verdicts_from_risk_report,
)
from ats.domain.enums import AssetClass, RiskDecisionStatus, Side, TradingMode

FIXTURES = os.path.join(os.path.dirname(__file__), "fixtures", "day_trader")
NOW = datetime(2026, 10, 19, 14, 15, tzinfo=timezone.utc)


def load_orders():
    # Upstream fixture: day-trader-skill tests/fixtures/trader-risk/orders-tsla.json
    with open(os.path.join(FIXTURES, "orders-tsla.json"), encoding="utf-8") as handle:
        return json.load(handle)


def risk_report(**overrides):
    # Shape follows trader-risk/check.py evaluate() output.
    result = {
        "index": 0, "symbol": "TSLA", "side": "buy", "kind": "bracket", "amount": "8 shares",
        "value_usd": 2913.44, "entry_ref": 364.18, "stop": 358.32, "target": 370.04,
        "risk_per_share": 5.86, "max_loss": 46.88, "reward_risk": 1.0, "fingerprint": "abc123",
        "verdict": "PASS", "reasons": [], "warnings": [], "info": [],
    }
    result.update(overrides)
    return {"date": "2026-10-19", "now_new_york": "2026-10-19 10:15", "paper": True,
            "results": [result], "pass": 1, "block": 0, "warnings": [], "cash_after": 1000.0}


def timemachine_doc():
    # Shape follows trader-timemachine/timemachine.py build_document(); numbers from the upstream README example.
    return {
        "created_by": "trader-timemachine",
        "created_at": "2026-10-19T14:20:00Z",
        "plan": {"symbol": "TSLA", "side": "buy", "setup": "orb", "entry": 364.18, "stop": 358.32, "target": 370.04},
        "mc": {"replays": 10000, "seed": 19, "p_target": 0.294, "p_stop": 0.255, "p_neither": 0.451},
        "history": {"sessions": 59, "triggered": 33, "target": 13, "stop": 15, "close": 5},
        "verdict": "Close to a coin flip",
    }


class OrdersTests(unittest.TestCase):
    def test_upstream_fixture_becomes_paper_equity_intent(self):
        intents = intents_from_orders(load_orders())
        self.assertEqual(len(intents), 1)
        intent = intents[0]
        self.assertEqual(intent.instrument.symbol, "TSLA")
        self.assertEqual(intent.instrument.asset_class, AssetClass.EQUITY)
        self.assertEqual(intent.side, Side.BUY)
        self.assertEqual(intent.quantity, Decimal("8"))
        self.assertEqual(intent.stop_price, Decimal("358.32"))
        self.assertIsNone(intent.limit_price)
        self.assertEqual(intent.strategy, "day-trader-skill:orb")
        self.assertEqual(intent.signal_strength, 0.0)
        self.assertEqual(intent.timestamp, NOW)

    def test_explicit_timestamp_overrides_created_at(self):
        later = datetime(2026, 10, 19, 15, tzinfo=timezone.utc)
        self.assertEqual(intents_from_orders(load_orders(), timestamp=later)[0].timestamp, later)

    def test_rejects_non_paper_documents(self):
        for paper in (False, None, "true", 1):
            doc = load_orders()
            doc["paper"] = paper
            with self.subTest(paper=paper), self.assertRaises(DayTraderFormatError):
                intents_from_orders(doc)
        doc = load_orders()
        del doc["paper"]
        with self.assertRaises(DayTraderFormatError):
            intents_from_orders(doc)

    def test_rejects_wrong_creator_and_empty_orders(self):
        doc = load_orders()
        doc["created_by"] = "someone-else"
        with self.assertRaises(DayTraderFormatError):
            intents_from_orders(doc)
        doc = load_orders()
        doc["orders"] = []
        with self.assertRaises(DayTraderFormatError):
            intents_from_orders(doc)

    def test_rejects_notional_fractional_and_bad_quantities(self):
        for change in ({"notional": "500"}, {"qty": "8.5"}, {"qty": "0"}, {"qty": "-3"},
                       {"qty": None}, {"qty": True}, {"qty": "NaN"}, {"qty": "lots"}):
            doc = load_orders()
            doc["orders"][0].update(change)
            with self.subTest(change=change), self.assertRaises(DayTraderFormatError):
                intents_from_orders(doc)

    def test_rejects_stop_and_target_on_wrong_sides(self):
        doc = load_orders()
        doc["orders"][0]["stop_loss_stop_price"] = "375.00"
        with self.assertRaises(DayTraderFormatError):
            intents_from_orders(doc)

    def test_bracket_requires_both_legs(self):
        doc = load_orders()
        del doc["orders"][0]["take_profit_limit_price"]
        with self.assertRaises(DayTraderFormatError):
            intents_from_orders(doc)

    def test_limit_orders_need_a_limit_price_and_market_orders_must_not_have_one(self):
        doc = load_orders()
        doc["orders"][0]["type"] = "limit"
        with self.assertRaises(DayTraderFormatError):
            intents_from_orders(doc)
        doc["orders"][0]["limit_price"] = "364.00"
        self.assertEqual(intents_from_orders(doc)[0].limit_price, Decimal("364.00"))
        doc = load_orders()
        doc["orders"][0]["limit_price"] = "364.00"
        with self.assertRaises(DayTraderFormatError):
            intents_from_orders(doc)

    def test_rejects_unknown_order_type_side_and_symbol(self):
        for change in ({"type": "stop"}, {"side": "short"}, {"symbol": "not a ticker"}, {"symbol": None}):
            doc = load_orders()
            doc["orders"][0].update(change)
            with self.subTest(change=change), self.assertRaises(DayTraderFormatError):
                intents_from_orders(doc)

    def test_only_us_equity_tickers_pass(self):
        for symbol in ("BTCUSD", "SPY1C450", "ETH-USD", "AAPL240119C00190000", "TOOLONG"):
            doc = load_orders()
            doc["orders"][0]["symbol"] = symbol
            with self.subTest(symbol=symbol), self.assertRaises(DayTraderFormatError):
                intents_from_orders(doc)
        for symbol in ("BRK.B", "BF-B", "F", "googl"):
            doc = load_orders()
            doc["orders"][0]["symbol"] = symbol
            with self.subTest(symbol=symbol):
                self.assertEqual(intents_from_orders(doc)[0].instrument.symbol, symbol.upper())

    def test_rejects_non_equity_asset_class_and_unknown_order_class(self):
        for change in ({"asset_class": "crypto"}, {"asset_class": "us_option"}, {"order_class": "oco"},
                       {"order_class": "trailing_stop"}, {"order_class": "oto"}, {"order_class": 5}):
            doc = load_orders()
            doc["orders"][0].update(change)
            with self.subTest(change=change), self.assertRaises(DayTraderFormatError):
                intents_from_orders(doc)
        doc = load_orders()
        doc["orders"][0]["asset_class"] = "us_equity"
        self.assertEqual(len(intents_from_orders(doc)), 1)

    def test_legs_without_order_class_are_treated_as_a_bracket(self):
        doc = load_orders()
        del doc["orders"][0]["order_class"]
        self.assertEqual(intents_from_orders(doc)[0].stop_price, Decimal("358.32"))
        del doc["orders"][0]["take_profit_limit_price"]
        with self.assertRaises(DayTraderFormatError):
            intents_from_orders(doc)

    def test_simple_order_must_not_carry_legs(self):
        doc = load_orders()
        doc["orders"][0]["order_class"] = "simple"
        with self.assertRaises(DayTraderFormatError):
            intents_from_orders(doc)
        for key in ("take_profit_limit_price", "stop_loss_stop_price"):
            del doc["orders"][0][key]
        intent = intents_from_orders(doc)[0]
        self.assertIsNone(intent.stop_price)

    def test_limit_price_must_sit_between_stop_and_target(self):
        for limit in ("380.00", "358.32", "350.00", "370.04"):
            doc = load_orders()
            doc["orders"][0].update({"type": "limit", "limit_price": limit})
            with self.subTest(limit=limit), self.assertRaises(DayTraderFormatError):
                intents_from_orders(doc)

    def test_short_bracket_needs_stop_above_target(self):
        doc = load_orders()
        doc["orders"][0].update({"side": "sell", "stop_loss_stop_price": "370.04", "take_profit_limit_price": "358.32"})
        self.assertEqual(intents_from_orders(doc)[0].side, Side.SELL)
        doc["orders"][0].update({"stop_loss_stop_price": "358.32", "take_profit_limit_price": "370.04"})
        with self.assertRaises(DayTraderFormatError):
            intents_from_orders(doc)
        for target in ("0", "-5"):
            doc["orders"][0].update({"stop_loss_stop_price": "370.04", "take_profit_limit_price": target})
            with self.subTest(target=target), self.assertRaises(DayTraderFormatError):
                intents_from_orders(doc)

    def test_rejects_naive_or_missing_created_at(self):
        for created_at in ("2026-10-19T14:15:00", None, "yesterday"):
            doc = load_orders()
            doc["created_at"] = created_at
            with self.subTest(created_at=created_at), self.assertRaises(DayTraderFormatError):
                intents_from_orders(doc)

    def test_does_not_mutate_input(self):
        doc = load_orders()
        before = copy.deepcopy(doc)
        intents_from_orders(doc)
        self.assertEqual(doc, before)


class RiskReportTests(unittest.TestCase):
    def test_pass_records_checked_shares_without_approving(self):
        [verdict] = verdicts_from_risk_report(risk_report())
        self.assertEqual(verdict.symbol, "TSLA")
        self.assertEqual(verdict.side, Side.BUY)
        self.assertEqual(verdict.fingerprint, "abc123")
        self.assertTrue(verdict.passed)
        self.assertEqual(verdict.checked_quantity, Decimal("8"))
        self.assertIsNone(verdict.veto)
        self.assertIn("only the ATS risk governor can approve", verdict.reason)

    def test_block_is_a_veto_with_reasons(self):
        [verdict] = verdicts_from_risk_report(
            risk_report(verdict="BLOCK", reasons=["loss at stop $60.00 is over your $50 max"]))
        self.assertFalse(verdict.passed)
        self.assertEqual(verdict.veto.status, RiskDecisionStatus.REJECTED)
        self.assertEqual(verdict.veto.approved_quantity, Decimal("0"))
        self.assertFalse(verdict.veto.checks["ats_governor_approved"])
        self.assertIn("$50 max", verdict.veto.reason)

    def test_unknown_verdict_and_unreadable_quantity_fail_closed(self):
        for overrides in ({"verdict": "MAYBE"}, {"verdict": None}, {"amount": "$500.00"}, {"amount": None}):
            [verdict] = verdicts_from_risk_report(risk_report(**overrides))
            with self.subTest(overrides=overrides):
                self.assertFalse(verdict.passed)
                self.assertIsNotNone(verdict.veto)
                self.assertEqual(verdict.veto.status, RiskDecisionStatus.REJECTED)

    def test_never_produces_an_approved_decision(self):
        for overrides in ({}, {"verdict": "BLOCK"}, {"verdict": "MAYBE"}):
            for verdict in verdicts_from_risk_report(risk_report(**overrides)):
                with self.subTest(overrides=overrides):
                    self.assertTrue(verdict.veto is None or verdict.veto.status == RiskDecisionStatus.REJECTED)

    def test_rejects_non_paper_empty_and_non_equity_reports(self):
        report = risk_report()
        report["paper"] = False
        with self.assertRaises(DayTraderFormatError):
            verdicts_from_risk_report(report)
        report = risk_report()
        report["results"] = []
        with self.assertRaises(DayTraderFormatError):
            verdicts_from_risk_report(report)
        with self.assertRaises(DayTraderFormatError):
            verdicts_from_risk_report(risk_report(symbol="BTCUSD"))


class TimeMachineTests(unittest.TestCase):
    def test_summary_and_backtest_audit_event(self):
        summary = timemachine_summary(timemachine_doc())
        self.assertEqual((summary.symbol, summary.setup, summary.replays, summary.seed), ("TSLA", "orb", 10000, 19))
        self.assertAlmostEqual(summary.p_target, 0.294)
        self.assertEqual(summary.history_triggered, 33)
        event = timemachine_audit_event(summary, timestamp=NOW)
        self.assertEqual(event.mode, TradingMode.BACKTEST)
        self.assertIn("target first 29.4%", event.message)
        self.assertEqual(event.data["verdict"], "Close to a coin flip")

    def test_skipped_history_is_allowed(self):
        doc = timemachine_doc()
        doc["history"] = {"sessions": 59, "triggered": 0, "rule": None, "trades": [], "note": "skipped"}
        summary = timemachine_summary(doc)
        self.assertEqual(summary.history_triggered, 0)
        self.assertIsNone(summary.history_target)

    def test_rejects_bad_probabilities_and_counts(self):
        cases = [
            ("mc", {"p_target": 1.2}), ("mc", {"p_stop": -0.1}), ("mc", {"p_neither": 0.6}),
            ("mc", {"p_target": "0.3"}), ("mc", {"replays": 0}), ("mc", {"replays": 2.5}),
            ("history", {"triggered": -1}),
        ]
        for key, change in cases:
            doc = timemachine_doc()
            doc[key].update(change)
            with self.subTest(change=change), self.assertRaises(DayTraderFormatError):
                timemachine_summary(doc)

    def test_rejects_wrong_creator_and_missing_verdict(self):
        doc = timemachine_doc()
        doc["created_by"] = "trader-exit"
        with self.assertRaises(DayTraderFormatError):
            timemachine_summary(doc)
        doc = timemachine_doc()
        doc["verdict"] = ""
        with self.assertRaises(DayTraderFormatError):
            timemachine_summary(doc)

    def test_audit_event_needs_aware_timestamp(self):
        summary = timemachine_summary(timemachine_doc())
        with self.assertRaises(ValueError):
            timemachine_audit_event(summary, timestamp=datetime(2026, 10, 19, 14, 20))


if __name__ == "__main__":
    unittest.main()
