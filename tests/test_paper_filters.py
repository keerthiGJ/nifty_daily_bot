"""Unit tests for PAPER-only PF / option-chain filters, config, and Dhan fetchers."""
from __future__ import annotations

import os
import sys
import threading
import unittest
from datetime import date, time as dt_time, timedelta
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

import pandas as pd

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from bot import broker_dhan  # noqa: E402
from bot import paper_filters  # noqa: E402
from bot.broker_dhan import DhanClient  # noqa: E402
from bot.config import BotConfig  # noqa: E402

TODAY = date(2026, 12, 16)


def make_cfg(**over):
    base = dict(
        live_trading=False,
        paper_pf_filter_enabled=True,
        paper_prev_day_range_max_pct=1.5,
        paper_atr14_max_pct=1.6,
        last_entry_time=dt_time(13, 30),
        paper_last_entry_time=dt_time(9, 45),
        paper_oi_filter_enabled=False,
        paper_oi_pcr_min=0.7,
        paper_oi_pcr_max=1.6,
        paper_oi_near_pct=0.25,
    )
    base.update(over)
    return SimpleNamespace(**base)


def make_daily(n=16, end_day=date(2026, 12, 15), high=101.0, low=99.0, close=100.0):
    days = []
    d = end_day
    while len(days) < n:
        if d.weekday() < 5:
            days.append(d)
        d -= timedelta(days=1)
    days.reverse()
    return pd.DataFrame(
        {
            "date": days,
            "open": [close] * n,
            "high": [high] * n,
            "low": [low] * n,
            "close": [close] * n,
        }
    )


def sample_chain():
    return {
        "status": "success",
        "data": {
            "last_price": 112.0,
            "oc": {
                "100": {"ce": {"oi": 100}, "pe": {"oi": 1000}},
                "110": {"ce": {"oi": 500}, "pe": {"oi": 500}},
                "120": {"ce": {"oi": 1000}, "pe": {"oi": 100}},
            },
        },
    }


class PriorDayMetricsTests(unittest.TestCase):
    def test_metric_values_and_today_future_excluded(self):
        daily = make_daily(16, high=101.0, low=99.0, close=100.0)
        rows = pd.concat(
            [
                daily,
                pd.DataFrame(
                    {"date": [TODAY, TODAY + timedelta(days=1)], "open": [150.0, 150.0],
                     "high": [200.0, 200.0], "low": [50.0, 50.0], "close": [150.0, 150.0]}
                ),
            ]
        )
        prev_range, atr14 = paper_filters.compute_prior_day_metrics(rows, TODAY)
        self.assertAlmostEqual(prev_range, 2.0, places=4)
        self.assertAlmostEqual(atr14, 2.0, places=4)

    def test_previous_day_range_uses_prev_high_low_and_close(self):
        daily = make_daily(16, high=101.0, low=99.0, close=100.0)
        daily.loc[daily.index[-1], "high"] = 103.0
        prev_range, atr14 = paper_filters.compute_prior_day_metrics(daily, TODAY)
        self.assertAlmostEqual(prev_range, 4.0, places=4)
        self.assertAlmostEqual(atr14, 30.0 / 14.0, places=4)

    def test_insufficient_history_returns_none(self):
        self.assertEqual(paper_filters.compute_prior_day_metrics(make_daily(14), TODAY), (None, None))
        self.assertEqual(paper_filters.compute_prior_day_metrics(pd.DataFrame(), TODAY), (None, None))
        self.assertEqual(paper_filters.compute_prior_day_metrics(None, TODAY), (None, None))

    def test_timestamp_only_daily_frame_is_supported_and_weekends_ignored(self):
        daily = make_daily(16, high=101.0, low=99.0, close=100.0)
        days = daily["date"].tolist()
        daily = daily.drop(columns=["date"])
        daily["timestamp"] = pd.to_datetime(days)
        extra = pd.DataFrame(
            {"timestamp": [pd.Timestamp("2026-12-12")], "open": [1.0], "high": [999.0], "low": [1.0], "close": [1.0]}
        )
        prev_range, atr14 = paper_filters.compute_prior_day_metrics(pd.concat([daily, extra]), TODAY)
        self.assertAlmostEqual(prev_range, 2.0, places=4)
        self.assertAlmostEqual(atr14, 2.0, places=4)


