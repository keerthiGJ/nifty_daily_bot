from __future__ import annotations

import sys
from dataclasses import dataclass, field
from datetime import date
from pathlib import Path

import numpy as np
import pandas as pd

_ROOT = Path(__file__).resolve().parent.parent
if str(_ROOT) not in sys.path:
    sys.path.insert(0, str(_ROOT))

from bot.costs import estimate_option_charges

# WARNING — SYNTHETIC PREMIUM MODEL. Premiums here are invented
# (ATM = 1% of spot, fixed delta 0.5, no theta/IV/expiry/strike).
# Every PF/PnL from this engine measures these assumptions, NOT the
# market. It cannot validate profitability or prove an edge; use it
# only for rough signal-shape screening. Real validation needs real
# fixed-strike premium data and paper sessions.
SYNTHETIC_PREMIUM_WARNING = (
    "SYNTHETIC PREMIUM BACKTEST: premium = 1% of spot, delta fixed 0.5, "
    "no theta/IV/expiry. Results measure the assumption, not the market. "
    "Not evidence of profitability."
)
LOT_SIZE = 65
DELTA = 0.5
PREMIUM_PCT = 0.01        # ATM option premium ~ 1% of spot (synthetic)
SLIPPAGE_RS = 65.0        # round-trip slippage per trade
MAX_LOSS_RS = 3500.0      # per-trade max loss cap
START_MIN = 9 * 60 + 20   # 09:20
SQUARE_OFF_MIN = 15 * 60 + 15  # 15:15
CUTOFF_MIN = 13 * 60 + 30  # 13:30

MAX_POINTS = MAX_LOSS_RS / (DELTA * LOT_SIZE)


def _shift1(arr: np.ndarray) -> np.ndarray:
    if np.issubdtype(arr.dtype, np.floating):
        out = np.empty_like(arr, dtype=float)
    else:
        out = np.empty(arr.shape, dtype=float)
    out[0] = np.nan
    out[1:] = arr[:-1]
    return out


def _ema(close: np.ndarray, period: int) -> np.ndarray:
    return pd.Series(close).ewm(span=period, adjust=False, min_periods=period).mean().to_numpy()


def _atr(high: np.ndarray, low: np.ndarray, close: np.ndarray, period: int) -> np.ndarray:
    prev_close = _shift1(close)
    tr = np.maximum.reduce([
        high - low,
        np.abs(high - prev_close),
        np.abs(low - prev_close),
    ])
    return pd.Series(tr).rolling(period, min_periods=period).mean().to_numpy()


def _rsi(close: np.ndarray, period: int) -> np.ndarray:
    delta = pd.Series(close).diff()
    gain = delta.clip(lower=0).ewm(alpha=1.0 / period, adjust=False, min_periods=period).mean()
    loss = (-delta.clip(upper=0)).ewm(alpha=1.0 / period, adjust=False, min_periods=period).mean()
    rs = gain / loss.replace(0.0, np.nan)
    return (100.0 - 100.0 / (1.0 + rs)).to_numpy()


def _supertrend(high: np.ndarray, low: np.ndarray, close: np.ndarray, period: int, mult: float):
    atr = _atr(high, low, close, period)
    hl2 = (high + low) / 2.0
    upper = hl2 + mult * atr
    lower = hl2 - mult * atr
    n = len(close)
    direction = np.ones(n, dtype=np.int8)
    line = np.full(n, np.nan, dtype=float)
    final_upper = upper.copy()
    final_lower = lower.copy()
    started = False
    for i in range(1, n):
        if not np.isfinite(atr[i]):
            continue
        if not started:
            started = True
            final_upper[i] = upper[i]
            final_lower[i] = lower[i]
            direction[i] = 1
            line[i] = final_lower[i]
            continue
        final_upper[i] = min(upper[i], final_upper[i - 1]) if close[i - 1] <= final_upper[i - 1] else upper[i]
        final_lower[i] = max(lower[i], final_lower[i - 1]) if close[i - 1] >= final_lower[i - 1] else lower[i]
        if direction[i - 1] == 1:
            direction[i] = -1 if close[i] < final_lower[i] else 1
        else:
            direction[i] = 1 if close[i] > final_upper[i] else -1
        line[i] = final_lower[i] if direction[i] == 1 else final_upper[i]
    return direction, line


