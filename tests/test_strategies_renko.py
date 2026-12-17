"""Unit tests: bot.strategies (resample, Bollinger, ORB, Renko engine) and bot.renko core.

Test IDs: ST-*, BB-*, ORB-*, RK-*.
"""
from __future__ import annotations

from datetime import datetime, timedelta

import numpy as np
import pandas as pd
import pytest

from bot.renko import (
    RenkoConfig,
    RenkoSignalState,
    RenkoState,
    _ema_np,
    build_renko_bricks,
    evaluate_renko_entry,
    evaluate_renko_exit,
)
from bot.strategies import (
    BollingerBandsEngine,
    ORBEngine,
    RenkoEngine,
    TradeDecision,
    resample_1m_to_5m,
)


# ----------------------------------------------------------------- helpers
def bars_1m(start: datetime, closes, spread: float = 0.05) -> pd.DataFrame:
    rows = []
    for i, c in enumerate(closes):
        rows.append(
            {
                "timestamp": start + timedelta(minutes=i),
                "open": c,
                "high": c + spread,
                "low": c - spread,
                "close": c,
            }
        )
    return pd.DataFrame(rows)


def bars_from_5m_closes(closes, start=datetime(2026, 12, 14, 9, 15), spread=0.05) -> pd.DataFrame:
    """Each 5m close is expanded into 5 flat 1m bars so the 5m candle close == given value."""
    flat = []
    for c in closes:
        flat.extend([c] * 5)
    return bars_1m(start, flat, spread)


# ----------------------------------------------------------------- resample
class TestResample:
    def test_ST01_empty_returns_empty_with_columns(self):
        out = resample_1m_to_5m(pd.DataFrame(columns=["timestamp", "open", "high", "low", "close"]))
        assert out.empty
        assert list(out.columns) == ["timestamp", "open", "high", "low", "close"]

    def test_ST02_complete_bucket_ohlc_correct(self):
        df = pd.DataFrame(
            {
                "timestamp": [datetime(2026, 12, 14, 9, 15 + i) for i in range(5)],
                "open": [10, 11, 12, 13, 14],
                "high": [15, 16, 17, 18, 19],
                "low": [5, 4, 6, 7, 8],
                "close": [11, 12, 13, 14, 15],
            }
        )
        out = resample_1m_to_5m(df)
        assert len(out) == 1
        r = out.iloc[0]
        assert (r["open"], r["high"], r["low"], r["close"]) == (10, 19, 4, 15)
        assert r["timestamp"] == pd.Timestamp("2026-12-14 09:15")

    def test_ST03_incomplete_bucket_dropped(self):
        df = bars_1m(datetime(2026, 12, 14, 9, 15), [100] * 9)  # 5 + 4 bars
        out = resample_1m_to_5m(df)
        assert len(out) == 1  # forming 09:20 bucket (4 bars) dropped

    def test_ST04_duplicates_and_unsorted_handled(self):
        df = bars_1m(datetime(2026, 12, 14, 9, 15), [100] * 5)
        df = pd.concat([df, df.iloc[[2]]]).sample(frac=1, random_state=1)
        out = resample_1m_to_5m(df)
        assert len(out) == 1

    def test_ST05_bad_timestamps_dropped(self):
        df = bars_1m(datetime(2026, 12, 14, 9, 15), [100] * 5)
        df["timestamp"] = df["timestamp"].astype(object)
        df.loc[0, "timestamp"] = "not-a-date"
        out = resample_1m_to_5m(df)
        assert out.empty  # bucket now has only 4 valid bars

    def test_ST06_gap_in_bucket_dropped(self):
        df = bars_1m(datetime(2026, 12, 14, 9, 15), [100] * 5).drop(index=2)
        assert resample_1m_to_5m(df).empty


# ----------------------------------------------------------------- Bollinger
def _bb_long_setup_closes():
    # 20 candles oscillating around 100, then a sharp dip below lower band, then a recovery
    base = [100.5 if i % 2 == 0 else 99.5 for i in range(20)]
    return base + [96.0, 98.5]