class PFFilterEvaluationTests(unittest.TestCase):
    def test_inactive_in_live_even_with_high_metrics(self):
        cfg = make_cfg(live_trading=True, paper_pf_filter_enabled=True)
        daily = make_daily(16, high=110.0, low=90.0, close=100.0)
        state = paper_filters.evaluate_paper_pf_filter(cfg, daily, TODAY)
        self.assertFalse(state.active)
        self.assertTrue(state.allowed)
        self.assertFalse(paper_filters.prepare_paper_pf_filter(mock.Mock(), cfg, TODAY).active)

    def test_inactive_when_paper_filter_disabled(self):
        cfg = make_cfg(paper_pf_filter_enabled=False)
        daily = make_daily(16, high=110.0, low=90.0, close=100.0)
        state = paper_filters.evaluate_paper_pf_filter(cfg, daily, TODAY)
        self.assertFalse(state.active)
        self.assertTrue(state.allowed)

    def test_paper_allows_below_thresholds(self):
        cfg = make_cfg()
        daily = make_daily(16, high=100.7, low=99.3, close=100.0)
        state = paper_filters.evaluate_paper_pf_filter(cfg, daily, TODAY)
        self.assertTrue(state.active)
        self.assertTrue(state.allowed)
        self.assertAlmostEqual(state.prev_day_range_pct, 1.4, places=4)
        self.assertAlmostEqual(state.atr14_pct, 1.4, places=4)

    def test_paper_blocks_at_or_above_thresholds(self):
        cfg = make_cfg()
        daily = make_daily(16, high=101.5, low=100.0, close=100.0)
        state = paper_filters.evaluate_paper_pf_filter(cfg, daily, TODAY)
        self.assertTrue(state.active)
        self.assertFalse(state.allowed)
        self.assertIn("prev day range", state.reason)

        daily2 = make_daily(16, high=101.6, low=99.0, close=100.0)
        state2 = paper_filters.evaluate_paper_pf_filter(cfg, daily2, TODAY)
        self.assertFalse(state2.allowed)
        self.assertIn("ATR14", state2.reason)

    def test_zero_threshold_disables_that_check(self):
        cfg = make_cfg(paper_prev_day_range_max_pct=0.0, paper_atr14_max_pct=0.0)
        daily = make_daily(16, high=150.0, low=50.0, close=100.0)
        state = paper_filters.evaluate_paper_pf_filter(cfg, daily, TODAY)
        self.assertTrue(state.active)
        self.assertTrue(state.allowed)

    def test_missing_or_short_history_fails_closed_in_paper(self):
        cfg = make_cfg()
        for daily in (None, pd.DataFrame(), make_daily(14)):
            state = paper_filters.evaluate_paper_pf_filter(cfg, daily, TODAY)
            self.assertTrue(state.active)
            self.assertFalse(state.allowed)
            self.assertIn("insufficient", state.reason)

    def test_effective_last_entry_time_paper_only(self):
        cfg = make_cfg()
        self.assertEqual(paper_filters.effective_last_entry_time(cfg), dt_time(9, 45))
        self.assertEqual(
            paper_filters.effective_last_entry_time(make_cfg(last_entry_time=dt_time(9, 30))),
            dt_time(9, 30),
        )
        self.assertEqual(
            paper_filters.effective_last_entry_time(make_cfg(live_trading=True)),
            dt_time(13, 30),
        )
        self.assertEqual(
            paper_filters.effective_last_entry_time(make_cfg(paper_pf_filter_enabled=False)),
            dt_time(13, 30),
        )