@dataclass
class Features:
    dates: list[date]
    day_slices: list[tuple[int, int]]
    n: int
    open: np.ndarray
    high: np.ndarray
    low: np.ndarray
    close: np.ndarray
    minute: np.ndarray
    weekday: np.ndarray
    prev_close: np.ndarray
    prev_high: np.ndarray
    prev_low: np.ndarray
    prev_range_pct: np.ndarray
    prev_atr14_pct: np.ndarray
    gap_pct: np.ndarray
    vol_ok: np.ndarray
    first_bar: np.ndarray
    vwap: np.ndarray
    ema: dict[int, np.ndarray]
    atr: dict[int, np.ndarray]
    rsi: dict[int, np.ndarray]
    stoch: dict[int, np.ndarray]
    rollmax: dict[int, np.ndarray]
    rollmin: dict[int, np.ndarray]
    supertrend: dict[tuple[int, float], tuple[np.ndarray, np.ndarray]]
    macd: dict[tuple[int, int, int], tuple[np.ndarray, np.ndarray]]
    bb_lower: np.ndarray
    bb_upper: np.ndarray
    bb_mid: np.ndarray
    orb: dict[int, tuple[np.ndarray, np.ndarray]]
    window_mom: dict[int, dict[str, np.ndarray]]
    renko: dict[tuple[float, int], dict[str, np.ndarray]]
    mtf: dict
    prev_arr: dict[str, np.ndarray] = field(default_factory=dict)


def load_market_data(csv_path: Path) -> pd.DataFrame:
    df = pd.read_csv(csv_path)
    df["timestamp"] = pd.to_datetime(df["timestamp"])
    df = df.sort_values("timestamp").drop_duplicates("timestamp").reset_index(drop=True)
    df["date"] = df["timestamp"].dt.date
    df["minute"] = df["timestamp"].dt.hour * 60 + df["timestamp"].dt.minute
    return df


