"""Unit tests for trap-filter helpers (day skip, wick ratio, gap filter)."""
from __future__ import annotations

import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import pandas as pd

from bot import paper_filters  # noqa: E402


class ParseSkipDaysTests(unittest.TestCase):
    def test_parses_valid(self):
        self.assertEqual(paper_filters.parse_skip_trading_days("0,2,4"), {0, 2, 4})

    def test_ignores_invalid(self):
        self.assertEqual(paper_filters.parse_skip_trading_days("abc,7,-1,1"), {1})

    def test_empty(self):
        self.assertEqual(paper_filters.parse_skip_trading_days(""), set())


class WickRatioTests(unittest.TestCase):
    def _df(self, high, low, close):
        return pd.DataFrame([{"high": high, "low": low, "close": close}])

    def test_disabled_when_zero(self):
        df = self._df(100, 90, 91)  # long upper wick
        self.assertTrue(paper_filters.wick_ratio_ok(df, "LONG", 0.0))

    def test_long_wicky_bar_blocked(self):
        df = self._df(100, 90, 91)
        self.assertFalse(paper_filters.wick_ratio_ok(df, "LONG", 0.3))

    def test_long_clean_bar_allowed(self):
        df = self._df(100, 90, 99)
        self.assertTrue(paper_filters.wick_ratio_ok(df, "LONG", 0.3))

    def test_short_wicky_bar_blocked(self):
        # close near high while low is far below -> long lower wick (trap)
        df = self._df(100, 90, 99)
        self.assertFalse(paper_filters.wick_ratio_ok(df, "SHORT", 0.3))

    def test_flat_bar_passes(self):
        df = self._df(100, 100, 100)
        self.assertTrue(paper_filters.wick_ratio_ok(df, "LONG", 0.3))

    def test_none_df_passes(self):
        self.assertTrue(paper_filters.wick_ratio_ok(None, "LONG", 0.3))


class ConsolidationTests(unittest.TestCase):
    def _df(self, highs, lows, closes):
        rows = [{"high": h, "low": l, "close": c} for h, l, c in zip(highs, lows, closes)]
        return pd.DataFrame(rows)

    def test_disabled_when_zero(self):
        df = self._df([100, 100], [99.9, 99.9], [99.95, 99.95])
        self.assertTrue(paper_filters.consolidation_ok(df, 15, 0.0))

    def test_tight_range_blocked(self):
        df = self._df([100.0, 100.1], [99.9, 100.0], [100.0, 100.0])
        self.assertFalse(paper_filters.consolidation_ok(df, 15, 0.5))

    def test_wide_range_allowed(self):
        df = self._df([102.0, 103.0], [98.0, 97.0], [100.0, 100.0])
        self.assertTrue(paper_filters.consolidation_ok(df, 15, 0.5))

    def test_none_passes(self):
        self.assertTrue(paper_filters.consolidation_ok(None, 15, 0.5))


class PivotTests(unittest.TestCase):
    def test_compute_pivot(self):
        p = paper_filters.compute_pivot(102.0, 98.0, 100.0)
        self.assertAlmostEqual(p, 100.0)

    def test_near_pivot(self):
        self.assertTrue(paper_filters.near_pivot(100.0, 100.05, 0.1))
        self.assertFalse(paper_filters.near_pivot(100.0, 105.0, 0.1))

    def test_disabled_proximity(self):
        self.assertFalse(paper_filters.near_pivot(100.0, 100.0, 0.0))


class MtfTrendTests(unittest.TestCase):
    def _df(self, closes):
        import pandas as pd
        base = pd.Timestamp("2026-12-16 09:15:00")
        rows = []
        for i, c in enumerate(closes):
            ts = base + pd.Timedelta(minutes=i)
            rows.append({"timestamp": ts, "open": c, "high": c, "low": c, "close": c})
        return pd.DataFrame(rows)

    def test_none_passes(self):
        self.assertTrue(paper_filters.mtf_trend_ok(None, "LONG"))

    def test_short_series_passes(self):
        df = self._df([100.0] * 10)
        self.assertTrue(paper_filters.mtf_trend_ok(df, "LONG"))


class GapFilterTests(unittest.TestCase):
    def test_inactive_when_disabled(self):
        class Cfg:
            gap_filter_enabled = False
            gap_max_pct = 1.0
        import datetime as _dt
        blocked, reason, pc = paper_filters.prepare_gap_filter(mock.MagicMock(), Cfg(), _dt.date(2026, 12, 17))
        self.assertFalse(blocked)

    def test_blocked_on_fetch_failure(self):
        class Cfg:
            gap_filter_enabled = True
            gap_max_pct = 1.0
        client = mock.MagicMock()
        client.fetch_nifty_daily_ohlc.side_effect = RuntimeError("down")
        import datetime as dt
        blocked, reason, pc = paper_filters.prepare_gap_filter(client, Cfg(), dt.date(2026, 12, 17))
        self.assertTrue(blocked)


if __name__ == "__main__":
    unittest.main()