class TestBollinger:
    def test_BB01_too_few_candles_hold(self):
        eng = BollingerBandsEngine()
        df = bars_from_5m_closes([100] * 10)
        assert eng.evaluate(df, is_open=False).action == "HOLD"

    def test_BB02_flat_market_no_signal(self):
        eng = BollingerBandsEngine()
        df = bars_from_5m_closes([100.0] * 30)
        assert eng.evaluate(df, is_open=False).action == "HOLD"

    def test_BB03_long_setup_enters_with_stop_and_mid_target(self):
        eng = BollingerBandsEngine(stop_loss_pct=0.02)
        df = bars_from_5m_closes(_bb_long_setup_closes())
        d = eng.evaluate(df, is_open=False)
        assert d.action == "ENTER_LONG"
        assert d.entry_underlying == pytest.approx(98.5)
        assert d.stop_underlying == pytest.approx(98.5 * 0.98)
        assert d.stop_underlying < d.entry_underlying < d.target_underlying

    def test_BB04_short_setup_enters_short(self):
        base = [100.5 if i % 2 == 0 else 99.5 for i in range(20)]
        df = bars_from_5m_closes(base + [104.0, 101.5])
        d = BollingerBandsEngine(stop_loss_pct=0.02).evaluate(df, is_open=False)
        assert d.action == "ENTER_SHORT"
        assert d.target_underlying < d.entry_underlying < d.stop_underlying

    def test_BB05_no_reentry_on_same_bar_after_entry(self):
        eng = BollingerBandsEngine()
        df = bars_from_5m_closes(_bb_long_setup_closes())
        assert eng.evaluate(df, is_open=False).action == "ENTER_LONG"
        assert eng.evaluate(df, is_open=False).action == "HOLD"

    def test_BB06_exit_skipped_on_entry_bar(self):
        eng = BollingerBandsEngine()
        df = bars_from_5m_closes(_bb_long_setup_closes())
        d = eng.evaluate(df, is_open=False)
        # even with a stop far above price the entry bar must not exit
        out = eng.evaluate(df, is_open=True, direction="LONG", stop_underlying=1e9, target_underlying=1e9)
        assert out.action == "HOLD"
        assert d.action == "ENTER_LONG"

    def test_BB07_long_target_and_stop_exit_on_later_bar(self):
        eng = BollingerBandsEngine()
        closes = _bb_long_setup_closes()
        d = eng.evaluate(bars_from_5m_closes(closes), is_open=False)
        later = bars_from_5m_closes(closes + [d.target_underlying + 1.0])
        out = eng.evaluate(later, is_open=True, direction="LONG",
                           stop_underlying=d.stop_underlying, target_underlying=d.target_underlying)
        assert (out.action, out.exit_reason) == ("EXIT", "TARGET")

        eng2 = BollingerBandsEngine()
        eng2.evaluate(bars_from_5m_closes(closes), is_open=False)
        crash = bars_from_5m_closes(closes + [d.stop_underlying - 1.0])
        out2 = eng2.evaluate(crash, is_open=True, direction="LONG",
                             stop_underlying=d.stop_underlying, target_underlying=d.target_underlying)
        assert (out2.action, out2.exit_reason) == ("EXIT", "STOP")

    def test_BB08_stop_has_priority_over_target_same_bar(self):
        eng = BollingerBandsEngine()
        df = bars_from_5m_closes([100.0] * 25, spread=50.0)  # huge range candle
        out = eng.evaluate(df, is_open=True, direction="LONG", stop_underlying=99.0, target_underlying=101.0)
        assert out.exit_reason == "STOP"

    def test_BB09_short_exit_reasons(self):
        eng = BollingerBandsEngine()
        df = bars_from_5m_closes([100.0] * 25, spread=0.05)
        out = eng.evaluate(df, is_open=True, direction="SHORT", stop_underlying=100.02, target_underlying=90.0)
        assert out.exit_reason == "STOP"
        eng = BollingerBandsEngine()
        out = eng.evaluate(df, is_open=True, direction="SHORT", stop_underlying=200.0, target_underlying=99.97)
        assert out.exit_reason == "TARGET"

    def test_BB10_no_new_entry_on_exit_bar(self):
        eng = BollingerBandsEngine()
        df = bars_from_5m_closes([100.0] * 25)
        out = eng.evaluate(df, is_open=True, direction="LONG", stop_underlying=1e9, target_underlying=1e9)
        assert out.action == "EXIT"
        assert eng.evaluate(df, is_open=False).action == "HOLD"