def build_features(df: pd.DataFrame) -> Features:
    o = df["open"].to_numpy(dtype=float)
    h = df["high"].to_numpy(dtype=float)
    l = df["low"].to_numpy(dtype=float)
    c = df["close"].to_numpy(dtype=float)
    minute = df["minute"].to_numpy(dtype=np.int32)
    n = len(df)

    dates = list(pd.unique(df["date"]))
    day_slices: list[tuple[int, int]] = []
    day_ids = np.empty(n, dtype=np.int32)
    start = 0
    for i in range(1, n + 1):
        if i == n or minute[i] < minute[start] or df["date"].iat[i] != df["date"].iat[start]:
            day_slices.append((start, i))
            day_ids[start:i] = len(day_slices) - 1
            start = i

    daily = df.groupby("date").agg(
        dopen=("open", "first"),
        dhigh=("high", "max"),
        dlow=("low", "min"),
        dclose=("close", "last"),
    )
    prev_close_d = daily["dclose"].shift(1)
    tr_d = np.maximum.reduce([
        (daily["dhigh"] - daily["dlow"]).to_numpy(dtype=float),
        (daily["dhigh"] - prev_close_d).abs().to_numpy(dtype=float),
        (daily["dlow"] - prev_close_d).abs().to_numpy(dtype=float),
    ])
    daily["range_pct"] = (daily["dhigh"] - daily["dlow"]) / daily["dclose"] * 100.0
    daily["atr14_pct"] = pd.Series(tr_d).rolling(14, min_periods=14).mean().to_numpy() / daily["dclose"] * 100.0
    daily["prev_close"] = prev_close_d
    daily["prev_high"] = daily["dhigh"].shift(1)
    daily["prev_low"] = daily["dlow"].shift(1)
    daily["prev_range_pct"] = daily["range_pct"].shift(1)
    daily["prev_atr14_pct"] = daily["atr14_pct"].shift(1)
    daily["gap_pct"] = (daily["dopen"] - prev_close_d) / prev_close_d * 100.0

    day_date = df["date"]
    def _bar(series: pd.Series) -> np.ndarray:
        return day_date.map(series).to_numpy(dtype=float)

    prev_close = _bar(daily["prev_close"])
    prev_high = _bar(daily["prev_high"])
    prev_low = _bar(daily["prev_low"])
    prev_range_pct = _bar(daily["prev_range_pct"])
    prev_atr14_pct = _bar(daily["prev_atr14_pct"])
    gap_pct = _bar(daily["gap_pct"])
    valid_prior = (
        np.isfinite(prev_close)
        & np.isfinite(prev_range_pct)
        & np.isfinite(prev_atr14_pct)
    )
    # PAPER PF filter thresholds: prev day range < 1.5% and ATR14 < 1.6%.
    vol_ok = valid_prior & (prev_range_pct < 1.5) & (prev_atr14_pct < 1.6)

    first_bar = np.zeros(n, dtype=bool)
    for s, e in day_slices:
        idx = np.flatnonzero(minute[s:e] >= START_MIN)
        if idx.size:
            first_bar[s + int(idx[0])] = True

    # Day-reset cumulative typical price average as VWAP proxy (data has no volume).
    typical = (h + l + c) / 3.0
    vwap = np.full(n, np.nan, dtype=float)
    for s, e in day_slices:
        cs = np.cumsum(typical[s:e])
        vwap[s:e] = cs / np.arange(1, e - s + 1)

    emas = {p: _ema(c, p) for p in (9, 20, 21, 50, 200)}
    atrs = {p: _atr(h, l, c, p) for p in (7, 14)}
    rsis = {p: _rsi(c, p) for p in (9, 14)}
    stochs = {}
    for p in (9, 14):
        hh = pd.Series(h).rolling(p, min_periods=p).max()
        ll = pd.Series(l).rolling(p, min_periods=p).min()
        denom = (hh - ll).replace(0, np.nan)
        stochs[p] = ((100.0 * (pd.Series(c) - ll) / denom)).to_numpy()

    series_h = pd.Series(h)
    series_l = pd.Series(l)
    rollmax = {p: series_h.rolling(p, min_periods=p).max().shift(1).to_numpy() for p in (2, 3, 4, 10, 15, 30, 60)}
    rollmin = {p: series_l.rolling(p, min_periods=p).min().shift(1).to_numpy() for p in (2, 3, 4, 10, 15, 30, 60)}

    supertrends = {}
    for period in (7, 10):
        for mult in (2.0, 3.0):
            supertrends[(period, mult)] = _supertrend(h, l, c, period, mult)

    macds = {}
    for fast, slow, sigp in ((12, 26, 9), (9, 21, 7)):
        macd_line = _ema(c, fast) - _ema(c, slow)
        signal_line = _ema(macd_line, sigp)
        macds[(fast, slow, sigp)] = (macd_line, signal_line)

    mid = pd.Series(c).rolling(20, min_periods=20).mean()
    sd = pd.Series(c).rolling(20, min_periods=20).std(ddof=0)
    bb_mid = mid.to_numpy()
    bb_lower = (mid - 2.0 * sd).to_numpy()
    bb_upper = (mid + 2.0 * sd).to_numpy()

    # Opening range high/low for each range size, valid from range end onward.
    orb: dict[int, tuple[np.ndarray, np.ndarray]] = {}
    for rng in (15, 20, 30, 45, 60):
        or_end = 9 * 60 + 15 + rng
        or_high = np.full(n, np.nan, dtype=float)
        or_low = np.full(n, np.nan, dtype=float)
        for s, e in day_slices:
            mins = minute[s:e]
            win = mins < or_end
            if win.sum() < rng:
                continue
            after = mins >= or_end
            if not after.any():
                continue
            seg_h = or_high[s:e]
            seg_l = or_low[s:e]
            seg_h[after] = float(h[s:e][win].max())
            seg_l[after] = float(l[s:e][win].min())
        orb[rng] = (or_high, or_low)

    # First-window momentum signals (first 15/30 min candle direction).
    window_mom: dict[int, dict[str, np.ndarray]] = {}
    for w in (15, 30):
        or_end = 9 * 60 + 15 + w
        long_sig = np.zeros(n, dtype=bool)
        short_sig = np.zeros(n, dtype=bool)
        stop_long = np.full(n, np.nan, dtype=float)
        stop_short = np.full(n, np.nan, dtype=float)
        for s, e in day_slices:
            mins = minute[s:e]
            win = mins < or_end
            if win.sum() < w:
                continue
            trig = np.flatnonzero(mins >= or_end)
            if trig.size == 0:
                continue
            k = s + int(trig[0])
            w_open = float(o[s:e][win][0])
            w_close = float(c[s:e][win][-1])
            if w_close > w_open:
                long_sig[k] = True
                stop_long[k] = float(l[s:e][win].min())
            elif w_close < w_open:
                short_sig[k] = True
                stop_short[k] = float(h[s:e][win].max())
        window_mom[w] = {
            "long": long_sig,
            "short": short_sig,
            "stop_long": stop_long,
            "stop_short": stop_short,
        }

    weekday = df["timestamp"].dt.weekday.to_numpy(dtype=np.int8)

    renko: dict[tuple[float, int], dict[str, np.ndarray]] = {}
    for box, rev in ((10.0, 2), (10.0, 4), (12.5, 2), (12.5, 4), (15.0, 2), (15.0, 4)):
        renko[(box, rev)] = _build_renko_states(c, day_slices, box, rev)

    mtf = _build_mtf_5m(o, h, l, c, minute, day_slices)

    return Features(
        dates=dates,
        day_slices=day_slices,
        n=n,
        open=o,
        high=h,
        low=l,
        close=c,
        minute=minute,
        weekday=weekday,
        prev_close=prev_close,
        prev_high=prev_high,
        prev_low=prev_low,
        prev_range_pct=prev_range_pct,
        prev_atr14_pct=prev_atr14_pct,
        gap_pct=gap_pct,
        vol_ok=vol_ok,
        first_bar=first_bar,
        vwap=vwap,
        ema=emas,
        atr=atrs,
        rsi=rsis,
        stoch=stochs,
        rollmax=rollmax,
        rollmin=rollmin,
        supertrend=supertrends,
        macd=macds,
        bb_lower=bb_lower,
        bb_upper=bb_upper,
        bb_mid=bb_mid,
        orb=orb,
        window_mom=window_mom,
        renko=renko,
        mtf=mtf,
        prev_arr={},
    )


