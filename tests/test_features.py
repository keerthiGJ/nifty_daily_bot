"""Unit tests for charges/slippage, bid-ask guard, event calendar, journal migration."""
from __future__ import annotations

import json
import sys
import tempfile
import threading
import unittest
from datetime import date
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from bot import costs  # noqa: E402
from bot import events  # noqa: E402
from bot.broker_dhan import DhanClient, OptionContract, spread_ok  # noqa: E402


def make_client(live: bool = False) -> DhanClient:
    c = object.__new__(DhanClient)
    c.live_trading = live
    c._ltp_lock = threading.Lock()
    c._ltp_cache = {}
    c._last_ticker_request = 0.0
    c._ltp_min_interval = 0.0
    c._ltp_cache_ttl = 1.0
    c._ltp_max_stale = 5.0
    c._ltp_attempts = 1
    c._ltp_retry_delay = 0.0
    c._ltp_fail_streak = 0
    c._ltp_last_fail = 0.0
    c._order_baselines = {}
    c.dhan = mock.MagicMock()
    c.dhan.NSE_FNO = "NSE_FNO"
    c.dhan.BUY = "BUY"
    c.dhan.SELL = "SELL"
    c.dhan.SL = "SL"
    c.dhan.MARKET = "MARKET"
    c.dhan.INTRA = "INTRA"
    return c


CONTRACT = OptionContract(
    security_id=64062,
    trading_symbol="NIFTY-Dec2026-25700-CE",
    strike=25700.0,
    option_type="CE",
    expiry=date(2026, 12, 29),
    lot_size=65,
)


class ChargesTests(unittest.TestCase):
    def test_charges_total_positive_and_components_add_up(self):
        ch = costs.estimate_option_charges(317.0 * 65, 325.0 * 65, 20.0)
        self.assertEqual(ch["brokerage"], 40.0)
        parts = sum(ch[k] for k in ("brokerage", "stt", "exchange", "sebi", "stamp", "gst"))
        self.assertAlmostEqual(ch["total"], round(parts, 2), places=2)
        self.assertGreater(ch["total"], 40.0)

    def test_net_pnl_deducts_charges(self):
        gross, charges, net = costs.net_trade_pnl(320.0, 325.0, 65)
        self.assertEqual(gross, 325.0)
        self.assertGreater(charges, 0.0)
        self.assertEqual(net, round(gross - charges, 2))

    def test_net_pnl_charges_disabled(self):
        self.assertEqual(costs.net_trade_pnl(320.0, 325.0, 65, charges_enabled=False), (325.0, 0.0, 325.0))

    def test_net_pnl_short_direction_orb_regression(self):
        # ORB SHORT PE: entry 222.60 -> exit 175.60 is a bought put losing value => loss.
        gross, charges, net = costs.net_trade_pnl(222.6, 175.6, 65, direction="SHORT")
        self.assertEqual(gross, -3055.0)
        self.assertEqual(charges, 69.78)
        self.assertEqual(net, -3124.78)

    def test_paper_fill_slippage_buy_and_sell(self):
        self.assertEqual(costs.paper_fill_price(100.0, "BUY", 0.5), 100.5)
        self.assertEqual(costs.paper_fill_price(100.0, "SELL", 0.5), 99.5)
        self.assertEqual(costs.paper_fill_price(100.0, "BUY", 0.0), 100.0)
        self.assertEqual(costs.paper_fill_price(0.2, "SELL", 1.0), 0.05)


class SpreadGuardTests(unittest.TestCase):
    def test_spread_within_limit(self):
        self.assertTrue(spread_ok(100.0, 101.5, 1.5))

    def test_spread_above_limit_blocked(self):
        self.assertFalse(spread_ok(100.0, 102.0, 1.5))

    def test_missing_or_bad_quote_passes_and_zero_disables(self):
        self.assertTrue(spread_ok(0, 0, 1.5))
        self.assertTrue(spread_ok(100, 0, 1.5))
        self.assertTrue(spread_ok(102, 100, 1.5))
        self.assertTrue(spread_ok("x", "y", 1.5))
        self.assertTrue(spread_ok(100, 500, 0))

    def test_extract_bid_ask_shapes(self):
        resp = {"status": "success", "data": {"NSE_FNO": {"64062": {"bid": 99.5, "ask": 100.5}}}}
        self.assertEqual(DhanClient._extract_bid_ask(resp, "NSE_FNO", 64062), (99.5, 100.5))
        resp2 = {"status": "success", "data": {"data": {"NSE_FNO": {"64062": {"buyPrice": 10, "sellPrice": 12}}}}}
        self.assertEqual(DhanClient._extract_bid_ask(resp2, "NSE_FNO", 64062), (10.0, 12.0))
        self.assertEqual(DhanClient._extract_bid_ask({"status": "failure"}, "NSE_FNO", 64062), (0.0, 0.0))
        self.assertEqual(DhanClient._extract_bid_ask(None, "NSE_FNO", 64062), (0.0, 0.0))

    def test_get_bid_ask_success_and_failure(self):
        c = make_client()
        c.dhan.quote_data.return_value = {"status": "success", "data": {"NSE_FNO": {"64062": {"bid": 99, "ask": 100}}}}
        self.assertEqual(c.get_bid_ask("NSE_FNO", 64062), (99.0, 100.0))
        c.dhan.quote_data.side_effect = RuntimeError("down")
        self.assertEqual(c.get_bid_ask("NSE_FNO", 64062), (0.0, 0.0))

    def test_paper_fill_applies_slippage_points(self):
        c = make_client(live=False)
        ok, px, _ = c.execute_market_order(CONTRACT, "BUY", 65, "ENT", ltp_hint=317.0, slippage_points=0.5)
        self.assertTrue(ok)
        self.assertEqual(px, 317.5)
        ok, px, _ = c.execute_market_order(CONTRACT, "SELL", 65, "EXIT", ltp_hint=325.0, slippage_points=0.5)
        self.assertTrue(ok)
        self.assertEqual(px, 324.5)


class EventCalendarTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.path = Path(self.tmp.name) / "events.json"

    def test_missing_file_returns_empty(self):
        self.assertEqual(events.load_event_calendar(self.path), {})
        self.assertEqual(events.event_for_date(self.path, "2026-12-18"), "")

    def test_dict_format(self):
        self.path.write_text(json.dumps({"2026-12-18": "RBI Policy"}), encoding="utf-8")
        self.assertEqual(events.event_for_date(self.path, "2026-12-18"), "RBI Policy")
        self.assertEqual(events.event_for_date(self.path, "2026-12-17"), "")

    def test_bad_or_non_dict_file_returns_empty(self):
        self.path.write_text("{bad json", encoding="utf-8")
        self.assertEqual(events.load_event_calendar(self.path), {})
        self.path.write_text(json.dumps(["2027-02-01"]), encoding="utf-8")
        self.assertEqual(events.load_event_calendar(self.path), {})


if __name__ == "__main__":
    unittest.main()
