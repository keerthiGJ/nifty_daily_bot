"""Unit tests for broker_dhan.py (LTP, order reconcile, protective SL). No network calls."""
from __future__ import annotations

import sys
import threading
import time
import unittest
from datetime import date
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from bot import broker_dhan  # noqa: E402
from bot.broker_dhan import DhanClient, OptionContract  # noqa: E402

CONTRACT = OptionContract(
    security_id=64062,
    trading_symbol="NIFTY-Dec2026-25700-CE",
    strike=25700.0,
    option_type="CE",
    expiry=date(2026, 12, 29),
    lot_size=65,
)


def make_client(live: bool = False) -> DhanClient:
    c = object.__new__(DhanClient)
    c.live_trading = live
    c._ltp_lock = threading.Lock()
    c._ltp_cache = {}
    c._last_ticker_request = 0.0
    c._ltp_min_interval = 0.0
    c._ltp_cache_ttl = 1.0
    c._ltp_max_stale = 5.0
    c._ltp_attempts = 3
    c._ltp_retry_delay = 0.0
    c._ltp_fail_streak = 0
    c._ltp_last_fail = 0.0
    c._order_baselines = {}
    c._oc_lock = threading.Lock()
    c._last_oc_request = 0.0
    c._oc_min_interval = 0.0
    c._oc_cache = {}
    c._expiries_day = None
    c._expiries = []
    c._options_df = None
    c._cache_day = None
    c.instrument_csv = Path("data/api-scrip-master.csv")
    c.dhan = mock.MagicMock()
    c.dhan.NSE_FNO = "NSE_FNO"
    c.dhan.BUY = "BUY"
    c.dhan.SELL = "SELL"
    c.dhan.SL = "SL"
    c.dhan.MARKET = "MARKET"
    c.dhan.INTRA = "INTRA"
    return c


class ExtractLtpTests(unittest.TestCase):
    def test_nested_data_shape(self):
        resp = {"status": "success", "data": {"data": {"NSE_FNO": {"64062": {"last_price": 307.55}}}}}
        self.assertEqual(DhanClient._extract_ltp(resp, "NSE_FNO", 64062), 307.55)

    def test_flat_data_shape_and_close_fallback(self):
        resp = {"status": "success", "data": {"NSE_FNO": {"64062": {"close": "101.5"}}}}
        self.assertEqual(DhanClient._extract_ltp(resp, "NSE_FNO", 64062), 101.5)

    def test_bad_inputs_return_zero(self):
        for resp in (None, {}, {"status": "failure"}, {"status": "success", "data": None},
                     {"status": "success", "data": {"NSE_FNO": {"64062": {"last_price": "x"}}}},
                     {"status": "success", "data": {"NSE_FNO": {"99999": {"last_price": 10}}}}):
            self.assertEqual(DhanClient._extract_ltp(resp, "NSE_FNO", 64062), 0.0)