# ----------------------------------------------------------------- ORB
def orb_day(extra_closes, range_close=100.0, hi=101.0, lo=99.0, n_range=30):
    day = datetime(2026, 12, 14, 9, 15)
    rows = []
    for i in range(n_range):
        rows.append({"timestamp": day + timedelta(minutes=i), "open": range_close, "high": hi, "low": lo, "close": range_close})
    for j, c in enumerate(extra_closes):
        t = day + timedelta(minutes=n_range + j)
        rows.append({"timestamp": t, "open": c, "high": c + 0.1, "low": c - 0.1, "close": c})
    return pd.DataFrame(rows)


class TestORB:
    def test_ORB01_none_or_empty_hold(self):
        eng = ORBEngine()
        assert eng.evaluate(None, is_open=False).action == "HOLD"
        assert eng.evaluate(pd.DataFrame(columns=["timestamp", "open", "high", "low", "close"]), is_open=False).action == "HOLD"

    def test_ORB02_still_inside_opening_range_hold(self):
        df = orb_day([], n_range=20)  # only 09:15-09:34
        assert ORBEngine(range_min=30).evaluate(df, is_open=False).action == "HOLD"

    def test_ORB03_too_few_range_bars_hold(self):
        df = orb_day([100.0], n_range=10)  # 10 < 30//2
        df.loc[df.index[-1], "timestamp"] = datetime(2026, 12, 14, 9, 50)
        assert ORBEngine(range_min=30).evaluate(df, is_open=False).action == "HOLD"

    def test_ORB04_breakout_long_stop_and_rr_target(self):
        df = orb_day([102.0])
        d = ORBEngine(range_min=30, rr=3.0).evaluate(df, is_open=False)
        assert d.action == "ENTER_LONG"
        assert d.stop_underlying == 99.0
        assert d.target_underlying == pytest.approx(102.0 + 3.0 * (102.0 - 99.0))

    def test_ORB05_breakdown_short(self):
        d = ORBEngine(range_min=30, rr=2.0).evaluate(orb_day([98.0]), is_open=False)
        assert d.action == "ENTER_SHORT"
        assert d.stop_underlying == 101.0
        assert d.target_underlying == pytest.approx(98.0 - 2.0 * (101.0 - 98.0))

    def test_ORB06_inside_range_after_window_hold(self):
        assert ORBEngine().evaluate(orb_day([100.5]), is_open=False).action == "HOLD"

    def test_ORB07_flat_range_hold(self):
        df = orb_day([102.0], hi=100.0, lo=100.0)
        assert ORBEngine().evaluate(df, is_open=False).action == "HOLD"

    def test_ORB08_entry_bar_not_exited_and_not_reentered(self):
        eng = ORBEngine()
        df = orb_day([102.0])
        assert eng.evaluate(df, is_open=False).action == "ENTER_LONG"
        assert eng.evaluate(df, is_open=False).action == "HOLD"
        out = eng.evaluate(df, is_open=True, direction="LONG", entry_underlying=102.0,
                           stop_underlying=1e9, target_underlying=1e9)
        assert out.action == "HOLD"

    @pytest.mark.parametrize(
        "direction,close,stop,target,reason",
        [
            ("LONG", 98.5, 99.0, 110.0, "STOP"),
            ("LONG", 111.0, 99.0, 110.0, "TARGET"),
            ("SHORT", 101.5, 101.0, 90.0, "STOP"),
            ("SHORT", 89.0, 101.0, 90.0, "TARGET"),
        ],
    )
    def test_ORB09_exit_reasons(self, direction, close, stop, target, reason):
        eng = ORBEngine()
        df = orb_day([close])
        out = eng.evaluate(df, is_open=True, direction=direction, entry_underlying=100.0,
                           stop_underlying=stop, target_underlying=target)
        assert (out.action, out.exit_reason) == ("EXIT", reason)

    def test_ORB10_open_position_between_levels_holds(self):
        out = ORBEngine().evaluate(orb_day([102.0]), is_open=True, direction="LONG",
                                   entry_underlying=102.0, stop_underlying=99.0, target_underlying=110.0)
        assert out.action == "HOLD"

    def test_ORB11_uses_latest_day_only(self):
        prev = orb_day([105.0])
        prev["timestamp"] = prev["timestamp"] - timedelta(days=1)
        today = orb_day([100.2])
        out = ORBEngine().evaluate(pd.concat([prev, today], ignore_index=True), is_open=False)
        assert out.action == "HOLD"


