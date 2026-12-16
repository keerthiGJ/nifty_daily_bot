from __future__ import annotations

from dataclasses import dataclass
from typing import Optional

import numpy as np


@dataclass(frozen=True)
class RenkoState:
    """Current state of Renko bricks with indicators."""
    close: float
    green: bool
    ema9: float
    ema21: float
    prev_low: float   # Low of previous brick (for stop on long)
    prev_high: float  # High of previous brick (for stop on short)


@dataclass(frozen=True)
class RenkoConfig:
    """Configuration for Renko brick building."""
    box_size: float = 12.5
    max_bricks_per_candle: int = 100
    max_bricks_total: int = 10_000
    min_bricks_for_signal: int = 21
    ema_periods: tuple[int, int] = (9, 21)
    # Continuation brick = 1 box move; reversal brick = reversal_ratio boxes from last close.
    # 2 = classic Renko (1:2), 4 = Q-Renko (1:4, fewer reversal bricks).
    reversal_ratio: int = 4
    # Anchor for the first brick: "first_close" = start at the first close (default),
    # "grid" = snap the first brick base to the nearest box_size multiple.
    anchor: str = "first_close"


def _ema_np(arr: np.ndarray, period: int) -> np.ndarray:
    """Exponential Moving Average (NumPy, no pandas dependency)."""
    out = np.full(len(arr), np.nan, dtype=float)
    if len(arr) < period:
        return out
    alpha = 2.0 / (period + 1.0)
    out[period - 1] = float(np.mean(arr[:period]))
    for i in range(period, len(arr)):
        out[i] = alpha * float(arr[i]) + (1.0 - alpha) * out[i - 1]
    return out


def build_renko_bricks(
    closes: np.ndarray,
    config: RenkoConfig,
) -> Optional[RenkoState]:
    """
    Build Renko bricks from 1-minute closes and compute EMAs.

    Returns None if insufficient data or brick limits exceeded.
    """
    if len(closes) < 2 or config.box_size <= 0:
        return None

    box = float(config.box_size)
    rev = max(1, int(config.reversal_ratio))
    base0 = float(closes[0])
    if str(getattr(config, "anchor", "first_close")).lower() == "grid":
        base0 = round(base0 / box) * box
    last_open = base0
    last_close = base0
    last_green = True
    r_close: list[float] = []
    r_low: list[float] = []
    r_high: list[float] = []
    r_green: list[bool] = []

    for i in range(1, len(closes)):
        price = float(closes[i])
        bricks_this_bar = 0

        while True:
            # Continuation: 1 box in the same direction. Reversal: rev boxes against trend.
            if last_green:
                up_trigger = last_close + box
                down_trigger = last_close - rev * box
            else:
                up_trigger = last_close + rev * box
                down_trigger = last_close - box

            if price >= up_trigger:
                if (bricks_this_bar >= config.max_bricks_per_candle
                        or len(r_close) >= config.max_bricks_total):
                    return None
                if last_green:
                    b_open, b_close = last_close, last_close + box
                else:
                    b_open, b_close = last_close + (rev - 1) * box, last_close + rev * box
                r_close.append(b_close)
                r_low.append(b_open)
                r_high.append(b_close)
                r_green.append(True)
                last_open, last_close, last_green = b_open, b_close, True
                bricks_this_bar += 1

            elif price <= down_trigger:
                if (bricks_this_bar >= config.max_bricks_per_candle
                        or len(r_close) >= config.max_bricks_total):
                    return None
                if not last_green:
                    b_open, b_close = last_close, last_close - box
                else:
                    b_open, b_close = last_close - (rev - 1) * box, last_close - rev * box
                r_close.append(b_close)
                r_low.append(b_close)
                r_high.append(b_open)
                r_green.append(False)
                last_open, last_close, last_green = b_open, b_close, False
                bricks_this_bar += 1

            else:
                break

    if len(r_close) < config.min_bricks_for_signal:
        return None

    c_arr = np.asarray(r_close, dtype=float)
    p9, p21 = config.ema_periods

    ema9 = _ema_np(c_arr, p9)[-1]
    ema21 = _ema_np(c_arr, p21)[-1]

    if any(np.isnan(x) for x in (ema9, ema21)):
        return None

    return RenkoState(
        close=float(c_arr[-1]),
        green=bool(r_green[-1]),
        ema9=float(ema9),
        ema21=float(ema21),
        prev_low=float(r_low[-2]),
        prev_high=float(r_high[-2]),
    )


