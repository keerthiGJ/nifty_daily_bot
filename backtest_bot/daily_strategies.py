from __future__ import annotations

import numpy as np
import pandas as pd

from .model import (
    Features, _shift1, _ema, _atr, _rsi, CUTOFF_MIN, START_MIN,
)
from .strategies import StrategySetup

# Daily-bar strategy family (102 named strategies)


def _broadcast(feat, day_arr):
    out = np.empty(feat.n, dtype=np.asarray(day_arr).dtype)
    for di, (s, e) in enumerate(feat.day_slices):
        out[s:e] = day_arr[di]
    return out


def _daily(feat):
    slices = feat.day_slices
    n_days = len(slices)
    do_ = np.array([feat.open[s] for s, e in slices], dtype=float)
    dh = np.array([feat.high[s:e].max() for s, e in slices], dtype=float)
    dl = np.array([feat.low[s:e].min() for s, e in slices], dtype=float)
    dc = np.array([feat.close[e - 1] for s, e in slices], dtype=float)
    wd = np.array([int(feat.weekday[s]) for s, e in slices], dtype=int)
    months = np.array([feat.dates[i].month for i in range(n_days)], dtype=int)
    dom = np.array([feat.dates[i].day for i in range(n_days)], dtype=int)
    # day index for each 1m bar
    day_of_bar = np.empty(feat.n, dtype=np.int32)
    for di, (s, e) in enumerate(slices):
        day_of_bar[s:e] = di
    # previous-day arrays (shifted)
    pc = _shift1(dc); ph = _shift1(dh); pl = _shift1(dl)
    # rolling highs/lows (shifted to avoid look-ahead)
    def _rhigh(w):
        return _shift1(pd.Series(dh).rolling(w, min_periods=w).max().to_numpy())
    def _rlow(w):
        return _shift1(pd.Series(dl).rolling(w, min_periods=w).min().to_numpy())
    def _rclose_high(w):
        return _shift1(pd.Series(dc).rolling(w, min_periods=w).max().to_numpy())
    def _rclose_low(w):
        return _shift1(pd.Series(dc).rolling(w, min_periods=w).min().to_numpy())
    # indicators on daily close
    atr14 = _atr(dh, dl, dc, 14)
    atr7 = _atr(dh, dl, dc, 7)
    ema5 = _ema(dc, 5); ema20 = _ema(dc, 20); ema50 = _ema(dc, 50)
    ema60 = _ema(dc, 60); ema100 = _ema(dc, 100); ema200 = _ema(dc, 200)
    sma10 = pd.Series(dc).rolling(10, min_periods=10).mean().to_numpy()
    sma20 = pd.Series(dc).rolling(20, min_periods=20).mean().to_numpy()
    sma50 = pd.Series(dc).rolling(50, min_periods=50).mean().to_numpy()
    sma60 = pd.Series(dc).rolling(60, min_periods=60).mean().to_numpy()
    sma100 = pd.Series(dc).rolling(100, min_periods=100).mean().to_numpy()
    rsi14 = _rsi(dc, 14); rsi9 = _rsi(dc, 9)
    macd_line = _ema(dc, 12) - _ema(dc, 26)
    macd_sig = _ema(macd_line, 9)
    # CCI 20
    tp = (dh + dl + dc) / 3.0
    _md = pd.Series(tp).rolling(20, min_periods=20).apply(
        lambda x: np.mean(np.abs(x - np.mean(x))), raw=True
    )
    cci20 = (tp - pd.Series(tp).rolling(20, min_periods=20).mean().to_numpy()) / (
        0.015 * _md.replace(0, np.nan).to_numpy()
    )
    cci20 = np.where(np.isfinite(cci20), cci20, 0.0)
    # Williams %R 14
    hh14 = pd.Series(dh).rolling(14, min_periods=14).max().to_numpy()
    ll14 = pd.Series(dl).rolling(14, min_periods=14).min().to_numpy()
    williams = -100.0 * (hh14 - dc) / np.where(hh14 - ll14 == 0, np.nan, hh14 - ll14)
    williams = np.where(np.isfinite(williams), williams, -50.0)
    # Bollinger
    bb_mid = pd.Series(dc).rolling(20, min_periods=20).mean().to_numpy()
    bb_sd = pd.Series(dc).rolling(20, min_periods=20).std(ddof=0).to_numpy()
    bb_upper = bb_mid + 2 * bb_sd; bb_lower = bb_mid - 2 * bb_sd
    # Stoch 14
    stoch_k = 100.0 * (dc - ll14) / np.where(hh14 - ll14 == 0, np.nan, hh14 - ll14)
    stoch_k = np.where(np.isfinite(stoch_k), stoch_k, 50.0)
    # Aroon 14
    def _aroon(arr_high, arr_low, period=14):
        up = np.full(n_days, 50.0); down = np.full(n_days, 50.0)
        for i in range(period, n_days):
            seg_h = dh[i - period + 1:i + 1]
            seg_l = dl[i - period + 1:i + 1]
            up[i] = 100.0 * (period - (period - 1 - int(np.argmax(seg_h)))) / period
            down[i] = 100.0 * (period - (period - 1 - int(np.argmin(seg_l)))) / period
        return up, down
    aroon_up, aroon_down = _aroon(dh, dl, 14)
    # Ultimate oscillator
    prev_cl = _shift1(dc)
    bp = dc - np.minimum(dl, np.where(np.isfinite(prev_cl), prev_cl, dl))
    tr = np.maximum(dh, np.where(np.isfinite(prev_cl), prev_cl, dh)) - np.minimum(dl, np.where(np.isfinite(prev_cl), prev_cl, dl))
    def _uo_avg(n):
        return pd.Series(bp).rolling(n, min_periods=n).sum().to_numpy() / np.where(
            pd.Series(tr).rolling(n, min_periods=n).sum().to_numpy() == 0, np.nan,
            pd.Series(tr).rolling(n, min_periods=n).sum().to_numpy())
    uo = 100.0 * (4 * _uo_avg(7) + 2 * _uo_avg(14) + _uo_avg(28)) / 7.0
    uo = np.where(np.isfinite(uo), uo, 50.0)
    # BOP
    bop = (dc - do_) / np.where(dh - dl == 0, np.nan, dh - dl)
    bop = np.where(np.isfinite(bop), bop, 0.0)
    # RVI
    num = pd.Series(dc - do_).rolling(4, min_periods=4).sum().to_numpy()
    den = pd.Series(dh - dl).rolling(4, min_periods=4).sum().to_numpy()
    rvi = num / np.where(den == 0, np.nan, den)
    rvi = pd.Series(rvi).rolling(4, min_periods=4).mean().to_numpy()
    rvi_sig = pd.Series(rvi).rolling(4, min_periods=4).mean().to_numpy()
    rvi = np.where(np.isfinite(rvi), rvi, 0.0)
    rvi_sig = np.where(np.isfinite(rvi_sig), rvi_sig, 0.0)
    # Coppock: WMA10 of (ROC14 + ROC11)
    # _shift1 only 1; implement multi-shift inline
    def _shiftk(arr, k):
        out = np.full(len(arr), np.nan)
        out[k:] = arr[:-k]
        return out
    roc14 = (dc - _shiftk(dc, 14)) / np.where(_shiftk(dc, 14) == 0, np.nan, _shiftk(dc, 14)) * 100.0
    roc11 = (dc - _shiftk(dc, 11)) / np.where(_shiftk(dc, 11) == 0, np.nan, _shiftk(dc, 11)) * 100.0
    roc_sum = roc14 + roc11
    # WMA10
    wma10 = np.full(n_days, np.nan)
    for i in range(9, n_days):
        w = np.arange(1, 11, dtype=float)
        wma10[i] = np.sum(w * roc_sum[i - 9:i + 1]) / w.sum() if np.all(np.isfinite(roc_sum[i - 9:i + 1])) else np.nan
    coppock = np.where(np.isfinite(wma10), wma10, 0.0)
    # Fisher transform on price (using min/max 10)
    mn10 = pd.Series(dc).rolling(10, min_periods=10).min().to_numpy()
    mx10 = pd.Series(dc).rolling(10, min_periods=10).max().to_numpy()
    val = 2.0 * (dc - mn10) / np.where(mx10 - mn10 == 0, np.nan, mx10 - mn10) - 1.0
    val = np.clip(val, -0.999, 0.999)
    fisher = np.full(n_days, 0.0)
    for i in range(1, n_days):
        if not np.isfinite(val[i]):
            fisher[i] = fisher[i - 1]
            continue
        f = 0.5 * np.log((1 + val[i]) / (1 - val[i]))
        fisher[i] = f + 0.5 * fisher[i - 1]
    # Connors RSI (simplified): avg of RSI3(close), RSI2(streak), percentrank(ROC100,100)
    rsi3 = _rsi(dc, 3)
    # streak
    streak = np.zeros(n_days)
    for i in range(1, n_days):
        if dc[i] > dc[i - 1]:
            streak[i] = streak[i - 1] + 1 if streak[i - 1] >= 0 else 1
        elif dc[i] < dc[i - 1]:
            streak[i] = streak[i - 1] - 1 if streak[i - 1] <= 0 else -1
        else:
            streak[i] = 0
    rsi_streak = _rsi(streak, 2)
    roc100 = (dc - _shiftk(dc, 100)) / np.where(_shiftk(dc, 100) == 0, np.nan, _shiftk(dc, 100)) * 100.0
    pct_rank = np.full(n_days, 50.0)
    for i in range(100, n_days):
        if np.isfinite(roc100[i]):
            window = roc100[i - 100:i]
            valid = window[np.isfinite(window)]
            if len(valid) > 0:
                pct_rank[i] = 100.0 * np.sum(valid < roc100[i]) / len(valid)
    crsi = (rsi3 + rsi_streak + pct_rank) / 3.0
    crsi = np.where(np.isfinite(crsi), crsi, 50.0)
    # Ichimoku
    def _ichimoku(high, low, close, tenkan_p=9, kijun_p=26, senkou_b_p=52):
        tenkan = (pd.Series(high).rolling(tenkan_p).max() + pd.Series(low).rolling(tenkan_p).min()) / 2.0
        kijun = (pd.Series(high).rolling(kijun_p).max() + pd.Series(low).rolling(kijun_p).min()) / 2.0
        senkou_a = ((tenkan + kijun) / 2.0).shift(kijun_p)
        senkou_b = ((pd.Series(high).rolling(senkou_b_p).max() + pd.Series(low).rolling(senkou_b_p).min()) / 2.0).shift(kijun_p)
        cloud_top = np.maximum(senkou_a.to_numpy(), senkou_b.to_numpy())
        cloud_bottom = np.minimum(senkou_a.to_numpy(), senkou_b.to_numpy())
        return tenkan.to_numpy(), kijun.to_numpy(), cloud_top, cloud_bottom
    ich_tenkan, ich_kijun, ich_cloud_top, ich_cloud_bottom = _ichimoku(dh, dl, dc)
    ich_tenkan = np.where(np.isfinite(ich_tenkan), ich_tenkan, dc)
    ich_kijun = np.where(np.isfinite(ich_kijun), ich_kijun, dc)
    ich_cloud_top = np.where(np.isfinite(ich_cloud_top), ich_cloud_top, dc)
    ich_cloud_bottom = np.where(np.isfinite(ich_cloud_bottom), ich_cloud_bottom, dc)
    # Heikin-Ashi
    ha_close = (do_ + dh + dl + dc) / 4.0
    ha_open = np.full(n_days, np.nan)
    ha_open[0] = (do_[0] + dc[0]) / 2.0
    for i in range(1, n_days):
        ha_open[i] = (ha_open[i - 1] + ha_close[i - 1]) / 2.0
    ha_high = np.maximum.reduce([dh, ha_open, ha_close])
    ha_low = np.minimum.reduce([dl, ha_open, ha_close])
    ha_green = ha_close > ha_open
    ha_red = ha_close < ha_open
    # Demark TD9 counts
    td_buy_count = np.zeros(n_days, dtype=int)
    td_sell_count = np.zeros(n_days, dtype=int)
    for i in range(4, n_days):
        if dc[i] < dc[i - 4]:
            td_buy_count[i] = td_buy_count[i - 1] + 1 if i > 0 else 1
        else:
            td_buy_count[i] = 0
        if dc[i] > dc[i - 4]:
            td_sell_count[i] = td_sell_count[i - 1] + 1 if i > 0 else 1
        else:
            td_sell_count[i] = 0
    # candlestick helpers
    body = np.abs(dc - do_)
    rng = dh - dl
    upper_shadow = dh - np.maximum(do_, dc)
    lower_shadow = np.minimum(do_, dc) - dl
    bullish_candle = dc > do_
    bearish_candle = dc < do_
    doji = body <= 0.1 * np.where(rng == 0, 1, rng)
    hammer = (body <= 0.3 * np.where(rng == 0, 1, rng)) & (lower_shadow >= 2 * np.where(body == 0, 1, body)) & (upper_shadow <= 0.1 * np.where(rng == 0, 1, rng))
    shooting_star = (body <= 0.3 * np.where(rng == 0, 1, rng)) & (upper_shadow >= 2 * np.where(body == 0, 1, body)) & (lower_shadow <= 0.1 * np.where(rng == 0, 1, rng))
    marubozu_bull = (np.abs(do_ - dl) <= 0.05 * np.where(rng == 0, 1, rng)) & (np.abs(dh - dc) <= 0.05 * np.where(rng == 0, 1, rng)) & (body >= 0.9 * np.where(rng == 0, 1, rng))
    marubozu_bear = (np.abs(dh - do_) <= 0.05 * np.where(rng == 0, 1, rng)) & (np.abs(dc - dl) <= 0.05 * np.where(rng == 0, 1, rng)) & (body >= 0.9 * np.where(rng == 0, 1, rng))
    spinning_top = (body <= 0.3 * np.where(rng == 0, 1, rng)) & (upper_shadow >= body) & (lower_shadow >= body)
    # engulfing
    prev_body_bull = _shift1(bullish_candle.astype(float)) > 0.5
    prev_body_bear = _shift1(bearish_candle.astype(float)) > 0.5
    bullish_engulf = bearish_candle.shift(1).fillna(False).to_numpy() if False else None
    # compute engulfing manually
    bull_engulf = np.zeros(n_days, dtype=bool)
    bear_engulf = np.zeros(n_days, dtype=bool)
    for i in range(1, n_days):
        if bearish_candle[i - 1] and bullish_candle[i] and do_[i] < dc[i - 1] and dc[i] > do_[i - 1]:
            bull_engulf[i] = True
        if bullish_candle[i - 1] and bearish_candle[i] and do_[i] > dc[i - 1] and dc[i] < do_[i - 1]:
            bear_engulf[i] = True
    # harami
    bull_harami = np.zeros(n_days, dtype=bool)
    bear_harami = np.zeros(n_days, dtype=bool)
    for i in range(1, n_days):
        if bearish_candle[i - 1] and bullish_candle[i] and do_[i] > dc[i - 1] and dc[i] < do_[i - 1] and body[i] < body[i - 1]:
            bull_harami[i] = True
        if bullish_candle[i - 1] and bearish_candle[i] and do_[i] < dc[i - 1] and dc[i] > do_[i - 1] and body[i] < body[i - 1]:
            bear_harami[i] = True
    # piercing / dark cloud
    piercing = np.zeros(n_days, dtype=bool)
    darkcloud = np.zeros(n_days, dtype=bool)
    for i in range(1, n_days):
        if bearish_candle[i - 1] and bullish_candle[i]:
            mid_prev = (do_[i - 1] + dc[i - 1]) / 2.0
            if do_[i] < dc[i - 1] and dc[i] > mid_prev:
                piercing[i] = True
        if bullish_candle[i - 1] and bearish_candle[i]:
            mid_prev = (do_[i - 1] + dc[i - 1]) / 2.0
            if do_[i] > dc[i - 1] and dc[i] < mid_prev:
                darkcloud[i] = True
    # morning star (3-day)
    morning_star = np.zeros(n_days, dtype=bool)
    evening_star = np.zeros(n_days, dtype=bool)
    for i in range(2, n_days):
        if bearish_candle[i - 2] and body[i - 1] <= 0.3 * rng[i - 1] and bullish_candle[i] and dc[i] > (do_[i - 2] + dc[i - 2]) / 2.0:
            morning_star[i] = True
        if bullish_candle[i - 2] and body[i - 1] <= 0.3 * rng[i - 1] and bearish_candle[i] and dc[i] < (do_[i - 2] + dc[i - 2]) / 2.0:
            evening_star[i] = True
    # three soldiers
    three_soldiers = np.zeros(n_days, dtype=bool)
    three_crows = np.zeros(n_days, dtype=bool)
    for i in range(2, n_days):
        if bullish_candle[i - 2] and bullish_candle[i - 1] and bullish_candle[i] and dc[i] > dc[i - 1] > dc[i - 2]:
            three_soldiers[i] = True
        if bearish_candle[i - 2] and bearish_candle[i - 1] and bearish_candle[i] and dc[i] < dc[i - 1] < dc[i - 2]:
            three_crows[i] = True
    # outside day
    outside_day = np.zeros(n_days, dtype=bool)
    for i in range(1, n_days):
        if dh[i] > dh[i - 1] and dl[i] < dl[i - 1]:
            outside_day[i] = True
    # NR4 / NR7
    rng4min = np.zeros(n_days, dtype=bool)
    rng7min = np.zeros(n_days, dtype=bool)
    for i in range(3, n_days):
        if rng[i] == np.min(rng[max(0, i - 3):i + 1]):
            rng4min[i] = True
    for i in range(6, n_days):
        if rng[i] == np.min(rng[max(0, i - 6):i + 1]):
            rng7min[i] = True
    # compression 3d
    comp3 = np.zeros(n_days, dtype=bool)
    for i in range(3, n_days):
        seg_rng = rng[i - 2:i + 1]
        seg_close = dc[i - 2:i + 1]
        if np.all(seg_rng / seg_close < 0.01):
            comp3[i] = True
    # key reversal
    key_rev_bull = np.zeros(n_days, dtype=bool)
    key_rev_bear = np.zeros(n_days, dtype=bool)
    for i in range(1, n_days):
        if bearish_candle[i - 1] and dl[i] < dl[i - 1] and dc[i] > dh[i - 1]:
            key_rev_bull[i] = True
        if bullish_candle[i - 1] and dh[i] > dh[i - 1] and dc[i] < dl[i - 1]:
            key_rev_bear[i] = True
    # TD9 trigger (after 9 count, reversal)
    td_buy_sig = np.zeros(n_days, dtype=bool)
    td_sell_sig = np.zeros(n_days, dtype=bool)
    for i in range(1, n_days):
        if td_buy_count[i - 1] >= 9 and dc[i] > dc[i - 1]:
            td_buy_sig[i] = True
        if td_sell_count[i - 1] >= 9 and dc[i] < dc[i - 1]:
            td_sell_sig[i] = True
    # Heikin-Ashi flip
    ha_flip_bull = np.zeros(n_days, dtype=bool)
    ha_flip_bear = np.zeros(n_days, dtype=bool)
    for i in range(1, n_days):
        if ha_red[i - 1] and ha_green[i]:
            ha_flip_bull[i] = True
        if ha_green[i - 1] and ha_red[i]:
            ha_flip_bear[i] = True
    # month/quarter start
    month_start = np.zeros(n_days, dtype=bool)
    quarter_start = np.zeros(n_days, dtype=bool)
    for i in range(n_days):
        if dom[i] <= 5:
            month_start[i] = True
        if dom[i] <= 7 and months[i] in (1, 4, 7, 10):
            quarter_start[i] = True
    # weekly aggregation
    daily_df = pd.DataFrame({"date": pd.to_datetime(feat.dates), "open": do_, "high": dh, "low": dl, "close": dc})
    daily_df = daily_df.set_index("date")
    weekly = daily_df.resample("W-FRI").agg({"open": "first", "high": "max", "low": "min", "close": "last"})
    # weekly indicators
    w_close = weekly["close"].to_numpy(dtype=float)
    w_high = weekly["high"].to_numpy(dtype=float)
    w_low = weekly["low"].to_numpy(dtype=float)
    w_open = weekly["open"].to_numpy(dtype=float)
    w_ema5 = _ema(w_close, 5); w_ema20 = _ema(w_close, 20)
    # weekly CCI
    w_tp = (w_high + w_low + w_close) / 3.0
    w_cci = (w_tp - pd.Series(w_tp).rolling(20, min_periods=5).mean().to_numpy())
    w_cci = np.where(np.isfinite(w_cci), w_cci, 0.0)
    # map week period to each daily date
    week_period = daily_df.index.to_period("W-FRI")
    weekly_periods = weekly.index.to_period("W-FRI")
    # shifted weekly signals computed per week index
    def _week_signal_arr(sig_week_bool):
        # sig_week_bool: array length n_weeks for week i using data up to week i-1
        out = np.zeros(n_days, dtype=bool)
        # map each day to its week index
        for i, p in enumerate(week_period):
            if p in weekly_periods:
                wi = weekly_periods.get_loc(p)
                if wi - 1 >= 0 and sig_week_bool[wi - 1]:
                    out[i] = True
        return out
    # weekly ema cross signal
    w_cross_up = np.zeros(len(w_close), dtype=bool)
    w_cross_down = np.zeros(len(w_close), dtype=bool)
    for i in range(1, len(w_close)):
        if np.isfinite(w_ema5[i]) and np.isfinite(w_ema20[i]) and np.isfinite(w_ema5[i - 1]) and np.isfinite(w_ema20[i - 1]):
            if w_ema5[i] > w_ema20[i] and w_ema5[i - 1] <= w_ema20[i - 1]:
                w_cross_up[i] = True
            if w_ema5[i] < w_ema20[i] and w_ema5[i - 1] >= w_ema20[i - 1]:
                w_cross_down[i] = True
    weekly_ema_cross_up_day = _week_signal_arr(w_cross_up)
    weekly_ema_cross_down_day = _week_signal_arr(w_cross_down)
    # weekly cci cross
    w_cci_cross_up = np.zeros(len(w_close), dtype=bool)
    w_cci_cross_down = np.zeros(len(w_close), dtype=bool)
    for i in range(1, len(w_close)):
        if w_cci[i] > 0 and w_cci[i - 1] <= 0:
            w_cci_cross_up[i] = True
        if w_cci[i] < 0 and w_cci[i - 1] >= 0:
            w_cci_cross_down[i] = True
    weekly_cci_cross_up_day = _week_signal_arr(w_cci_cross_up)
    weekly_cci_cross_down_day = _week_signal_arr(w_cci_cross_down)
    # weekly 4w high
    w_4w_high = _shift1(pd.Series(w_high).rolling(4, min_periods=4).max().to_numpy())
    w_4w_low = _shift1(pd.Series(w_low).rolling(4, min_periods=4).min().to_numpy())
    weekly_4w_breakout_up = np.zeros(len(w_close), dtype=bool)
    weekly_4w_breakout_down = np.zeros(len(w_close), dtype=bool)
    for i in range(1, len(w_close)):
        if np.isfinite(w_4w_high[i]) and w_close[i] > w_4w_high[i]:
            weekly_4w_breakout_up[i] = True
        if np.isfinite(w_4w_low[i]) and w_close[i] < w_4w_low[i]:
            weekly_4w_breakout_down[i] = True
    weekly_4w_up_day = _week_signal_arr(weekly_4w_breakout_up)
    weekly_4w_down_day = _week_signal_arr(weekly_4w_breakout_down)
    # weekly piercing/darkcloud
    w_piercing = np.zeros(len(w_close), dtype=bool)
    w_darkcloud = np.zeros(len(w_close), dtype=bool)
    for i in range(1, len(w_close)):
        if w_close[i - 1] < w_open[i - 1] and w_close[i] > w_open[i]:  # prev bearish, curr bullish
            mid_prev = (w_open[i - 1] + w_close[i - 1]) / 2.0
            if w_open[i] < w_close[i - 1] and w_close[i] > mid_prev:
                w_piercing[i] = True
        if w_close[i - 1] > w_open[i - 1] and w_close[i] < w_open[i]:
            mid_prev = (w_open[i - 1] + w_close[i - 1]) / 2.0
            if w_open[i] > w_close[i - 1] and w_close[i] < mid_prev:
                w_darkcloud[i] = True
    weekly_piercing_day = _week_signal_arr(w_piercing)
    weekly_darkcloud_day = _week_signal_arr(w_darkcloud)
    # weekly pivot
    w_prev_high = _shift1(w_high); w_prev_low = _shift1(w_low); w_prev_close = _shift1(w_close)
    w_pivot = (w_prev_high + w_prev_low + w_prev_close) / 3.0
    w_r1 = 2 * w_pivot - w_prev_low
    w_s1 = 2 * w_pivot - w_prev_high
    weekly_pivot_cross_up = np.zeros(len(w_close), dtype=bool)
    weekly_pivot_cross_down = np.zeros(len(w_close), dtype=bool)
    for i in range(1, len(w_close)):
        if np.isfinite(w_pivot[i]) and w_close[i] > w_pivot[i] and w_close[i - 1] <= w_pivot[i]:
            weekly_pivot_cross_up[i] = True
        if np.isfinite(w_pivot[i]) and w_close[i] < w_pivot[i] and w_close[i - 1] >= w_pivot[i]:
            weekly_pivot_cross_down[i] = True
    weekly_pivot_up_day = _week_signal_arr(weekly_pivot_cross_up)
    weekly_pivot_down_day = _week_signal_arr(weekly_pivot_cross_down)
    # Monday high/low for the week
    monday_high = np.full(n_days, np.nan)
    monday_low = np.full(n_days, np.nan)
    for i in range(n_days):
        if wd[i] == 0:  # Monday
            monday_high[i] = dh[i]; monday_low[i] = dl[i]
    # forward fill within week
    for i in range(1, n_days):
        if not np.isfinite(monday_high[i]):
            monday_high[i] = monday_high[i - 1]
        if not np.isfinite(monday_low[i]):
            monday_low[i] = monday_low[i - 1]
    # monthly 3m return
    ret60 = (dc - _shiftk(dc, 60)) / np.where(_shiftk(dc, 60) == 0, np.nan, _shiftk(dc, 60)) * 100.0
    # 5-day return
    ret5 = (dc - _shiftk(dc, 5)) / np.where(_shiftk(dc, 5) == 0, np.nan, _shiftk(dc, 5)) * 100.0
    # 20-day return
    ret20 = (dc - _shiftk(dc, 20)) / np.where(_shiftk(dc, 20) == 0, np.nan, _shiftk(dc, 20)) * 100.0
    # decile of 5-day return over last 100 days
    ret5_decile_high = np.zeros(n_days, dtype=bool)
    ret5_decile_low = np.zeros(n_days, dtype=bool)
    for i in range(100, n_days):
        if np.isfinite(ret5[i]):
            window = ret5[i - 100:i]
            valid = window[np.isfinite(window)]
            if len(valid) > 0:
                thr_high = np.percentile(valid, 90)
                thr_low = np.percentile(valid, 10)
                if ret5[i] >= thr_high:
                    ret5_decile_high[i] = True
                if ret5[i] <= thr_low:
                    ret5_decile_low[i] = True
    # 52-week high/low
    high52 = _shift1(pd.Series(dh).rolling(252, min_periods=60).max().to_numpy())
    low52 = _shift1(pd.Series(dl).rolling(252, min_periods=60).min().to_numpy())
    # prev day range pct
    prev_range_pct_d = (ph - pl) / np.where(pc == 0, np.nan, pc) * 100.0
    prev_range_pct_d = np.where(np.isfinite(prev_range_pct_d), prev_range_pct_d, 1.0)
    # Camarilla
    cam_r1 = dc  # placeholder, computed per day using prev high/low/close
    cam_r1 = (ph - pl) * 1.1 / 12.0 + dc  # not exact but proxy; adjust below
    # We'll compute camarilla properly in strategy loop if needed; use prev day's HLC
    cam_r1 = pc + (ph - pl) * 1.1 / 12.0
    cam_s1 = pc - (ph - pl) * 1.1 / 12.0
    # CPR
    cpr_pivot = (ph + pl + pc) / 3.0
    cpr_bc = (ph + pl) / 2.0
    cpr_tc = 2 * cpr_pivot - cpr_bc
    cpr_top = np.maximum(cpr_bc, cpr_tc)
    cpr_bottom = np.minimum(cpr_bc, cpr_tc)
    # pivot points R1/S1
    piv = (ph + pl + pc) / 3.0
    r1 = 2 * piv - pl
    s1 = 2 * piv - ph
    # fib 61.8 of last 20-day swing
    high20 = _shift1(pd.Series(dh).rolling(20, min_periods=5).max().to_numpy())
    low20 = _shift1(pd.Series(dl).rolling(20, min_periods=5).min().to_numpy())
    fib618_level = high20 - 0.618 * (high20 - low20)
    # volume profile lvn proxy: 20-day low
    # 30-day high/low
    high30 = _shift1(pd.Series(dh).rolling(30, min_periods=10).max().to_numpy())
    low30 = _shift1(pd.Series(dl).rolling(30, min_periods=10).min().to_numpy())
    high50 = _shift1(pd.Series(dh).rolling(50, min_periods=20).max().to_numpy())
    low50 = _shift1(pd.Series(dl).rolling(50, min_periods=20).min().to_numpy())
    high10 = _shift1(pd.Series(dh).rolling(10, min_periods=5).max().to_numpy())
    low10 = _shift1(pd.Series(dl).rolling(10, min_periods=5).min().to_numpy())
    high12 = _shift1(pd.Series(dh).rolling(12, min_periods=5).max().to_numpy())
    low12 = _shift1(pd.Series(dl).rolling(12, min_periods=5).min().to_numpy())
    low5 = _shift1(pd.Series(dl).rolling(5, min_periods=3).min().to_numpy())
    high20_prev = high20
    low20_prev = low20

    D = {
        "n_days": n_days, "do": do_, "do_": do_, "dh": dh, "dl": dl, "dc": dc, "wd": wd,
        "months": months, "dom": dom, "day_of_bar": day_of_bar,
        "pc": pc, "ph": ph, "pl": pl, "atr14": atr14, "atr7": atr7,
        "ema5": ema5, "ema20": ema20, "ema50": ema50, "ema60": ema60,
        "ema100": ema100, "ema200": ema200, "sma10": sma10, "sma20": sma20,
        "sma50": sma50, "sma60": sma60, "sma100": sma100, "rsi14": rsi14,
        "rsi9": rsi9, "macd_line": macd_line, "macd_sig": macd_sig,
        "cci20": cci20, "williams": williams, "bb_mid": bb_mid,
        "bb_upper": bb_upper, "bb_lower": bb_lower, "stoch_k": stoch_k,
        "aroon_up": aroon_up, "aroon_down": aroon_down, "uo": uo, "bop": bop,
        "rvi": rvi, "rvi_sig": rvi_sig, "coppock": coppock, "fisher": fisher,
        "crsi": crsi, "ich_tenkan": ich_tenkan, "ich_kijun": ich_kijun,
        "ich_cloud_top": ich_cloud_top, "ich_cloud_bottom": ich_cloud_bottom,
        "ha_green": ha_green, "ha_red": ha_red, "ha_flip_bull": ha_flip_bull,
        "ha_flip_bear": ha_flip_bear, "td_buy_count": td_buy_count,
        "td_sell_count": td_sell_count, "td_buy_sig": td_buy_sig,
        "td_sell_sig": td_sell_sig, "hammer": hammer, "shooting_star": shooting_star,
        "marubozu_bull": marubozu_bull, "marubozu_bear": marubozu_bear,
        "spinning_top": spinning_top, "bull_engulf": bull_engulf,
        "bear_engulf": bear_engulf, "bull_harami": bull_harami,
        "bear_harami": bear_harami, "piercing": piercing, "darkcloud": darkcloud,
        "morning_star": morning_star, "evening_star": evening_star,
        "three_soldiers": three_soldiers, "three_crows": three_crows,
        "outside_day": outside_day, "rng4min": rng4min, "rng7min": rng7min,
        "comp3": comp3, "key_rev_bull": key_rev_bull, "key_rev_bear": key_rev_bear,
        "month_start": month_start, "quarter_start": quarter_start,
        "ret5": ret5, "ret20": ret20, "ret60": ret60, "ret5_decile_high": ret5_decile_high,
        "ret5_decile_low": ret5_decile_low, "high52": high52, "low52": low52,
        "prev_range_pct_d": prev_range_pct_d, "cam_r1": cam_r1, "cam_s1": cam_s1,
        "cpr_top": cpr_top, "cpr_bottom": cpr_bottom, "r1": r1, "s1": s1,
        "fib618_level": fib618_level, "high20": high20, "low20": low20,
        "high30": high30, "low30": low30, "high50": high50, "low50": low50,
        "high10": high10, "low10": low10, "high12": high12, "low12": low12,
        "low5": low5, "high20_prev": high20_prev, "monday_high": monday_high,
        "monday_low": monday_low, "weekly_ema_cross_up_day": weekly_ema_cross_up_day,
        "weekly_ema_cross_down_day": weekly_ema_cross_down_day,
        "weekly_cci_cross_up_day": weekly_cci_cross_up_day,
        "weekly_cci_cross_down_day": weekly_cci_cross_down_day,
        "weekly_4w_up_day": weekly_4w_up_day, "weekly_4w_down_day": weekly_4w_down_day,
        "weekly_piercing_day": weekly_piercing_day, "weekly_darkcloud_day": weekly_darkcloud_day,
        "weekly_pivot_up_day": weekly_pivot_up_day, "weekly_pivot_down_day": weekly_pivot_down_day,
        "doji": doji, "bullish_candle": bullish_candle, "bearish_candle": bearish_candle,
        "rng": rng, "body": body,
    }
    return D, n_days, day_of_bar