def _build_renko_states(
    c: np.ndarray, day_slices: list[tuple[int, int]], box: float, rev: int
) -> dict[str, np.ndarray]:
    """Per-day-reset Q-Renko brick state (approximation of the bot's Renko engine)."""
    n = len(c)
    out: dict[str, np.ndarray] = {
        k: np.full(n, np.nan, dtype=float)
        for k in ("close", "ema9", "ema21", "prev_low", "prev_high")
    }
    out["green"] = np.zeros(n, dtype=bool)
    for s, e in day_slices:
        if e - s < 2:
            continue
        last_close = float(c[s])
        last_green = True
        r_close: list[float] = []
        r_low: list[float] = []
        r_high: list[float] = []
        r_green: list[bool] = []
        counts: list[tuple[int, int]] = []
        for j in range(s + 1, e):
            price = float(c[j])
            made = 0
            while made < 100:
                if last_green:
                    up = last_close + box
                    down = last_close - rev * box
                else:
                    up = last_close + rev * box
                    down = last_close - box
                if price >= up:
                    if last_green:
                        b_open, b_close = last_close, last_close + box
                    else:
                        b_open, b_close = last_close + (rev - 1) * box, last_close + rev * box
                    r_close.append(b_close)
                    r_low.append(b_open)
                    r_high.append(b_close)
                    r_green.append(True)
                    last_close, last_green = b_close, True
                    made += 1
                elif price <= down:
                    if not last_green:
                        b_open, b_close = last_close, last_close - box
                    else:
                        b_open, b_close = last_close - (rev - 1) * box, last_close - rev * box
                    r_close.append(b_close)
                    r_low.append(b_close)
                    r_high.append(b_open)
                    r_green.append(False)
                    last_close, last_green = b_close, False
                    made += 1
                else:
                    break
            counts.append((j, len(r_close)))
        if len(r_close) < 21:
            continue
        c_arr = np.asarray(r_close, dtype=float)
        e9 = _ema(c_arr, 9)
        e21 = _ema(c_arr, 21)
        for j, k in counts:
            if k < 21:
                continue
            idx = k - 1
            out["close"][j] = c_arr[idx]
            out["green"][j] = bool(r_green[idx])
            out["ema9"][j] = e9[idx]
            out["ema21"][j] = e21[idx]
            if idx >= 1:
                out["prev_low"][j] = r_low[idx - 1]
                out["prev_high"][j] = r_high[idx - 1]
    return out