@dataclass
class RenkoSignalState:
    """Tracks pullback state for re-entry signals (mutable during a session)."""
    ce_pullback_ema9: bool = False
    ce_pullback_ema21: bool = False
    pe_pullback_ema9: bool = False
    pe_pullback_ema21: bool = False
    previous_trade_direction: str = ""

    def update_previous_trade_direction(self, direction: str) -> None:
        txt = str(direction).strip().upper()
        if txt in ("LONG", "SHORT"):
            self.previous_trade_direction = txt

    def reset_reentry_flags(self) -> None:
        self.ce_pullback_ema9 = False
        self.ce_pullback_ema21 = False
        self.pe_pullback_ema9 = False
        self.pe_pullback_ema21 = False

    def reset_long_pullbacks(self) -> None:
        self.ce_pullback_ema9 = False
        self.ce_pullback_ema21 = False

    def reset_short_pullbacks(self) -> None:
        self.pe_pullback_ema9 = False
        self.pe_pullback_ema21 = False


def evaluate_renko_entry(
    state: RenkoState,
    signal_state: RenkoSignalState,
) -> tuple[Optional[str], Optional[float]]:
    """
    Evaluate fresh entry signals (LONG/SHORT) from Renko state.

    Returns: (direction, stop_price) or (None, None) if no signal.
    Direction is "LONG" or "SHORT". Stop price is the previous brick's low/high.
    """
    c = state.close
    g = state.green
    e9, e21 = state.ema9, state.ema21

    # Update pullback trackers when flat
    if c < e9:
        signal_state.ce_pullback_ema9 = True
    if c < e21:
        signal_state.ce_pullback_ema21 = True
    if c > e9:
        signal_state.pe_pullback_ema9 = True
    if c > e21:
        signal_state.pe_pullback_ema21 = True

    # Fresh trend signals
    ce_fresh = g and c > e9 and c > e21
    pe_fresh = (not g) and c < e9 and c < e21

    # Pullback re-entry signals
    long_re = (signal_state.ce_pullback_ema9 and g and c > e9) or (
        signal_state.ce_pullback_ema21 and g and c > e21
    )
    short_re = (signal_state.pe_pullback_ema9 and (not g) and c < e9) or (
        signal_state.pe_pullback_ema21 and (not g) and c < e21
    )

    # Re-entry is gated by the previous closed trade direction; fresh entries are not.
    allow_long_re = long_re and signal_state.previous_trade_direction in ("", "LONG")
    allow_short_re = short_re and signal_state.previous_trade_direction in ("", "SHORT")

    if ce_fresh or allow_long_re:
        stop = state.prev_low
        if stop < c:
            signal_state.reset_long_pullbacks()
            return "LONG", stop
        return None, None

    if pe_fresh or allow_short_re:
        stop = state.prev_high
        if stop > c:
            signal_state.reset_short_pullbacks()
            return "SHORT", stop

    return None, None


def evaluate_renko_exit(
    state: RenkoState,
    direction: str,
    entry_price: float,
    stop_price: float,
    rr_armed: bool,
    rr_threshold: float = 1.5,
) -> tuple[str, bool]:
    """
    Evaluate exit conditions for an open Renko position.

    Returns: (action, new_rr_armed) where action is "HOLD" or "EXIT"
    """
    c = state.close
    g = state.green
    e9, e21 = state.ema9, state.ema21

    armed = rr_armed

    if direction == "LONG":
        risk = entry_price - stop_price
        if risk > 0:
            rr = (c - entry_price) / risk
            if rr >= rr_threshold:
                armed = True

        # Stop loss
        if c <= stop_price:
            return "EXIT", armed
        # EMA trend breakdown
        if c < e9 and c < e21:
            return "EXIT", armed
        # RR armed + red candle
        if armed and not g:
            return "EXIT", armed

    else:  # SHORT
        risk = stop_price - entry_price
        if risk > 0:
            rr = (entry_price - c) / risk
            if rr >= rr_threshold:
                armed = True

        # Stop loss
        if c >= stop_price:
            return "EXIT", armed
        # EMA trend breakdown
        if c > e9 and c > e21:
            return "EXIT", armed
        # RR armed + green candle
        if armed and g:
            return "EXIT", armed

    return "HOLD", armed