# ----------------------------------------------------------------- Renko core
def rs(close=100.0, green=True, ema9=95.0, ema21=90.0, prev_low=95.0, prev_high=105.0):
    return RenkoState(close=close, green=green, ema9=ema9, ema21=ema21, prev_low=prev_low, prev_high=prev_high)


class TestRenkoBuild:
    def test_RK01_insufficient_data_none(self):
        cfg = RenkoConfig(box_size=10)
        assert build_renko_bricks(np.array([100.0]), cfg) is None
        assert build_renko_bricks(np.array([]), cfg) is None

    def test_RK02_invalid_box_size_none(self):
        assert build_renko_bricks(np.arange(100.0, 200.0), RenkoConfig(box_size=0)) is None
        assert build_renko_bricks(np.arange(100.0, 200.0), RenkoConfig(box_size=-5)) is None

    def test_RK03_uptrend_green_close_above_emas(self):
        closes = np.arange(100.0, 100.0 + 10 * 40, 1.0)
        st = build_renko_bricks(closes, RenkoConfig(box_size=10, min_bricks_for_signal=21))
        assert st is not None and st.green
        assert st.close > st.ema9 > st.ema21
        assert st.prev_low < st.close

    def test_RK04_below_min_bricks_none(self):
        closes = np.arange(100.0, 100.0 + 10 * 10, 1.0)
        assert build_renko_bricks(closes, RenkoConfig(box_size=10, min_bricks_for_signal=21)) is None

    def test_RK05_brick_limit_returns_none(self):
        closes = np.array([100.0, 100.0 + 10 * 50])
        cfg = RenkoConfig(box_size=10, max_bricks_per_candle=5, min_bricks_for_signal=2)
        assert build_renko_bricks(closes, cfg) is None
        cfg2 = RenkoConfig(box_size=10, max_bricks_total=5, min_bricks_for_signal=2)
        assert build_renko_bricks(np.arange(100.0, 400.0, 1.0), cfg2) is None

    def test_RK06_reversal_needs_rev_boxes(self):
        up = list(np.arange(100.0, 100.0 + 10 * 30, 1.0))
        top = up[-1]
        # reversal_ratio=4: drop of 3 boxes must NOT print a red brick
        small = np.array(up + [top - 3 * 10 + 1])
        st_small = build_renko_bricks(small, RenkoConfig(box_size=10, reversal_ratio=4, min_bricks_for_signal=21))
        assert st_small is not None and st_small.green
        big = np.array(up + [top - 4 * 10 - 59])
        st_big = build_renko_bricks(big, RenkoConfig(box_size=10, reversal_ratio=4, min_bricks_for_signal=21))
        assert st_big is not None and not st_big.green

    def test_RK07_grid_anchor_snaps_base(self):
        closes = np.arange(103.0, 103.0 + 10 * 40, 1.0)
        a = build_renko_bricks(closes, RenkoConfig(box_size=10, anchor="first_close"))
        b = build_renko_bricks(closes, RenkoConfig(box_size=10, anchor="grid"))
        assert a is not None and b is not None
        assert a.close != b.close  # anchors differ by the 3-point snap

    def test_RK08_ema_helper(self):
        arr = np.arange(1.0, 31.0)
        out = _ema_np(arr, 9)
        assert np.isnan(out[:8]).all()
        assert out[8] == pytest.approx(arr[:9].mean())
        assert out[-1] > out[8]
        assert np.isnan(_ema_np(np.array([1.0, 2.0]), 9)).all()