class GetLtpTests(unittest.TestCase):
    def test_success_and_cache(self):
        c = make_client()
        c.dhan.ticker_data.return_value = {"status": "success", "data": {"NSE_FNO": {"64062": {"last_price": 310}}}}
        self.assertEqual(c.get_ltp("NSE_FNO", 64062), 310.0)
        self.assertEqual(c.get_ltp("NSE_FNO", 64062), 310.0)
        self.assertEqual(c.dhan.ticker_data.call_count, 1)

    def test_retry_then_success(self):
        c = make_client()
        c.dhan.ticker_data.side_effect = [
            RuntimeError("timeout"),
            {"status": "failure"},
            {"status": "success", "data": {"NSE_FNO": {"64062": {"last_price": 300}}}},
        ]
        self.assertEqual(c.get_ltp("NSE_FNO", 64062), 300.0)
        self.assertEqual(c.dhan.ticker_data.call_count, 3)
        self.assertEqual(c._ltp_fail_streak, 0)

    def test_quote_fallback_after_ticker_fails(self):
        c = make_client()
        c.dhan.ticker_data.side_effect = RuntimeError("down")
        c.dhan.quote_data.return_value = {"status": "success", "data": {"NSE_FNO": {"64062": {"last_price": 290}}}}
        self.assertEqual(c.get_ltp("NSE_FNO", 64062), 290.0)
        c.dhan.quote_data.assert_called_once()

    def test_all_fail_returns_zero_and_counts_failure(self):
        c = make_client()
        c.dhan.ticker_data.side_effect = RuntimeError("down")
        c.dhan.quote_data.side_effect = RuntimeError("down too")
        self.assertEqual(c.get_ltp("NSE_FNO", 64062), 0.0)
        self.assertEqual(c._ltp_fail_streak, 1)
        self.assertEqual(c.dhan.ticker_data.call_count, 3)

    def test_stale_cache_used_within_limit(self):
        c = make_client()
        c._ltp_cache[("NSE_FNO", 64062)] = (305.0, time.monotonic() - 0.5)
        c.dhan.ticker_data.side_effect = RuntimeError("down")
        c.dhan.quote_data.side_effect = RuntimeError("down")
        # cache older than 1s ttl would refetch; force ttl 0 to test stale path
        c._ltp_cache_ttl = 0.0
        self.assertEqual(c.get_ltp("NSE_FNO", 64062), 305.0)

    def test_stale_cache_too_old_returns_zero(self):
        c = make_client()
        c._ltp_cache[("NSE_FNO", 64062)] = (305.0, time.monotonic() - 60.0)
        c._ltp_cache_ttl = 0.0
        c.dhan.ticker_data.side_effect = RuntimeError("down")
        c.dhan.quote_data.side_effect = RuntimeError("down")
        self.assertEqual(c.get_ltp("NSE_FNO", 64062), 0.0)

    def test_option_chain_fallback_nse_fno(self):
        c = make_client()
        c.dhan.ticker_data.side_effect = RuntimeError("down")
        c.dhan.quote_data.side_effect = RuntimeError("down")
        chain = {
            "status": "success",
            "data": {
                "data": {
                    "oc": {
                        "25700.000000": {
                            "ce": {"security_id": 64062, "last_price": 275.0},
                        }
                    },
                    "last_price": 25500.0,
                }
            },
        }
        c.dhan.option_chain.return_value = chain
        self.assertEqual(c.get_ltp("NSE_FNO", 64062), 275.0)
        self.assertEqual(c._ltp_fail_streak, 0)

    def test_option_chain_fallback_idx_i(self):
        c = make_client()
        c.dhan.ticker_data.side_effect = RuntimeError("down")
        c.dhan.quote_data.side_effect = RuntimeError("down")
        c.dhan.expiry_list.return_value = {"status": "success", "data": ["2026-12-29"]}
        chain = {
            "status": "success",
            "data": {
                "data": {
                    "oc": {},
                    "last_price": 25510.5,
                }
            },
        }
        c.dhan.option_chain.return_value = chain
        self.assertEqual(c.get_ltp("IDX_I", 13), 25510.5)

    def test_option_chain_fallback_fails_returns_zero(self):
        c = make_client()
        c.dhan.ticker_data.side_effect = RuntimeError("down")
        c.dhan.quote_data.side_effect = RuntimeError("down")
        c.dhan.option_chain.side_effect = RuntimeError("chain down")
        c.dhan.expiry_list.side_effect = RuntimeError("expiry down")
        self.assertEqual(c.get_ltp("NSE_FNO", 64062), 0.0)
        self.assertEqual(c._ltp_fail_streak, 1)


