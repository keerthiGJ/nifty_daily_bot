from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, time as dt_time, timedelta
import numpy as np
import pandas as pd

from bot.renko import (
    RenkoConfig,
    RenkoSignalState,
    build_renko_bricks,
    evaluate_renko_entry,
    evaluate_renko_exit,
)


@dataclass
class TradeDecision:
    action: str = "HOLD"          # HOLD, ENTER_LONG, ENTER_SHORT, EXIT
    entry_underlying: float = 0.0
    stop_underlying: float = 0.0
    target_underlying: float = 0.0
    exit_reason: str = ""
    rr_armed: bool = False


def _ema(series: pd.Series, period: int) -> pd.Series:
    return series.ewm(span=int(period), adjust=False, min_periods=int(period)).mean()


def resample_1m_to_5m(ohlc_1m: pd.DataFrame) -> pd.DataFrame:
    """Resample 1m bars into 5m bars, keeping only complete buckets (all 5 minutes)."""
    cols = ["timestamp", "open", "high", "low", "close"]
    if ohlc_1m.empty:
        return pd.DataFrame(columns=cols)
    df = ohlc_1m.copy()
    df["timestamp"] = pd.to_datetime(df["timestamp"], errors="coerce")
    df = df.dropna(subset=["timestamp"]).sort_values("timestamp")
    df = df.drop_duplicates("timestamp").reset_index(drop=True)
    if df.empty:
        return pd.DataFrame(columns=cols)

    bucket = df["timestamp"].dt.floor("5min")
    df["_bucket"] = bucket
    grouped = df.groupby("_bucket")
    # A complete bucket has exactly 5 rows and each minute 0..4 appears once.
    sizes = grouped["timestamp"].transform("count")
    minute_ok = grouped["timestamp"].transform(
        lambda s: sorted(((t - t.floor("5min")).total_seconds() // 60) for t in s) == [0, 1, 2, 3, 4]
    )
    df = df[(sizes == 5) & minute_ok]
    if df.empty:
        return pd.DataFrame(columns=cols)

    res = (
        df.set_index("timestamp")
        .resample("5min", label="left", closed="left")
        .agg({"open": "first", "high": "max", "low": "min", "close": "last"})
        .dropna()
        .reset_index()
    )
    return res[cols]


class RenkoEngine:
    """
    Renko strategy engine using shared renko.py core.
    Maintains pullback state across evaluations for re-entry signals.
    """
    def __init__(
        self,
        box_size: float = 12.5,
        max_bricks_per_candle: int = 100,
        max_bricks_total: int = 10_000,
        min_bricks_for_signal: int = 21,
        rr_threshold: float = 1.5,
        reversal_ratio: int = 4,
        anchor: str = "first_close",
    ) -> None:
        self.config = RenkoConfig(
            box_size=box_size,
            max_bricks_per_candle=max_bricks_per_candle,
            max_bricks_total=max_bricks_total,
            min_bricks_for_signal=min_bricks_for_signal,
            reversal_ratio=reversal_ratio,
            anchor=anchor,
        )
        self.rr_threshold = rr_threshold
        self._signal_state = RenkoSignalState()

    def update_previous_trade_direction(self, direction: str) -> None:
        self._signal_state.update_previous_trade_direction(direction)

    def evaluate(
        self,
        ohlc_1m: pd.DataFrame,
        *,
        is_open: bool,
        direction: str = "",
        entry_underlying: float = 0.0,
        stop_underlying: float = 0.0,
        rr_armed: bool = False,
    ) -> TradeDecision:
        closes = ohlc_1m["close"].to_numpy(dtype=float)
        state = build_renko_bricks(closes, self.config)
        if state is None:
            return TradeDecision(action="HOLD", rr_armed=rr_armed)

        c = state.close
        ema9, ema21 = state.ema9, state.ema21

        if not is_open:
            # evaluate_renko_entry updates the pullback trackers when flat.
            sig_dir, stop = evaluate_renko_entry(state, self._signal_state)
            if sig_dir == "LONG":
                return TradeDecision(action="ENTER_LONG", entry_underlying=c, stop_underlying=stop)
            if sig_dir == "SHORT":
                return TradeDecision(action="ENTER_SHORT", entry_underlying=c, stop_underlying=stop)

            return TradeDecision(action="HOLD", rr_armed=rr_armed)

        # Position is open — evaluate exit
        action, new_armed = evaluate_renko_exit(
            state,
            direction=direction,
            entry_price=entry_underlying,
            stop_price=stop_underlying,
            rr_armed=rr_armed,
            rr_threshold=self.rr_threshold,
        )

        if action == "EXIT":
            # Determine exit reason for logging (use new_armed, as the reference engine does)
            if direction == "LONG":
                if c <= stop_underlying:
                    reason = "STOP"
                elif c < ema9 and c < ema21:
                    reason = "EMA_EXIT"
                elif new_armed and not state.green:
                    reason = "RR_RED_CANDLE"
                else:
                    reason = "SIGNAL_EXIT"
            else:
                if c >= stop_underlying:
                    reason = "STOP"
                elif c > ema9 and c > ema21:
                    reason = "EMA_EXIT"
                elif new_armed and state.green:
                    reason = "RR_GREEN_CANDLE"
                else:
                    reason = "SIGNAL_EXIT"
            return TradeDecision(action="EXIT", exit_reason=reason, rr_armed=new_armed)

        return TradeDecision(action="HOLD", rr_armed=new_armed)


class BollingerBandsEngine:
    def __init__(self, period: int = 20, std_dev: float = 2.0, stop_loss_pct: float = 0.02) -> None:
        self.period = period
        self.std_dev = std_dev
        self.stop_loss_pct = stop_loss_pct
        # Bar timestamps already acted on, to prevent same-bar exit/re-entry loops.
        self._entry_bar_ts = None
        self._exit_bar_ts = None

    def evaluate(
        self,
        ohlc_1m: pd.DataFrame,
        *,
        is_open: bool,
        direction: str = "",
        stop_underlying: float = 0.0,
        target_underlying: float = 0.0,
    ) -> TradeDecision:
        candles = resample_1m_to_5m(ohlc_1m)
        if len(candles) < self.period + 2:
            return TradeDecision(action="HOLD")

        close = candles["close"].astype(float)
        mid = close.rolling(self.period).mean()
        sd = close.rolling(self.period).std(ddof=0)
        upper = mid + self.std_dev * sd
        lower = mid - self.std_dev * sd

        cur = candles.iloc[-1]
        cur_ts = cur["timestamp"]
        c = float(cur["close"])
        h = float(cur["high"])
        l = float(cur["low"])

        if is_open:
            # Do not check exit on the entry bar itself (its high/low may predate the entry).
            if cur_ts == self._entry_bar_ts:
                return TradeDecision(action="HOLD")
            reason = ""
            if direction == "LONG":
                if l <= stop_underlying:
                    reason = "STOP"
                elif h >= target_underlying:
                    reason = "TARGET"
            elif direction == "SHORT":
                if h >= stop_underlying:
                    reason = "STOP"
                elif l <= target_underlying:
                    reason = "TARGET"
            if reason:
                self._exit_bar_ts = cur_ts
                return TradeDecision(action="EXIT", exit_reason=reason)
            return TradeDecision(action="HOLD")

        # Never open a new trade on the bar that just exited (or already entered).
        if cur_ts == self._exit_bar_ts or cur_ts == self._entry_bar_ts:
            return TradeDecision(action="HOLD")

        prev_c = float(close.iloc[-2])
        prev_low_band = float(lower.iloc[-2])
        prev_high_band = float(upper.iloc[-2])
        cur_low_band = float(lower.iloc[-1])
        cur_high_band = float(upper.iloc[-1])
        cur_mid = float(mid.iloc[-1])

        if any(np.isnan(x) for x in (prev_c, prev_low_band, prev_high_band, cur_low_band, cur_high_band, cur_mid)):
            return TradeDecision(action="HOLD")

        long_setup = prev_c <= prev_low_band and c > cur_low_band
        short_setup = prev_c >= prev_high_band and c < cur_high_band

        if long_setup and not short_setup:
            stop = c * (1.0 - self.stop_loss_pct)
            if stop < c < cur_mid:
                self._entry_bar_ts = cur_ts
                return TradeDecision(action="ENTER_LONG", entry_underlying=c, stop_underlying=stop, target_underlying=cur_mid)

        if short_setup and not long_setup:
            stop = c * (1.0 + self.stop_loss_pct)
            if cur_mid < c < stop:
                self._entry_bar_ts = cur_ts
                return TradeDecision(action="ENTER_SHORT", entry_underlying=c, stop_underlying=stop, target_underlying=cur_mid)

        return TradeDecision(action="HOLD")

class ORBEngine:
    """Opening-range breakout engine for the ORB-SCHED candidate.

    Uses a fixed opening range from 09:15 for ``range_min`` minutes. A long entry
    triggers once a closed 1m bar closes above the range high; a short entry
    triggers below the range low. Stop is the opposite range bound and the target
    is ``rr`` times the risk. Entries after the configured cutoff are skipped by
    the caller (main.py checks last_entry_time).
    """

    def __init__(
        self,
        range_min: int = 30,
        rr: float = 3.0,
        confirm_bars: int = 1,
        range_max_pct: float = 0.0,
        range_min_pct: float = 0.0,
    ) -> None:
        self.range_min = int(range_min)
        self.rr = float(rr)
        self.confirm_bars = max(1, int(confirm_bars))
        self.range_max_pct = float(range_max_pct or 0.0)
        self.range_min_pct = float(range_min_pct or 0.0)
        self._entry_bar_ts = None
        self._exit_bar_ts = None
        self._pending_side = ""
        self._pending_count = 0
        self._pending_bar_ts = None

    def evaluate(
        self,
        ohlc_1m: pd.DataFrame,
        *,
        is_open: bool,
        direction: str = "",
        entry_underlying: float = 0.0,
        stop_underlying: float = 0.0,
        target_underlying: float = 0.0,
    ) -> TradeDecision:
        if ohlc_1m is None or ohlc_1m.empty:
            return TradeDecision(action="HOLD")

        df = ohlc_1m.copy()
        df["timestamp"] = pd.to_datetime(df["timestamp"], errors="coerce")
        df = df.dropna(subset=["timestamp"]).sort_values("timestamp").reset_index(drop=True)
        if df.empty:
            return TradeDecision(action="HOLD")

        last_date = df["timestamp"].iloc[-1].date()
        today = df[df["timestamp"].dt.date == last_date].reset_index(drop=True)
        if today.empty:
            return TradeDecision(action="HOLD")

        range_start = datetime.combine(last_date, dt_time(9, 15))
        range_end = range_start + timedelta(minutes=self.range_min)
        range_bars = today[(today["timestamp"] >= pd.Timestamp(range_start)) & (today["timestamp"] < pd.Timestamp(range_end))]
        if range_bars.empty or len(range_bars) < max(1, self.range_min // 2):
            return TradeDecision(action="HOLD")

        latest = today.iloc[-1]
        latest_ts = pd.Timestamp(latest["timestamp"])
        if latest_ts < pd.Timestamp(range_end):
            return TradeDecision(action="HOLD")

        or_high = float(range_bars["high"].max())
        or_low = float(range_bars["low"].min())
        if not (or_high > or_low):
            return TradeDecision(action="HOLD")

        c = float(latest["close"])

        # Range sanity: skip overly wide (choppy) or overly tight (sweep-prone) ranges.
        if c > 0:
            range_pct = (or_high - or_low) / c
            if self.range_max_pct > 0 and range_pct > self.range_max_pct:
                return TradeDecision(action="HOLD")
            if self.range_min_pct > 0 and range_pct < self.range_min_pct:
                return TradeDecision(action="HOLD")

        if is_open:
            if latest_ts == self._entry_bar_ts:
                return TradeDecision(action="HOLD")
            reason = ""
            if direction == "LONG":
                if c <= stop_underlying:
                    reason = "STOP"
                elif c >= target_underlying:
                    reason = "TARGET"
            elif direction == "SHORT":
                if c >= stop_underlying:
                    reason = "STOP"
                elif c <= target_underlying:
                    reason = "TARGET"
            if reason:
                self._exit_bar_ts = latest_ts
                return TradeDecision(action="EXIT", exit_reason=reason)
            return TradeDecision(action="HOLD")

        if latest_ts == self._exit_bar_ts or latest_ts == self._entry_bar_ts:
            return TradeDecision(action="HOLD")

        # Count trailing consecutive breakout closes (confirmation filter).
        post = today[today["timestamp"] >= pd.Timestamp(range_end)]
        _side = ""
        _count = 0
        for _, _row in post.iterrows():
            _cc = float(_row["close"])
            if _cc > or_high:
                if _side == "LONG":
                    _count += 1
                else:
                    _side = "LONG"
                    _count = 1
            elif _cc < or_low:
                if _side == "SHORT":
                    _count += 1
                else:
                    _side = "SHORT"
                    _count = 1
            else:
                _side = ""
                _count = 0

        if c > or_high and _count >= self.confirm_bars:
            risk = c - or_low
            if risk > 0:
                target = c + self.rr * risk
                self._entry_bar_ts = latest_ts
                return TradeDecision(
                    action="ENTER_LONG",
                    entry_underlying=c,
                    stop_underlying=or_low,
                    target_underlying=target,
                )

        if c < or_low and _count >= self.confirm_bars:
            risk = or_high - c
            if risk > 0:
                target = c - self.rr * risk
                self._entry_bar_ts = latest_ts
                return TradeDecision(
                    action="ENTER_SHORT",
                    entry_underlying=c,
                    stop_underlying=or_high,
                    target_underlying=target,
                )

        return TradeDecision(action="HOLD")