def _build_mtf_5m(
    o: np.ndarray, h: np.ndarray, l: np.ndarray, c: np.ndarray,
    minute: np.ndarray, day_slices: list[tuple[int, int]],
) -> dict:
    """Complete 5-minute bars mapped to the next 1-minute bar (safe entry timing)."""
    m_open: list[float] = []
    m_high: list[float] = []
    m_low: list[float] = []
    m_close: list[float] = []
    target: list[int] = []
    for s, e in day_slices:
        buckets: dict[int, list[int]] = {}
        for j in range(s, e):
            buckets.setdefault((int(minute[j]) // 5) * 5, []).append(j)
        for b in sorted(buckets):
            idxs = buckets[b]
            if len(idxs) != 5:
                continue
            if any(int(minute[idxs[k]]) != int(minute[idxs[0]]) + k for k in range(5)):
                continue
            last = idxs[-1]
            m_open.append(float(o[idxs[0]]))
            m_high.append(float(h[idxs].max()))
            m_low.append(float(l[idxs].min()))
            m_close.append(float(c[last]))
            target.append(last + 1 if last + 1 < e else -1)
    result: dict = {
        "target": np.asarray(target, dtype=np.int32),
        "open": np.asarray(m_open, dtype=float),
        "high": np.asarray(m_high, dtype=float),
        "low": np.asarray(m_low, dtype=float),
        "close": np.asarray(m_close, dtype=float),
    }
    mc = result["close"]
    mh = result["high"]
    ml = result["low"]
    if len(mc) == 0:
        result["ema"] = {p: np.array([]) for p in (9, 20, 21, 50)}
        result["atr14"] = np.array([])
        result["supertrend"] = {}
        result["bb_lower"] = result["bb_upper"] = result["bb_mid"] = np.array([])
        return result
    result["ema"] = {p: _ema(mc, p) for p in (9, 20, 21, 50)}
    result["atr14"] = _atr(mh, ml, mc, 14)
    result["supertrend"] = {
        (period, mult): _supertrend(mh, ml, mc, period, mult)
        for period in (7, 10) for mult in (2.0, 3.0)
    }
    mid = pd.Series(mc).rolling(20, min_periods=20).mean()
    sd = pd.Series(mc).rolling(20, min_periods=20).std(ddof=0)
    result["bb_mid"] = mid.to_numpy()
    result["bb_lower"] = (mid - 2.0 * sd).to_numpy()
    result["bb_upper"] = (mid + 2.0 * sd).to_numpy()
    return result


def _trade_pnl(entry_spot: float, exit_spot: float, is_long: bool) -> tuple[float, float, float, float]:
    opt_entry = max(0.05, entry_spot * PREMIUM_PCT)
    move_pts = (exit_spot - entry_spot) if is_long else (entry_spot - exit_spot)
    opt_exit = max(0.05, opt_entry + move_pts * DELTA)
    qty = LOT_SIZE
    gross = (opt_exit - opt_entry) * qty
    buy_value = opt_entry * qty
    sell_value = opt_exit * qty
    charges = float(estimate_option_charges(buy_value, sell_value)["total"])
    net = gross - charges - SLIPPAGE_RS
    return round(gross, 2), round(charges, 2), round(SLIPPAGE_RS, 2), round(net, 2)


def simulate(
    feat: Features,
    long_sig: np.ndarray,
    short_sig: np.ndarray,
    stop_long: np.ndarray,
    stop_short: np.ndarray,
    *,
    rr: float | None = None,
    exit_long: np.ndarray | None = None,
    exit_short: np.ndarray | None = None,
    cutoff_min: int = CUTOFF_MIN,
    start_min: int = START_MIN,
    vol_filter: np.ndarray | None = None,
) -> list[dict]:
    """Simulate option-buying trades (1 trade/day, close-based, EOD square-off)."""
    c = feat.close
    minute = feat.minute
    qty = LOT_SIZE
    trades: list[dict] = []

    for day_idx, (s, e) in enumerate(feat.day_slices):
        mins = minute[s:e]
        cday = c[s:e]
        ls = long_sig[s:e]
        ss = short_sig[s:e]
        if vol_filter is not None:
            allowed = vol_filter[s:e]
            ls = ls & allowed
            ss = ss & allowed
        elig = (mins >= start_min) & (mins <= cutoff_min) & (mins < SQUARE_OFF_MIN)
        any_sig = (ls | ss) & elig
        if not any_sig.any():
            continue
        sig_idx = np.flatnonzero(any_sig)
        ambiguous = ls[sig_idx] == ss[sig_idx]
        if ambiguous.any():
            keep = ~ambiguous
            if not keep.any():
                continue
            sig_idx = sig_idx[keep]
        i0 = int(sig_idx[0])
        is_long = bool(ls[i0])
        entry = float(cday[i0])
        stop = float(stop_long[s + i0]) if is_long else float(stop_short[s + i0])
        if not np.isfinite(stop):
            continue
        if is_long and stop >= entry:
            continue
        if (not is_long) and stop <= entry:
            continue
        risk = (entry - stop) if is_long else (stop - entry)
        target = entry + (rr * risk if is_long else -rr * risk) if rr else None

        eod_candidates = np.flatnonzero(mins >= SQUARE_OFF_MIN)
        eod_rel = int(eod_candidates[0]) if eod_candidates.size else (e - s)
        lo = i0 + 1
        end_rel = min(eod_rel, e - s)
        exit_rel: int | None = None
        exit_spot: float | None = None
        reason = "EOD"

        if lo < end_rel:
            cseg = cday[lo:end_rel]
            stop_hit = (cseg <= stop) if is_long else (cseg >= stop)
            if rr is not None and target is not None:
                target_hit = (cseg >= target) if is_long else (cseg <= target)
            else:
                target_hit = np.zeros_like(stop_hit, dtype=bool)
            move = (cseg - entry) if is_long else (entry - cseg)
            loss_hit = move * DELTA * qty <= -MAX_LOSS_RS
            if is_long and exit_long is not None:
                es = exit_long[s + lo:s + end_rel]
            elif (not is_long) and exit_short is not None:
                es = exit_short[s + lo:s + end_rel]
            else:
                es = np.zeros(stop_hit.shape, dtype=bool)
            any_hit = stop_hit | target_hit | loss_hit | es
            if any_hit.any():
                j = int(np.argmax(any_hit))
                exit_rel = lo + j
                if loss_hit[j]:
                    reason = "MAX_LOSS"
                    exit_spot = entry - (MAX_POINTS if is_long else -MAX_POINTS)
                elif stop_hit[j]:
                    reason = "STOP"
                    exit_spot = float(cseg[j])
                elif target_hit[j]:
                    reason = "TARGET"
                    exit_spot = float(cseg[j])
                else:
                    reason = "SIGNAL"
                    exit_spot = float(cseg[j])

        if exit_spot is None:
            if eod_rel < e - s:
                exit_rel = eod_rel
                exit_spot = float(cday[eod_rel])
            else:
                exit_rel = (e - s) - 1
                exit_spot = float(cday[-1])
            reason = "EOD"

        gross, charges, slippage, net = _trade_pnl(entry, exit_spot, is_long)
        d = feat.dates[day_idx]
        trades.append({
            "date": str(d),
            "year": int(str(d)[:4]),
            "direction": "LONG" if is_long else "SHORT",
            "entry_time": feat.minute[s + i0],
            "exit_time": feat.minute[s + exit_rel],
            "entry_spot": round(entry, 2),
            "exit_spot": round(exit_spot, 2),
            "stop_spot": round(stop, 2),
            "target_spot": round(target, 2) if target is not None else round(stop, 2),
            "exit_reason": reason,
            "gross": gross,
            "charges": charges,
            "slippage": slippage,
            "net": net,
        })
    return trades


def metrics(trades: list[dict]) -> dict:
    if not trades:
        return {
            "trades": 0, "win_pct": 0.0, "gross_pnl": 0.0, "costs": 0.0,
            "net_pnl": 0.0, "avg_net": 0.0, "pf": 0.0, "max_dd": 0.0,
            "long_trades": 0, "short_trades": 0, "per_year": {},
        }
    net = np.asarray([t["net"] for t in trades], dtype=float)
    gross = float(sum(t["gross"] for t in trades))
    costs = float(sum(t["charges"] + t["slippage"] for t in trades))
    wins = net > 0
    gross_profit = float(net[wins].sum())
    gross_loss = float(-net[~wins].sum())
    pf = (gross_profit / gross_loss) if gross_loss > 0 else (999.0 if gross_profit > 0 else 0.0)
    cum = np.cumsum(net)
    peak = np.maximum.accumulate(np.concatenate(([0.0], cum)))[1:]
    mdd = float(np.min(cum - peak))
    per_year: dict[int, float] = {}
    for t in trades:
        per_year[t["year"]] = round(per_year.get(t["year"], 0.0) + float(t["net"]), 2)
    return {
        "trades": int(len(net)),
        "win_pct": round(float(wins.mean()) * 100.0, 1),
        "gross_pnl": round(gross, 2),
        "costs": round(costs, 2),
        "net_pnl": round(float(net.sum()), 2),
        "avg_net": round(float(net.mean()), 2),
        "pf": round(float(pf), 3),
        "max_dd": round(mdd, 2),
        "long_trades": int(sum(1 for t in trades if t["direction"] == "LONG")),
        "short_trades": int(sum(1 for t in trades if t["direction"] == "SHORT")),
        "per_year": per_year,
    }