class ExecuteOrderTests(unittest.TestCase):
    def test_paper_uses_ltp_hint(self):
        c = make_client(live=False)
        ok, px, info = c.execute_market_order(CONTRACT, "BUY", 65, "ENT", ltp_hint=317.0)
        self.assertTrue(ok)
        self.assertEqual(px, 317.0)
        self.assertTrue(info.startswith("PAPER-"))
        c.dhan.place_order.assert_not_called()

    def test_paper_without_ltp_is_skipped(self):
        c = make_client(live=False)
        c.dhan.ticker_data.side_effect = RuntimeError("down")
        c.dhan.quote_data.side_effect = RuntimeError("down")
        ok, px, info = c.execute_market_order(CONTRACT, "BUY", 65, "ENT")
        self.assertFalse(ok)
        self.assertEqual(px, 0.0)
        self.assertIn("LTP unavailable", info)

    def test_live_buy_refused_when_activity_exists(self):
        c = make_client(live=True)
        with mock.patch.object(c, "_pos_summary", return_value=(True, {"net": 65, "buy_qty": 65, "sell_qty": 0, "buy_avg": 310, "sell_avg": 0})):
            ok, _, info = c.execute_market_order(CONTRACT, "BUY", 65, "ENT", ltp_hint=310)
        self.assertFalse(ok)
        self.assertIn("refusing duplicate BUY", info)
        c.dhan.place_order.assert_not_called()

    def test_live_sell_already_flat_is_reconciled(self):
        c = make_client(live=True)
        pos = {"net": 0, "buy_qty": 65, "sell_qty": 65, "buy_avg": 310, "sell_avg": 315}
        with mock.patch.object(c, "_pos_summary", return_value=(True, pos)):
            ok, px, info = c.execute_market_order(CONTRACT, "SELL", 65, "EXIT", ltp_hint=300)
        self.assertTrue(ok)
        self.assertEqual(px, 315)
        self.assertEqual(info, "RECONCILED_ALREADY_SOLD")
        c.dhan.place_order.assert_not_called()

    def test_live_sell_without_ltp_uses_position_avg(self):
        c = make_client(live=True)
        pos = {"net": 0, "buy_qty": 65, "sell_qty": 65, "buy_avg": 310, "sell_avg": 0}
        with mock.patch.object(c, "_pos_summary", return_value=(True, pos)):
            ok, px, info = c.execute_market_order(CONTRACT, "SELL", 65, "EXIT", ltp_hint=300)
        self.assertTrue(ok)
        self.assertEqual(px, 300)  # falls back to ltp_hint
        self.assertEqual(info, "RECONCILED_ALREADY_SOLD")