class TestRenkoEntryExit:
    def test_RK10_fresh_long(self):
        sig = RenkoSignalState()
        assert evaluate_renko_entry(rs(close=100, green=True, ema9=95, ema21=90, prev_low=95), sig) == ("LONG", 95)

    def test_RK11_fresh_short(self):
        sig = RenkoSignalState()
        st = rs(close=90, green=False, ema9=95, ema21=100, prev_high=96)
        assert evaluate_renko_entry(st, sig) == ("SHORT", 96)

    def test_RK12_no_signal_when_stop_not_below_close(self):
        sig = RenkoSignalState()
        assert evaluate_renko_entry(rs(close=100, prev_low=100), sig) == (None, None)

    def test_RK13_red_brick_above_emas_no_entry(self):
        assert evaluate_renko_entry(rs(close=100, green=False), RenkoSignalState()) == (None, None)

    def test_RK14_pullback_reentry_long_after_dip(self):
        sig = RenkoSignalState()
        evaluate_renko_entry(rs(close=92, green=False, ema9=95, ema21=90), sig)  # below ema9 -> arms pullback
        assert sig.ce_pullback_ema9 is True
        d, stop = evaluate_renko_entry(rs(close=96, green=True, ema9=95, ema21=97, prev_low=94), sig)
        assert d == "LONG" and stop == 94
        assert sig.ce_pullback_ema9 is False  # reset after signal

    def test_RK15_reentry_blocked_by_opposite_previous_direction(self):
        sig = RenkoSignalState(previous_trade_direction="SHORT", ce_pullback_ema9=True)
        # green, above e9 but not above e21 -> only re-entry path; blocked
        d, _ = evaluate_renko_entry(rs(close=96, green=True, ema9=95, ema21=97), sig)
        assert d is None

    def test_RK16_fresh_entry_not_gated_by_previous_direction(self):
        sig = RenkoSignalState(previous_trade_direction="SHORT")
        d, _ = evaluate_renko_entry(rs(close=100, green=True, ema9=95, ema21=90, prev_low=95), sig)
        assert d == "LONG"

    @pytest.mark.parametrize("val,expected", [("long", "LONG"), (" SHORT ", "SHORT"), ("flat", ""), ("", "")])
    def test_RK17_previous_direction_normalised(self, val, expected):
        s = RenkoSignalState()
        s.update_previous_trade_direction(val)
        assert s.previous_trade_direction == expected

    def test_RK18_reset_helpers(self):
        s = RenkoSignalState(True, True, True, True)
        s.reset_long_pullbacks()
        assert (s.ce_pullback_ema9, s.ce_pullback_ema21, s.pe_pullback_ema9) == (False, False, True)
        s.reset_short_pullbacks()
        assert not s.pe_pullback_ema21
        s2 = RenkoSignalState(True, True, True, True)
        s2.reset_reentry_flags()
        assert not any([s2.ce_pullback_ema9, s2.ce_pullback_ema21, s2.pe_pullback_ema9, s2.pe_pullback_ema21])

    def test_RK20_long_exit_stop(self):
        assert evaluate_renko_exit(rs(close=94), "LONG", 100, 95, False)[0] == "EXIT"

    def test_RK21_long_exit_ema_breakdown(self):
        assert evaluate_renko_exit(rs(close=96, ema9=98, ema21=97), "LONG", 100, 90, False)[0] == "EXIT"

    def test_RK22_long_rr_arm_then_red_exit(self):
        st_green = rs(close=116, green=True, ema9=100, ema21=95)
        act, armed = evaluate_renko_exit(st_green, "LONG", 100, 90, False, rr_threshold=1.5)
        assert (act, armed) == ("HOLD", True)  # rr = 1.6
        st_red = rs(close=115, green=False, ema9=100, ema21=95)
        assert evaluate_renko_exit(st_red, "LONG", 100, 90, True)[0] == "EXIT"

    def test_RK23_long_hold_when_not_armed_and_red(self):
        assert evaluate_renko_exit(rs(close=105, green=False, ema9=100, ema21=95), "LONG", 100, 90, False)[0] == "HOLD"

    def test_RK24_short_exit_paths(self):
        assert evaluate_renko_exit(rs(close=106), "SHORT", 100, 105, False)[0] == "EXIT"  # stop
        assert evaluate_renko_exit(rs(close=96, ema9=94, ema21=93), "SHORT", 100, 110, False)[0] == "EXIT"  # ema
        _, armed = evaluate_renko_exit(rs(close=84, green=False, ema9=90, ema21=95), "SHORT", 100, 110, False)
        assert armed is True
        assert evaluate_renko_exit(rs(close=85, green=True, ema9=90, ema21=95), "SHORT", 100, 110, True)[0] == "EXIT"

    def test_RK25_zero_risk_never_arms(self):
        _, armed = evaluate_renko_exit(rs(close=200, ema9=100, ema21=90), "LONG", 100, 100, False)
        assert armed is False