class PreparePFFilterTests(unittest.TestCase):
    def test_paper_uses_daily_fetch_and_allows(self):
        cfg = make_cfg()
        client = mock.Mock()
        client.fetch_nifty_daily_ohlc.return_value = make_daily(16, high=100.7, low=99.3, close=100.0)
        state = paper_filters.prepare_paper_pf_filter(client, cfg, TODAY)
        self.assertTrue(state.active)
        self.assertTrue(state.allowed)
        client.fetch_nifty_daily_ohlc.assert_called_once_with(days=60)

    def test_live_or_disabled_makes_no_api_call(self):
        client = mock.Mock()
        for cfg in (make_cfg(live_trading=True), make_cfg(paper_pf_filter_enabled=False)):
            state = paper_filters.prepare_paper_pf_filter(client, cfg, TODAY)
            self.assertFalse(state.active)
        client.fetch_nifty_daily_ohlc.assert_not_called()

    def test_fetch_failure_blocks_entries(self):
        cfg = make_cfg()
        client = mock.Mock()
        client.fetch_nifty_daily_ohlc.side_effect = RuntimeError("daily down")
        state = paper_filters.prepare_paper_pf_filter(client, cfg, TODAY)
        self.assertTrue(state.active)
        self.assertFalse(state.allowed)
        self.assertIn("prior-day data unavailable", state.reason)


class OptionChainMetricsTests(unittest.TestCase):
    def test_pcr_max_pain_and_oi_levels(self):
        metrics = paper_filters.compute_option_chain_metrics(sample_chain(), expiry="2026-12-22")
        self.assertEqual(metrics.spot, 112.0)
        self.assertAlmostEqual(metrics.pcr, 1.0, places=4)
        self.assertEqual(metrics.max_pain, 110.0)
        self.assertEqual(metrics.oi_support, 100.0)
        self.assertEqual(metrics.oi_resistance, 120.0)
        self.assertEqual(metrics.expiry, "2026-12-22")

    def test_bad_chain_raises_value_error(self):
        bad = [
            None,
            {},
            {"data": {}},
            {"data": {"last_price": 100, "oc": {}}},
            {"data": {"last_price": 0, "oc": {"100": {"ce": {"oi": 1}, "pe": {"oi": 1}}}}},
            {"data": {"last_price": 100, "oc": {"100": {"ce": {"oi": 0}, "pe": {"oi": 0}}}}},
        ]
        for chain in bad:
            with self.assertRaises(ValueError):
                paper_filters.compute_option_chain_metrics(chain)