class ResolveOrderTests(unittest.TestCase):
    def test_order_status_filled(self):
        c = make_client(live=True)
        with mock.patch.object(c, "_order_status", return_value=("FILLED", 312.0, "TRADED")):
            self.assertEqual(c.resolve_order(CONTRACT, "BUY", 65, "O1"), ("FILLED", 312.0, "TRADED"))
        c._pos_summary = mock.MagicMock()

    def test_order_status_failed(self):
        c = make_client(live=True)
        with mock.patch.object(c, "_order_status", return_value=("FAILED", 0.0, "REJECTED")):
            res, px, detail = c.resolve_order(CONTRACT, "BUY", 65, "O1")
        self.assertEqual((res, px), ("FAILED", 0.0))

    def test_pending_buy_filled_by_baseline_delta(self):
        c = make_client(live=True)
        c._order_baselines["O1"] = {"net": 0, "buy_qty": 0, "sell_qty": 0, "buy_avg": 0, "sell_avg": 0}
        pos = {"net": 65, "buy_qty": 65, "sell_qty": 0, "buy_avg": 311, "sell_avg": 0}
        with mock.patch.object(c, "_order_status", return_value=("PENDING", 0.0, "TRANSIT")), \
             mock.patch.object(c, "_pos_summary", return_value=(True, pos)):
            self.assertEqual(c.resolve_order(CONTRACT, "BUY", 65, "O1"), ("FILLED", 311, "reconciled from positions"))

    def test_pending_buy_partial_fill_not_accepted(self):
        c = make_client(live=True)
        c._order_baselines["O1"] = {"net": 0, "buy_qty": 0, "sell_qty": 0, "buy_avg": 0, "sell_avg": 0}
        pos = {"net": 32, "buy_qty": 32, "sell_qty": 0, "buy_avg": 311, "sell_avg": 0}
        with mock.patch.object(c, "_order_status", return_value=("PENDING", 0.0, "TRANSIT")), \
             mock.patch.object(c, "_pos_summary", return_value=(True, pos)):
            res, _, detail = c.resolve_order(CONTRACT, "BUY", 65, "O1")
        self.assertEqual(res, "UNKNOWN")

    def test_pending_sell_filled_by_baseline_delta_uses_ltp_if_no_avg(self):
        c = make_client(live=True)
        c._order_baselines["O2"] = {"net": 65, "buy_qty": 65, "sell_qty": 0, "buy_avg": 310, "sell_avg": 0}
        pos = {"net": 0, "buy_qty": 65, "sell_qty": 65, "buy_avg": 310, "sell_avg": 0}
        with mock.patch.object(c, "_order_status", return_value=("PENDING", 0.0, "TRANSIT")), \
             mock.patch.object(c, "_pos_summary", return_value=(True, pos)), \
             mock.patch.object(c, "get_ltp", return_value=320.0):
            self.assertEqual(c.resolve_order(CONTRACT, "SELL", 65, "O2"), ("FILLED", 320.0, "reconciled from positions"))

    def test_no_baseline_sell_flat_accepted(self):
        c = make_client(live=True)
        pos = {"net": 0, "buy_qty": 65, "sell_qty": 65, "buy_avg": 310, "sell_avg": 318}
        with mock.patch.object(c, "_order_status", return_value=("PENDING", 0.0, "TRANSIT")), \
             mock.patch.object(c, "_pos_summary", return_value=(True, pos)):
            self.assertEqual(c.resolve_order(CONTRACT, "SELL", 65, "O3"), ("FILLED", 318, "reconciled from positions"))

    def test_no_baseline_buy_never_guessed(self):
        c = make_client(live=True)
        pos = {"net": 65, "buy_qty": 65, "sell_qty": 0, "buy_avg": 310, "sell_avg": 0}
        with mock.patch.object(c, "_order_status", return_value=("PENDING", 0.0, "TRANSIT")), \
             mock.patch.object(c, "_pos_summary", return_value=(True, pos)):
            res, _, _ = c.resolve_order(CONTRACT, "BUY", 65, "O4")
        self.assertEqual(res, "UNKNOWN")

    def test_positions_api_failure_returns_unknown(self):
        c = make_client(live=True)
        with mock.patch.object(c, "_order_status", return_value=("PENDING", 0.0, "TRANSIT")), \
             mock.patch.object(c, "_pos_summary", return_value=(False, None)):
            res, _, detail = c.resolve_order(CONTRACT, "BUY", 65, "O5")
        self.assertEqual(res, "UNKNOWN")
        self.assertIn("positions_api_ok=False", detail)

    def test_allow_cancel_success_marks_failed(self):
        c = make_client(live=True)
        c.dhan.cancel_order.return_value = {"status": "success"}
        with mock.patch.object(c, "_order_status", side_effect=[("PENDING", 0.0, "TRANSIT"), ("FAILED", 0.0, "CANCELLED")]), \
             mock.patch.object(c, "_pos_summary", return_value=(False, None)), \
             mock.patch.object(broker_dhan.time, "sleep"):
            res, _, detail = c.resolve_order(CONTRACT, "BUY", 65, "O6", allow_cancel=True)
        self.assertEqual(res, "FAILED")
        self.assertIn("cancelled", detail)

    def test_cancel_rejected_and_still_pending_stays_unknown(self):
        c = make_client(live=True)
        c.dhan.cancel_order.return_value = {"status": "failure"}
        with mock.patch.object(c, "_order_status", side_effect=[("PENDING", 0.0, "TRANSIT"), ("PENDING", 0.0, "TRANSIT"), ("PENDING", 0.0, "TRANSIT")]), \
             mock.patch.object(c, "_pos_summary", return_value=(False, None)), \
             mock.patch.object(broker_dhan.time, "sleep"):
            res, _, _ = c.resolve_order(CONTRACT, "BUY", 65, "O7", allow_cancel=True)
        self.assertEqual(res, "UNKNOWN")