# ----------------------------------------------------------------- Renko engine
class TestRenkoEngine:
    def _uptrend(self, n=40, step=1.0, box=12.5):
        return bars_1m(datetime(2026, 12, 14, 9, 15), list(np.arange(24000.0, 24000.0 + box * n, step)))

    def test_RK30_insufficient_bricks_hold(self):
        df = bars_1m(datetime(2026, 12, 14, 9, 15), [24000.0] * 50)
        assert RenkoEngine().evaluate(df, is_open=False).action == "HOLD"

    def test_RK31_uptrend_enters_long_with_stop_below(self):
        d = RenkoEngine().evaluate(self._uptrend(), is_open=False)
        assert d.action == "ENTER_LONG"
        assert d.stop_underlying < d.entry_underlying

    def test_RK32_open_long_exits_on_stop_with_reason(self):
        eng = RenkoEngine()
        df = self._uptrend()
        d = eng.evaluate(df, is_open=True, direction="LONG", entry_underlying=24000.0,
                         stop_underlying=1e9, rr_armed=False)
        assert (d.action, d.exit_reason) == ("EXIT", "STOP")

    def test_RK33_open_long_holds_when_trend_intact(self):
        df = self._uptrend()
        d = RenkoEngine().evaluate(df, is_open=True, direction="LONG", entry_underlying=24000.0,
                                   stop_underlying=23990.0, rr_armed=False)
        assert d.action == "HOLD"
        assert d.rr_armed is True  # large profit arms RR

    def test_RK34_open_short_stop_reason(self):
        d = RenkoEngine().evaluate(self._uptrend(), is_open=True, direction="SHORT",
                                   entry_underlying=24400.0, stop_underlying=1.0)
        assert (d.action, d.exit_reason) == ("EXIT", "STOP")

    def test_RK35_previous_direction_passthrough(self):
        eng = RenkoEngine()
        eng.update_previous_trade_direction("short")
        assert eng._signal_state.previous_trade_direction == "SHORT"

    def test_RK36_trade_decision_defaults(self):
        d = TradeDecision()
        assert d.action == "HOLD" and d.rr_armed is False and d.exit_reason == ""