class OptionChainFilterTests(unittest.TestCase):
    def metrics(self, **over):
        base = dict(spot=112.0, pcr=1.0, max_pain=110.0, oi_support=100.0, oi_resistance=120.0, expiry="")
        base.update(over)
        return paper_filters.OptionChainMetrics(**base)

    def test_inactive_in_live_or_disabled(self):
        m = self.metrics(pcr=9.0, spot=200.0)
        for cfg in (
            make_cfg(live_trading=True, paper_oi_filter_enabled=True),
            make_cfg(paper_oi_filter_enabled=False),
        ):
            state = paper_filters.evaluate_paper_oi_filter(cfg, "LONG", m)
            self.assertFalse(state.active)
            self.assertTrue(state.allowed)

    def test_allows_long_and_short_in_good_zone(self):
        cfg = make_cfg(paper_oi_filter_enabled=True)
        long_state = paper_filters.evaluate_paper_oi_filter(cfg, "LONG", self.metrics(spot=112.0))
        self.assertTrue(long_state.active)
        self.assertTrue(long_state.allowed)
        short_state = paper_filters.evaluate_paper_oi_filter(
            cfg, "SHORT", self.metrics(spot=108.0, max_pain=110.0)
        )
        self.assertTrue(short_state.allowed)

    def test_long_blocked_by_pcr_max_pain_and_resistance(self):
        cfg = make_cfg(paper_oi_filter_enabled=True)
        low_pcr = paper_filters.evaluate_paper_oi_filter(cfg, "CE", self.metrics(pcr=0.5))
        self.assertFalse(low_pcr.allowed)
        self.assertIn("PCR", low_pcr.reason)

        below_pain = paper_filters.evaluate_paper_oi_filter(cfg, "LONG", self.metrics(spot=105.0, max_pain=110.0))
        self.assertFalse(below_pain.allowed)
        self.assertIn("max pain", below_pain.reason)

        near_res = paper_filters.evaluate_paper_oi_filter(cfg, "LONG", self.metrics(spot=119.8, max_pain=110.0))
        self.assertFalse(near_res.allowed)
        self.assertIn("resistance", near_res.reason)

    def test_short_blocked_by_pcr_max_pain_and_support(self):
        cfg = make_cfg(paper_oi_filter_enabled=True)
        high_pcr = paper_filters.evaluate_paper_oi_filter(cfg, "PE", self.metrics(pcr=1.8))
        self.assertFalse(high_pcr.allowed)
        self.assertIn("PCR", high_pcr.reason)

        above_pain = paper_filters.evaluate_paper_oi_filter(cfg, "SHORT", self.metrics(spot=112.0, max_pain=110.0))
        self.assertFalse(above_pain.allowed)
        self.assertIn("max pain", above_pain.reason)

        near_sup = paper_filters.evaluate_paper_oi_filter(
            cfg, "SHORT", self.metrics(spot=100.2, max_pain=110.0, oi_support=100.0)
        )
        self.assertFalse(near_sup.allowed)
        self.assertIn("support", near_sup.reason)

    def test_near_pct_zero_disables_room_check(self):
        cfg = make_cfg(paper_oi_filter_enabled=True, paper_oi_near_pct=0.0)
        state = paper_filters.evaluate_paper_oi_filter(cfg, "LONG", self.metrics(spot=119.8, max_pain=110.0))
        self.assertTrue(state.allowed)

    def test_missing_metrics_fails_closed_with_error(self):
        cfg = make_cfg(paper_oi_filter_enabled=True)
        state = paper_filters.evaluate_paper_oi_filter(cfg, "LONG", None, error="api down")
        self.assertTrue(state.active)
        self.assertFalse(state.allowed)
        self.assertIn("option chain unavailable", state.reason)
        self.assertIn("api down", state.reason)


class ConfigTests(unittest.TestCase):
    def test_pf_and_oi_filter_defaults(self):
        env = {"DHAN_CLIENT_CODE": "c", "DHAN_ACCESS_TOKEN": "t"}
        with mock.patch.dict(os.environ, env, clear=True):
            cfg = BotConfig.from_env()
        self.assertFalse(cfg.live_trading)
        self.assertTrue(cfg.paper_pf_filter_enabled)
        self.assertEqual(cfg.paper_prev_day_range_max_pct, 1.5)
        self.assertEqual(cfg.paper_atr14_max_pct, 1.6)
        self.assertEqual(cfg.paper_last_entry_time, dt_time(9, 45))
        self.assertFalse(cfg.paper_oi_filter_enabled)
        self.assertEqual(cfg.paper_oi_pcr_min, 0.7)
        self.assertEqual(cfg.paper_oi_pcr_max, 1.6)
        self.assertEqual(cfg.paper_oi_near_pct, 0.25)

    def test_state_and_log_file_env_overrides(self):
        env = {
            "DHAN_CLIENT_CODE": "c",
            "DHAN_ACCESS_TOKEN": "t",
            "STATE_FILE": "state_custom.json",
            "LOG_FILE": "log_custom.txt",
        }
        with mock.patch.dict(os.environ, env, clear=True):
            cfg = BotConfig.from_env()
        self.assertEqual(cfg.state_file.name, "state_custom.json")
        self.assertEqual(cfg.log_file.name, "log_custom.txt")

    def test_pf_and_oi_filter_env_overrides(self):
        env = {
            "DHAN_CLIENT_CODE": "c",
            "DHAN_ACCESS_TOKEN": "t",
            "PAPER_PF_FILTER_ENABLED": "false",
            "PAPER_PREV_DAY_RANGE_MAX_PCT": "1.2",
            "PAPER_ATR14_MAX_PCT": "1.4",
            "PAPER_LAST_ENTRY_TIME": "10:15",
            "LAST_ENTRY_TIME": "13:45",
            "PAPER_OI_FILTER_ENABLED": "true",
            "PAPER_OI_PCR_MIN": "0.8",
            "PAPER_OI_PCR_MAX": "1.5",
            "PAPER_OI_NEAR_PCT": "0.4",
        }
        with mock.patch.dict(os.environ, env, clear=True):
            cfg = BotConfig.from_env()
        self.assertFalse(cfg.paper_pf_filter_enabled)
        self.assertEqual(cfg.paper_prev_day_range_max_pct, 1.2)
        self.assertEqual(cfg.paper_atr14_max_pct, 1.4)
        self.assertEqual(cfg.paper_last_entry_time, dt_time(10, 15))
        self.assertEqual(cfg.last_entry_time, dt_time(13, 45))
        self.assertTrue(cfg.paper_oi_filter_enabled)
        self.assertEqual(cfg.paper_oi_pcr_min, 0.8)
        self.assertEqual(cfg.paper_oi_pcr_max, 1.5)
        self.assertEqual(cfg.paper_oi_near_pct, 0.4)