class ProtectiveSlTests(unittest.TestCase):
    def test_paper_does_not_place_sl(self):
        c = make_client(live=False)
        self.assertEqual(c.place_protective_sl(CONTRACT, 65, 280.0), (False, ""))
        c.dhan.place_order.assert_not_called()

    def test_invalid_trigger_rejected(self):
        c = make_client(live=True)
        self.assertEqual(c.place_protective_sl(CONTRACT, 65, 0.0), (False, ""))
        self.assertEqual(c.place_protective_sl(CONTRACT, 0, 280.0), (False, ""))

    def test_place_success(self):
        c = make_client(live=True)
        c.dhan.place_order.return_value = {"status": "success", "data": {"orderId": "SL1"}}
        self.assertEqual(c.place_protective_sl(CONTRACT, 65, 280.123), (True, "SL1"))
        kwargs = c.dhan.place_order.call_args.kwargs
        self.assertEqual(kwargs["trigger_price"], 280.12)
        self.assertEqual(kwargs["transaction_type"], "SELL")
        self.assertEqual(kwargs["order_type"], "SL")

    def test_place_rejected_or_exception(self):
        c = make_client(live=True)
        c.dhan.place_order.return_value = {"status": "failure"}
        self.assertEqual(c.place_protective_sl(CONTRACT, 65, 280.0), (False, ""))
        c.dhan.place_order.side_effect = RuntimeError("api down")
        self.assertEqual(c.place_protective_sl(CONTRACT, 65, 280.0), (False, ""))

    def test_cancel_sl_already_filled(self):
        c = make_client(live=True)
        with mock.patch.object(c, "_order_status", return_value=("FILLED", 280.0, "TRADED")):
            self.assertEqual(c.cancel_protective_sl("SL1"), ("FILLED", 280.0, "TRADED"))
        c.dhan.cancel_order.assert_not_called()

    def test_cancel_sl_already_cancelled_or_rejected(self):
        c = make_client(live=True)
        with mock.patch.object(c, "_order_status", return_value=("FAILED", 0.0, "CANCELLED")):
            res, px, _ = c.cancel_protective_sl("SL1")
        self.assertEqual((res, px), ("CANCELLED", 0.0))

    def test_cancel_sl_pending_then_cancelled(self):
        c = make_client(live=True)
        c.dhan.cancel_order.return_value = {"status": "success"}
        with mock.patch.object(c, "_order_status", side_effect=[("PENDING", 0.0, "TRANSIT"), ("FAILED", 0.0, "CANCELLED")]), \
             mock.patch.object(broker_dhan.time, "sleep"):
            res, _, _ = c.cancel_protective_sl("SL1")
        self.assertEqual(res, "CANCELLED")

    def test_cancel_sl_pending_then_filled(self):
        c = make_client(live=True)
        with mock.patch.object(c, "_order_status", side_effect=[("PENDING", 0.0, "TRANSIT"), ("FILLED", 279.0, "TRADED")]), \
             mock.patch.object(broker_dhan.time, "sleep"):
            res, px, _ = c.cancel_protective_sl("SL1")
        self.assertEqual((res, px), ("FILLED", 279.0))

    def test_cancel_sl_still_pending(self):
        c = make_client(live=True)
        c.dhan.cancel_order.side_effect = RuntimeError("down")
        with mock.patch.object(c, "_order_status", return_value=("PENDING", 0.0, "TRANSIT")), \
             mock.patch.object(broker_dhan.time, "sleep"):
            res, _, _ = c.cancel_protective_sl("SL1")
        self.assertEqual(res, "PENDING")


if __name__ == "__main__":
    unittest.main(verbosity=2)