def _add(entries, name, long_day, short_day, sl, ss, rr=2.0, cutoff=CUTOFF_MIN, start_min=START_MIN, params=None):
    n = len(long_day)
    long_day = np.asarray(long_day, dtype=bool).reshape(n)
    short_day = np.asarray(short_day, dtype=bool).reshape(n)
    sl = np.asarray(sl, dtype=float).reshape(n)
    ss = np.asarray(ss, dtype=float).reshape(n)
    entries.append({
        "name": name, "long_day": long_day, "short_day": short_day,
        "stop_long_day": sl, "stop_short_day": ss, "rr": rr,
        "cutoff": cutoff, "start_min": start_min, "params": params or {},
    })


def build_daily_suite(feat: Features):
    D, n_days, day_of_bar = _daily(feat)
    dc = D["dc"]; do_ = D["do"]; dh = D["dh"]; dl = D["dl"]
    pc = D["pc"]; ph = D["ph"]; pl = D["pl"]
    atr14 = D["atr14"]
    entries = []
    # 1 trail30: 30-day trailing breakout
    _add(entries, "trail30", D["dc"] > D["high30"], D["dc"] < D["low30"], D["low30"], D["high30"], rr=2.0, params={"lookback": 30})
    # 2 strike125: 125-point momentum threshold
    _add(entries, "strike125", D["dc"] - D["pc"] > 125, D["pc"] - D["dc"] > 125, D["pc"], D["pc"], rr=2.0, params={"points": 125})
    # 3 macd_rsi
    macd_cross_up = (D["macd_line"] > D["macd_sig"]) & (_shift1(D["macd_line"]) <= _shift1(D["macd_sig"]))
    macd_cross_dn = (D["macd_line"] < D["macd_sig"]) & (_shift1(D["macd_line"]) >= _shift1(D["macd_sig"]))
    _add(entries, "macd_rsi", macd_cross_up & (D["rsi14"] > 50), macd_cross_dn & (D["rsi14"] < 50), D["dc"] - 1.5*D["atr14"], D["dc"] + 1.5*D["atr14"], rr=2.0)
    # 4 trend_rider
    trend_up = (D["dc"] > D["ema50"]) & (D["ema20"] > D["ema50"])
    trend_dn = (D["dc"] < D["ema50"]) & (D["ema20"] < D["ema50"])
    _add(entries, "trend_rider", trend_up & (D["dc"] > D["ema20"]) & (_shift1(D["dc"]) <= _shift1(D["ema20"])), trend_dn & (D["dc"] < D["ema20"]) & (_shift1(D["dc"]) >= _shift1(D["ema20"])), D["ema50"], D["ema50"], rr=3.0)
    # 5 supertrend (daily approx using ema trend)
    st_up = (D["dc"] > D["ema20"]) & (D["ema20"] > D["ema50"])
    st_dn = (D["dc"] < D["ema20"]) & (D["ema20"] < D["ema50"])
    _add(entries, "supertrend", st_up & ~_shift1(st_up.astype(float)).astype(bool), st_dn & ~_shift1(st_dn.astype(float)).astype(bool), D["dc"] - 1.5*D["atr14"], D["dc"] + 1.5*D["atr14"], rr=2.0)
    # 6 cpr_camarilla
    _add(entries, "cpr_camarilla", D["dc"] > np.maximum(D["cpr_top"], D["cam_r1"]), D["dc"] < np.minimum(D["cpr_bottom"], D["cam_s1"]), D["cpr_bottom"], D["cpr_top"], rr=2.0)
    # 7 cpr_wide
    cpr_wide_cond = (D["cpr_top"] - D["cpr_bottom"]) / np.where(D["dc"]==0,1,D["dc"]) > 0.005
    _add(entries, "cpr_wide", cpr_wide_cond & (D["dc"] > D["cpr_top"]), cpr_wide_cond & (D["dc"] < D["cpr_bottom"]), D["cpr_bottom"], D["cpr_top"], rr=2.0)
    # 8 outside_bar
    _add(entries, "outside_bar", D["outside_day"] & D["bullish_candle"], D["outside_day"] & D["bearish_candle"], D["dl"], D["dh"], rr=2.0)
    # 9 opening_body (intraday first 15 min) -> daily approx: bullish first day? use gap
    gap_bull = D["dc"] > D["do_"]  # placeholder daily; intraday handled separately not here
    # We'll instead implement as daily: long if close>open and range small
    _add(entries, "opening_body", (D["dc"] > D["do_"]) & (D["prev_range_pct_d"] < 1.0), (D["dc"] < D["do_"]) & (D["prev_range_pct_d"] < 1.0), D["dl"], D["dh"], rr=2.0)
    # 10 monday_range: breakout of Monday range later in week
    mon_break_up = (D["wd"] >= 1) & (D["dc"] > D["monday_high"]) & np.isfinite(D["monday_high"])
    mon_break_dn = (D["wd"] >= 1) & (D["dc"] < D["monday_low"]) & np.isfinite(D["monday_low"])
    _add(entries, "monday_range", mon_break_up, mon_break_dn, D["monday_low"], D["monday_high"], rr=2.0)
    # 11 nr4_inside
    nr4_break_up = D["rng4min"].copy(); # signal next day
    # shift nr4 flag to next day
    nr4_flag_prev = np.zeros(n_days, dtype=bool); nr4_flag_prev[1:] = D["rng4min"][:-1]
    nr7_flag_prev = np.zeros(n_days, dtype=bool); nr7_flag_prev[1:] = D["rng7min"][:-1]
    _add(entries, "nr4_inside", nr4_flag_prev & (D["dc"] > D["ph"]), nr4_flag_prev & (D["dc"] < D["pl"]), D["pl"], D["ph"], rr=2.0)
    # 12 donchian_daily
    _add(entries, "donchian_daily", D["dc"] > D["high20"], D["dc"] < D["low20"], D["low20"], D["high20"], rr=2.0)
    # 13 regime
    regime_bull = (D["dc"] > D["ema200"]) & (D["ema50"] > D["ema200"])
    regime_bear = (D["dc"] < D["ema200"]) & (D["ema50"] < D["ema200"])
    _add(entries, "regime", regime_bull & (D["dc"] > D["high20"]), regime_bear & (D["dc"] < D["low20"]), D["low20"], D["high20"], rr=2.0)
    # 14 month_start
    _add(entries, "month_start", D["month_start"] & (D["dc"] > D["ema200"]), D["month_start"] & (D["dc"] < D["ema200"]), D["pl"], D["ph"], rr=2.0)
    # 15 expiry_momentum (Thursday)
    thu = D["wd"] == 3
    _add(entries, "expiry_momentum", thu & (D["dc"] > D["do_"]) & ((D["dc"]-D["do_"])/D["do_"]*100 > 0.3), thu & (D["dc"] < D["do_"]) & ((D["do_"]-D["dc"])/D["do_"]*100 > 0.3), D["dl"], D["dh"], rr=2.0)
    # 16 high52_proximity
    near_high52 = (D["high52"] > 0) & (D["dc"] >= 0.98 * D["high52"])
    near_low52 = (D["low52"] > 0) & (D["dc"] <= 1.02 * D["low52"])
    _add(entries, "high52_proximity", near_high52 & (D["dc"] > D["high10"]), near_low52 & (D["dc"] < D["low10"]), D["low10"], D["high10"], rr=2.0)
    # 17 fib618_bounce
    fib_bull = (D["dl"] <= D["fib618_level"]) & (D["dc"] > D["fib618_level"]) & (D["dc"] > _shift1(D["dc"]))
    fib_bear = (D["dh"] >= D["fib618_level"]) & (D["dc"] < D["fib618_level"]) & (D["dc"] < _shift1(D["dc"]))
    _add(entries, "fib618_bounce", fib_bull, fib_bear, D["fib618_level"] - D["atr14"], D["fib618_level"] + D["atr14"], rr=2.0)
    # 18 sma200_bounce
    sma200_bull = (D["dl"] <= D["ema200"]) & (D["dc"] > D["ema200"]) & (D["dc"] > _shift1(D["dc"]))
    sma200_bear = (D["dh"] >= D["ema200"]) & (D["dc"] < D["ema200"]) & (D["dc"] < _shift1(D["dc"]))
    _add(entries, "sma200_bounce", sma200_bull, sma200_bear, D["ema200"] - D["atr14"], D["ema200"] + D["atr14"], rr=2.0)
    # 19 doji_breakout
    doji_prev = np.zeros(n_days, dtype=bool); doji_prev[1:] = D["doji"][:-1]
    _add(entries, "doji_breakout", doji_prev & (D["dc"] > D["ph"]), doji_prev & (D["dc"] < D["pl"]), D["pl"], D["ph"], rr=2.0)
    # 20 marubozu_continuation
    maru_prev_bull = np.zeros(n_days, dtype=bool); maru_prev_bull[1:] = D["marubozu_bull"][:-1]
    maru_prev_bear = np.zeros(n_days, dtype=bool); maru_prev_bear[1:] = D["marubozu_bear"][:-1]
    _add(entries, "marubozu_continuation", maru_prev_bull & (D["dc"] > _shift1(D["dc"])), maru_prev_bear & (D["dc"] < _shift1(D["dc"])), D["pl"], D["ph"], rr=2.0)
    # 21 piercing_darkcloud
    _add(entries, "piercing_darkcloud", D["piercing"], D["darkcloud"], D["dl"], D["dh"], rr=2.0)
    # 22 spinning_top_pdh_pdl
    st_at_pdl = D["spinning_top"] & (D["dl"] <= D["pl"])
    st_at_pdh = D["spinning_top"] & (D["dh"] >= D["ph"])
    st_prev_pdl = np.zeros(n_days, dtype=bool); st_prev_pdl[1:] = st_at_pdl[:-1]
    st_prev_pdh = np.zeros(n_days, dtype=bool); st_prev_pdh[1:] = st_at_pdh[:-1]
    _add(entries, "spinning_top_pdh_pdl", st_prev_pdl & (D["dc"] > D["ph"]), st_prev_pdh & (D["dc"] < D["pl"]), D["pl"], D["ph"], rr=2.0)
    # 23 low_range_breakout
    low_range = D["prev_range_pct_d"] < 0.5
    _add(entries, "low_range_breakout", low_range & (D["dc"] > D["ph"]), low_range & (D["dc"] < D["pl"]), D["pl"], D["ph"], rr=2.0)
    # 24 outside_day_breakout
    od_prev = np.zeros(n_days, dtype=bool); od_prev[1:] = D["outside_day"][:-1]
    od_prev_bull = np.zeros(n_days, dtype=bool); od_prev_bull[1:] = (D["outside_day"] & D["bullish_candle"])[:-1]
    od_prev_bear = np.zeros(n_days, dtype=bool); od_prev_bear[1:] = (D["outside_day"] & D["bearish_candle"])[:-1]
    _add(entries, "outside_day_breakout", od_prev_bull & (D["dc"] > D["ph"]), od_prev_bear & (D["dc"] < D["pl"]), D["pl"], D["ph"], rr=2.0)
    # 25 session_sweep_fade
    sweep_bull = (D["dl"] < D["pl"]) & (D["dc"] > D["pc"])
    sweep_bear = (D["dh"] > D["ph"]) & (D["dc"] < D["pc"])
    _add(entries, "session_sweep_fade", sweep_bull, sweep_bear, D["dl"], D["dh"], rr=2.0)
    # 26 daily_macd_cross
    _add(entries, "daily_macd_cross", macd_cross_up, macd_cross_dn, D["dc"] - 1.5*D["atr14"], D["dc"] + 1.5*D["atr14"], rr=2.0)
    # 27 high20_breakout
    _add(entries, "high20_breakout", D["dc"] > D["high20"], np.zeros(n_days, dtype=bool), D["low10"], D["high20"], rr=2.0)
    # 28 low20_breakdown
    _add(entries, "low20_breakdown", np.zeros(n_days, dtype=bool), D["dc"] < D["low20"], D["low20"], D["high10"], rr=2.0)
    # 29 high50_breakout
    _add(entries, "high50_breakout", D["dc"] > D["high50"], np.zeros(n_days, dtype=bool), D["low20"], D["high50"], rr=2.0)
    # 30 momentum5_decile
    _add(entries, "momentum5_decile", D["ret5_decile_high"], D["ret5_decile_low"], D["dc"] - D["atr14"], D["dc"] + D["atr14"], rr=2.0)
    # 31 momentum20_threshold
    _add(entries, "momentum20_threshold", D["ret20"] > 5.0, D["ret20"] < -5.0, D["dc"] - 1.5*D["atr14"], D["dc"] + 1.5*D["atr14"], rr=2.0)
    # 32 turtle20
    _add(entries, "turtle20", D["dc"] > D["high20"], D["dc"] < D["low20"], D["low10"], D["high10"], rr=2.0)
    # 33 high10_breakout
    _add(entries, "high10_breakout", D["dc"] > D["high10"], np.zeros(n_days, dtype=bool), D["low5"], D["high10"], rr=2.0)
    # 34 low5_bounce
    _add(entries, "low5_bounce", (D["dl"] <= D["low5"]) & (D["dc"] > _shift1(D["dc"])), np.zeros(n_days, dtype=bool), D["low5"] - D["atr14"], D["dh"], rr=2.0)
    # 35 daily_bb_breakout
    _add(entries, "daily_bb_breakout", D["dc"] > D["bb_upper"], D["dc"] < D["bb_lower"], D["bb_mid"], D["bb_mid"], rr=2.0)
    # 36 monthly_momentum_sign
    _add(entries, "monthly_momentum_sign", D["ret20"] > 2.0, D["ret20"] < -2.0, D["dc"] - 2*D["atr14"], D["dc"] + 2*D["atr14"], rr=2.0)
    # 37 high30_breakout
    _add(entries, "high30_breakout", D["dc"] > D["high30"], np.zeros(n_days, dtype=bool), D["low30"], D["high30"], rr=2.0)
    # 38 low20_bounce
    _add(entries, "low20_bounce", (D["dl"] <= D["low20"]) & (D["dc"] > _shift1(D["dc"])), np.zeros(n_days, dtype=bool), D["low20"] - D["atr14"], D["dh"], rr=2.0)
    # 39 low50_breakdown
    _add(entries, "low50_breakdown", np.zeros(n_days, dtype=bool), D["dc"] < D["low50"], D["low50"], D["high20"], rr=2.0)
    # 40 daily_cci_cross
    cci_cross_up = (D["cci20"] > 0) & (_shift1(D["cci20"]) <= 0)
    cci_cross_dn = (D["cci20"] < 0) & (_shift1(D["cci20"]) >= 0)
    _add(entries, "daily_cci_cross", cci_cross_up, cci_cross_dn, D["dc"] - 1.5*D["atr14"], D["dc"] + 1.5*D["atr14"], rr=2.0)
    # 41 daily_williams_reversal
    williams_cross_up = (D["williams"] > -80) & (_shift1(D["williams"]) <= -80)
    williams_cross_dn = (D["williams"] < -20) & (_shift1(D["williams"]) >= -20)
    _add(entries, "daily_williams_reversal", williams_cross_up, williams_cross_dn, D["dc"] - 1.5*D["atr14"], D["dc"] + 1.5*D["atr14"], rr=2.0)
    # 42 daily_aroon_cross
    aroon_cross_up = (D["aroon_up"] > D["aroon_down"]) & (_shift1(D["aroon_up"]) <= _shift1(D["aroon_down"]))
    aroon_cross_dn = (D["aroon_up"] < D["aroon_down"]) & (_shift1(D["aroon_up"]) >= _shift1(D["aroon_down"]))
    _add(entries, "daily_aroon_cross", aroon_cross_up, aroon_cross_dn, D["dc"] - 1.5*D["atr14"], D["dc"] + 1.5*D["atr14"], rr=2.0)
    # 43 daily_ultimate_reversal
    uo_cross_up = (D["uo"] > 30) & (_shift1(D["uo"]) <= 30)
    uo_cross_dn = (D["uo"] < 70) & (_shift1(D["uo"]) >= 70)
    _add(entries, "daily_ultimate_reversal", uo_cross_up, uo_cross_dn, D["dc"] - 1.5*D["atr14"], D["dc"] + 1.5*D["atr14"], rr=2.0)
    # 44 wednesday_long
    _add(entries, "wednesday_long", D["wd"] == 2, np.zeros(n_days, dtype=bool), D["pl"], D["ph"], rr=2.0)
    # 45 monday_long
    _add(entries, "monday_long", D["wd"] == 0, np.zeros(n_days, dtype=bool), D["pl"], D["ph"], rr=2.0)
    # 46 quarter_start_long
    _add(entries, "quarter_start_long", D["quarter_start"], np.zeros(n_days, dtype=bool), D["pl"], D["ph"], rr=2.0)
    # 47 daily_ema5_20_cross
    e5_20_up = (D["ema5"] > D["ema20"]) & (_shift1(D["ema5"]) <= _shift1(D["ema20"]))
    e5_20_dn = (D["ema5"] < D["ema20"]) & (_shift1(D["ema5"]) >= _shift1(D["ema20"]))
    _add(entries, "daily_ema5_20_cross", e5_20_up, e5_20_dn, D["dc"] - 1.5*D["atr14"], D["dc"] + 1.5*D["atr14"], rr=2.0)
    # 48 daily_sma10_50_cross
    s10_50_up = (D["sma10"] > D["sma50"]) & (_shift1(D["sma10"]) <= _shift1(D["sma50"]))
    s10_50_dn = (D["sma10"] < D["sma50"]) & (_shift1(D["sma10"]) >= _shift1(D["sma50"]))
    _add(entries, "daily_sma10_50_cross", s10_50_up, s10_50_dn, D["dc"] - 1.5*D["atr14"], D["dc"] + 1.5*D["atr14"], rr=2.0)
    # 49 daily_sma20_50_cross
    s20_50_up = (D["sma20"] > D["sma50"]) & (_shift1(D["sma20"]) <= _shift1(D["sma50"]))
    s20_50_dn = (D["sma20"] < D["sma50"]) & (_shift1(D["sma20"]) >= _shift1(D["sma50"]))
    _add(entries, "daily_sma20_50_cross", s20_50_up, s20_50_dn, D["dc"] - 1.5*D["atr14"], D["dc"] + 1.5*D["atr14"], rr=2.0)
    # 50 daily_ema20_50_cross
    e20_50_up = (D["ema20"] > D["ema50"]) & (_shift1(D["ema20"]) <= _shift1(D["ema50"]))
    e20_50_dn = (D["ema20"] < D["ema50"]) & (_shift1(D["ema20"]) >= _shift1(D["ema50"]))
    _add(entries, "daily_ema20_50_cross", e20_50_up, e20_50_dn, D["dc"] - 1.5*D["atr14"], D["dc"] + 1.5*D["atr14"], rr=2.0)
    # 51 daily_close_sma50_cross
    csma50_up = (D["dc"] > D["sma50"]) & (_shift1(D["dc"]) <= _shift1(D["sma50"]))
    csma50_dn = (D["dc"] < D["sma50"]) & (_shift1(D["dc"]) >= _shift1(D["sma50"]))
    _add(entries, "daily_close_sma50_cross", csma50_up, csma50_dn, D["dc"] - 1.5*D["atr14"], D["dc"] + 1.5*D["atr14"], rr=2.0)
    # 52 daily_hammer
    _add(entries, "daily_hammer", D["hammer"], np.zeros(n_days, dtype=bool), D["dl"], D["dh"], rr=2.0)
    # 53 daily_shooting_star
    _add(entries, "daily_shooting_star", np.zeros(n_days, dtype=bool), D["shooting_star"], D["dl"], D["dh"], rr=2.0)
    # 54 daily_doji_breakout
    _add(entries, "daily_doji_breakout", doji_prev & (D["dc"] > D["ph"]), doji_prev & (D["dc"] < D["pl"]), D["pl"], D["ph"], rr=2.0)
    # 55 daily_three_soldiers
    _add(entries, "daily_three_soldiers", D["three_soldiers"], D["three_crows"], D["dl"], D["dh"], rr=2.0)
    # 56 daily_harami
    _add(entries, "daily_harami", D["bull_harami"], D["bear_harami"], D["dl"], D["dh"], rr=2.0)
    # 57 daily_morning_star
    _add(entries, "daily_morning_star", D["morning_star"], D["evening_star"], D["dl"], D["dh"], rr=2.0)
    # 58 daily_piercing_line
    _add(entries, "daily_piercing_line", D["piercing"], np.zeros(n_days, dtype=bool), D["dl"], D["dh"], rr=2.0)
    # 59 daily_marubozu
    _add(entries, "daily_marubozu", D["marubozu_bull"], D["marubozu_bear"], D["dl"], D["dh"], rr=2.0)
    # 60 weekly_ema5_20_cross
    _add(entries, "weekly_ema5_20_cross", D["weekly_ema_cross_up_day"], D["weekly_ema_cross_down_day"], D["dc"] - 1.5*D["atr14"], D["dc"] + 1.5*D["atr14"], rr=2.0)
    # 61 weekly_cci_cross
    _add(entries, "weekly_cci_cross", D["weekly_cci_cross_up_day"], D["weekly_cci_cross_down_day"], D["dc"] - 1.5*D["atr14"], D["dc"] + 1.5*D["atr14"], rr=2.0)
    # 62 weekly_4w_high_breakout
    _add(entries, "weekly_4w_high_breakout", D["weekly_4w_up_day"], D["weekly_4w_down_day"], D["dc"] - 2*D["atr14"], D["dc"] + 2*D["atr14"], rr=2.0)
    # 63 compression_3d_breakout
    comp_prev = np.zeros(n_days, dtype=bool); comp_prev[1:] = D["comp3"][:-1]
    _add(entries, "compression_3d_breakout", comp_prev & (D["dc"] > D["high30"]), comp_prev & (D["dc"] < D["low30"]), D["low30"], D["high30"], rr=2.0)
    # 64 nr7_breakout
    _add(entries, "nr7_breakout", nr7_flag_prev & (D["dc"] > D["ph"]), nr7_flag_prev & (D["dc"] < D["pl"]), D["pl"], D["ph"], rr=2.0)
    # 65 monthly_3m_momentum_sign
    _add(entries, "monthly_3m_momentum_sign", D["ret60"] > 0, D["ret60"] < 0, D["dc"] - 2*D["atr14"], D["dc"] + 2*D["atr14"], rr=2.0)
    # 66 range_11_12_breakout (intraday) approximated daily using prev range
    _add(entries, "range_11_12_breakout", D["dc"] > D["ph"], D["dc"] < D["pl"], D["pl"], D["ph"], rr=2.0)
    # 67 midday_extreme_fade approximated daily
    midday_fade_bull = (D["dc"] < D["pl"]) & (D["dc"] > _shift1(D["dc"]))
    midday_fade_bear = (D["dc"] > D["ph"]) & (D["dc"] < _shift1(D["dc"]))
    _add(entries, "midday_extreme_fade", midday_fade_bull, midday_fade_bear, D["dl"], D["dh"], rr=2.0)
    # 68 daily_close_ema50_long
    cema50_cross = (D["dc"] > D["ema50"]) & (_shift1(D["dc"]) <= _shift1(D["ema50"]))
    _add(entries, "daily_close_ema50_long", cema50_cross, np.zeros(n_days, dtype=bool), D["ema50"], D["dh"], rr=2.0)
    # 69 daily_close_sma100_long
    csma100_cross = (D["dc"] > D["sma100"]) & (_shift1(D["dc"]) <= _shift1(D["sma100"]))
    _add(entries, "daily_close_sma100_long", csma100_cross, np.zeros(n_days, dtype=bool), D["sma100"], D["dh"], rr=2.0)
    # 70 daily_close_ema100_long
    cema100_cross = (D["dc"] > D["ema100"]) & (_shift1(D["dc"]) <= _shift1(D["ema100"]))
    _add(entries, "daily_close_ema100_long", cema100_cross, np.zeros(n_days, dtype=bool), D["ema100"], D["dh"], rr=2.0)
    # 71 pdh_breakout_long
    _add(entries, "pdh_breakout_long", D["dc"] > D["ph"], np.zeros(n_days, dtype=bool), D["pl"], D["ph"], rr=2.0)
    # 72 pdl_breakdown_short
    _add(entries, "pdl_breakdown_short", np.zeros(n_days, dtype=bool), D["dc"] < D["pl"], D["pl"], D["ph"], rr=2.0)
    # 73 weekly_pivot_cross
    _add(entries, "weekly_pivot_cross", D["weekly_pivot_up_day"], D["weekly_pivot_down_day"], D["dc"] - 1.5*D["atr14"], D["dc"] + 1.5*D["atr14"], rr=2.0)
    # 74 daily_close_ema60_long
    cema60_cross = (D["dc"] > D["ema60"]) & (_shift1(D["dc"]) <= _shift1(D["ema60"]))
    _add(entries, "daily_close_ema60_long", cema60_cross, np.zeros(n_days, dtype=bool), D["ema60"], D["dh"], rr=2.0)
    # 75 daily_close_sma60_long
    csma60_cross = (D["dc"] > D["sma60"]) & (_shift1(D["dc"]) <= _shift1(D["sma60"]))
    _add(entries, "daily_close_sma60_long", csma60_cross, np.zeros(n_days, dtype=bool), D["sma60"], D["dh"], rr=2.0)
    # 76 high12_breakout
    _add(entries, "high12_breakout", D["dc"] > D["high12"], np.zeros(n_days, dtype=bool), D["low12"], D["high12"], rr=2.0)
    # 77 piercing_darkcloud_30m (approx daily)
    _add(entries, "piercing_darkcloud_30m", D["piercing"], D["darkcloud"], D["dl"], D["dh"], rr=2.0)
    # 78 spinning_top_pdh_pdl_30m (approx daily)
    _add(entries, "spinning_top_pdh_pdl_30m", st_prev_pdl & (D["dc"] > D["ph"]), st_prev_pdh & (D["dc"] < D["pl"]), D["pl"], D["ph"], rr=2.0)
    # 79 engulf60 (approx daily engulfing)
    _add(entries, "engulf60", D["bull_engulf"], D["bear_engulf"], D["dl"], D["dh"], rr=2.0)
    # 80 marubozu60 (approx daily marubozu)
    _add(entries, "marubozu60", D["marubozu_bull"], D["marubozu_bear"], D["dl"], D["dh"], rr=2.0)
    # 81 harami60 (approx daily harami)
    _add(entries, "harami60", D["bull_harami"], D["bear_harami"], D["dl"], D["dh"], rr=2.0)
    # 82 tweezer60
    tweezer_bottom = np.zeros(n_days, dtype=bool)
    tweezer_top = np.zeros(n_days, dtype=bool)
    for i in range(1, n_days):
        if abs(D["dl"][i] - D["dl"][i-1]) <= 0.001*D["dc"][i] and D["bullish_candle"][i] and D["bearish_candle"][i-1]:
            tweezer_bottom[i] = True
        if abs(D["dh"][i] - D["dh"][i-1]) <= 0.001*D["dc"][i] and D["bearish_candle"][i] and D["bullish_candle"][i-1]:
            tweezer_top[i] = True
    _add(entries, "tweezer60", tweezer_bottom, tweezer_top, D["dl"], D["dh"], rr=2.0)
    # 83 weekly_piercing_darkcloud
    _add(entries, "weekly_piercing_darkcloud", D["weekly_piercing_day"], D["weekly_darkcloud_day"], D["dc"] - 1.5*D["atr14"], D["dc"] + 1.5*D["atr14"], rr=2.0)
    # 84 daily_rsi14_long
    rsi_cross_30 = (D["rsi14"] > 30) & (_shift1(D["rsi14"]) <= 30)
    _add(entries, "daily_rsi14_long", rsi_cross_30, np.zeros(n_days, dtype=bool), D["dc"] - 1.5*D["atr14"], D["dh"], rr=2.0)
    # 85 compression_trail30
    comp30_prev = np.zeros(n_days, dtype=bool); comp30_prev[1:] = (D["prev_range_pct_d"] < 2.0)[:-1]
    _add(entries, "compression_trail30", comp30_prev & (D["dc"] > D["high30"]), comp30_prev & (D["dc"] < D["low30"]), D["low30"], D["high30"], rr=3.0)
    # 86 orb_mom_time120 (intraday) approximated: daily ORB breakout with later start
    _add(entries, "orb_mom_time120", D["dc"] > D["high20"], D["dc"] < D["low20"], D["low20"], D["high20"], rr=3.0, start_min=11*60+15)
    # 87 daily_cci_bounce
    cci_bounce_up = (D["cci20"] > -100) & (_shift1(D["cci20"]) <= -100)
    _add(entries, "daily_cci_bounce", cci_bounce_up, np.zeros(n_days, dtype=bool), D["dc"] - 1.5*D["atr14"], D["dh"], rr=2.0)
    # 88 daily_stoch_bounce
    stoch_bounce_up = (D["stoch_k"] > 20) & (_shift1(D["stoch_k"]) <= 20)
    _add(entries, "daily_stoch_bounce", stoch_bounce_up, np.zeros(n_days, dtype=bool), D["dc"] - 1.5*D["atr14"], D["dh"], rr=2.0)
    # 89 daily_bb_bounce
    bb_bounce_bull = (D["dc"] <= D["bb_lower"]) & (D["dc"] > _shift1(D["dc"]))
    bb_bounce_bear = (D["dc"] >= D["bb_upper"]) & (D["dc"] < _shift1(D["dc"]))
    _add(entries, "daily_bb_bounce", bb_bounce_bull, bb_bounce_bear, D["dc"] - 1.5*D["atr14"], D["dc"] + 1.5*D["atr14"], rr=2.0)
    # 90 cpr_top_fade
    cpr_fade_bear = (D["dc"] > D["cpr_top"]) & (D["dc"] < _shift1(D["dc"]))
    cpr_fade_bull = (D["dc"] < D["cpr_bottom"]) & (D["dc"] > _shift1(D["dc"]))
    _add(entries, "cpr_top_fade", cpr_fade_bull, cpr_fade_bear, D["cpr_bottom"], D["cpr_top"], rr=2.0)
    # 91 weekly_low_bounce
    wlow_bounce = (D["dl"] <= D["low20"]) & (D["dc"] > _shift1(D["dc"]))
    _add(entries, "weekly_low_bounce", wlow_bounce, np.zeros(n_days, dtype=bool), D["low20"] - D["atr14"], D["dh"], rr=2.0)
    # 92 daily_fisher_cross
    fisher_cross_up = (D["fisher"] > 0) & (_shift1(D["fisher"]) <= 0)
    fisher_cross_dn = (D["fisher"] < 0) & (_shift1(D["fisher"]) >= 0)
    _add(entries, "daily_fisher_cross", fisher_cross_up, fisher_cross_dn, D["dc"] - 1.5*D["atr14"], D["dc"] + 1.5*D["atr14"], rr=2.0)
    # 93 daily_connors_rsi
    _add(entries, "daily_connors_rsi", D["crsi"] < 10, D["crsi"] > 90, D["dc"] - 1.5*D["atr14"], D["dc"] + 1.5*D["atr14"], rr=2.0)
    # 94 daily_rvi_cross
    rvi_cross_up = (D["rvi"] > D["rvi_sig"]) & (_shift1(D["rvi"]) <= _shift1(D["rvi_sig"]))
    rvi_cross_dn = (D["rvi"] < D["rvi_sig"]) & (_shift1(D["rvi"]) >= _shift1(D["rvi_sig"]))
    _add(entries, "daily_rvi_cross", rvi_cross_up, rvi_cross_dn, D["dc"] - 1.5*D["atr14"], D["dc"] + 1.5*D["atr14"], rr=2.0)
    # 95 daily_coppock_cross
    coppock_cross_up = (D["coppock"] > 0) & (_shift1(D["coppock"]) <= 0)
    coppock_cross_dn = (D["coppock"] < 0) & (_shift1(D["coppock"]) >= 0)
    _add(entries, "daily_coppock_cross", coppock_cross_up, coppock_cross_dn, D["dc"] - 1.5*D["atr14"], D["dc"] + 1.5*D["atr14"], rr=2.0)
    # 96 daily_key_reversal
    _add(entries, "daily_key_reversal", D["key_rev_bull"], D["key_rev_bear"], D["dl"], D["dh"], rr=2.0)
    # 97 daily_bop_cross
    bop_cross_up = (D["bop"] > 0) & (_shift1(D["bop"]) <= 0)
    bop_cross_dn = (D["bop"] < 0) & (_shift1(D["bop"]) >= 0)
    _add(entries, "daily_bop_cross", bop_cross_up, bop_cross_dn, D["dc"] - 1.5*D["atr14"], D["dc"] + 1.5*D["atr14"], rr=2.0)
    # 98 daily_ichimoku_cloud
    ich_bull = (D["dc"] > D["ich_cloud_top"]) & (D["ich_tenkan"] > D["ich_kijun"])
    ich_bear = (D["dc"] < D["ich_cloud_bottom"]) & (D["ich_tenkan"] < D["ich_kijun"])
    _add(entries, "daily_ichimoku_cloud", ich_bull, ich_bear, D["ich_cloud_bottom"], D["ich_cloud_top"], rr=2.0)
    # 99 daily_ha_flip
    _add(entries, "daily_ha_flip", D["ha_flip_bull"], D["ha_flip_bear"], D["dl"], D["dh"], rr=2.0)
    # 100 daily_demark_td9
    _add(entries, "daily_demark_td9", D["td_buy_sig"], D["td_sell_sig"], D["dc"] - 1.5*D["atr14"], D["dc"] + 1.5*D["atr14"], rr=2.0)
    # 101 volume_profile_lvn (approx: bounce at 20-day low)
    lvn_bull = (D["dl"] <= D["low20"]) & (D["dc"] > _shift1(D["dc"]))
    lvn_bear = (D["dh"] >= D["high20"]) & (D["dc"] < _shift1(D["dc"]))
    _add(entries, "volume_profile_lvn", lvn_bull, lvn_bear, D["low20"] - D["atr14"], D["high20"] + D["atr14"], rr=2.0)
    # 102 airi_equilibrium
    airi_bull = (D["dc"] < D["sma20"] - D["atr14"]) & (D["rsi14"] < 30)
    airi_bear = (D["dc"] > D["sma20"] + D["atr14"]) & (D["rsi14"] > 70)
    _add(entries, "airi_equilibrium", airi_bull, airi_bear, D["dc"] - 1.5*D["atr14"], D["dc"] + 1.5*D["atr14"], rr=2.0)
    # END_ENTRIES
    out = []
    for ent in entries:
        ld = ent["long_day"]; sd = ent["short_day"]
        sl = ent["stop_long_day"]; ss = ent["stop_short_day"]
        long_sig = ld[day_of_bar].copy()
        short_sig = sd[day_of_bar].copy()
        both = long_sig & short_sig
        long_sig[both] = False; short_sig[both] = False
        stop_long_arr = sl[day_of_bar].copy()
        stop_short_arr = ss[day_of_bar].copy()
        out.append(StrategySetup(
            name=ent["name"], family="DAILY", params=ent["params"],
            rr=ent["rr"], cutoff_min=ent["cutoff"], start_min=ent["start_min"],
            long_sig=long_sig, short_sig=short_sig,
            stop_long=stop_long_arr, stop_short=stop_short_arr,
        ))
    return out