class DhanFetchTests(unittest.TestCase):
    def make_client(self):
        c = object.__new__(DhanClient)
        c.dhan = mock.MagicMock()
        c._oc_lock = threading.Lock()
        c._last_oc_request = 0.0
        c._oc_min_interval = 0.0
        c._expiries_day = None
        c._expiries = []
        c._oc_cache = {}
        return c

    def test_parses_daily_response(self):
        c = self.make_client()
        c.dhan.historical_daily_data.return_value = {
            "status": "success",
            "data": {
                "timestamp": [1765830600000, 1765917000000],
                "open": [100.0, 102.0],
                "high": [105.0, 106.0],
                "low": [99.0, 101.0],
                "close": [104.0, 103.0],
                "volume": [0, 0],
            },
        }
        out = c.fetch_nifty_daily_ohlc(days=10)
        self.assertEqual(len(out), 2)
        self.assertEqual(list(out.columns), ["timestamp", "open", "high", "low", "close"])
        self.assertLess(out.iloc[0]["timestamp"], out.iloc[1]["timestamp"])
        kwargs = c.dhan.historical_daily_data.call_args.kwargs
        self.assertEqual(kwargs["security_id"], "13")
        self.assertEqual(kwargs["exchange_segment"], "IDX_I")
        self.assertEqual(kwargs["instrument_type"], "INDEX")

    def test_empty_or_failed_daily_response_raises(self):
        c = self.make_client()
        c.dhan.historical_daily_data.return_value = {"status": "failure", "data": None}
        with mock.patch.object(broker_dhan.time, "sleep"):
            with self.assertRaises(RuntimeError):
                c.fetch_nifty_daily_ohlc(days=10)

    def test_option_chain_uses_expiry_list_cache_and_chain_cache(self):
        c = self.make_client()
        c.dhan.expiry_list.return_value = {"status": "success", "data": ["2099-01-01", "2099-01-08"]}
        chain = sample_chain()
        c.dhan.option_chain.return_value = chain
        r1 = c.fetch_nifty_option_chain()
        r2 = c.fetch_nifty_option_chain()
        self.assertEqual(r1, chain)
        self.assertEqual(r2, chain)
        c.dhan.expiry_list.assert_called_once_with(13, "IDX_I")
        c.dhan.option_chain.assert_called_once_with(13, "IDX_I", "2099-01-01")

    def test_explicit_expiry_skips_expiry_list(self):
        c = self.make_client()
        c.dhan.option_chain.return_value = sample_chain()
        c.fetch_nifty_option_chain(expiry="2026-12-22")
        c.dhan.expiry_list.assert_not_called()
        c.dhan.option_chain.assert_called_once_with(13, "IDX_I", "2026-12-22")


if __name__ == "__main__":
    unittest.main(verbosity=2)
