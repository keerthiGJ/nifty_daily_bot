"""Option-buying strategy families and parameter grid for the backtest bot.

Every strategy is directional only (bullish -> buy CE / LONG, bearish -> buy PE / SHORT).
All signals use data up to the signal bar close (no look-ahead).
"""
from __future__ import annotations

from dataclasses import dataclass, field
from itertools import product

import numpy as np
import pandas as pd

from .model import CUTOFF_MIN, Features, _shift1


@dataclass
class StrategySetup:
    name: str
    family: str
    params: dict
    rr: float
    cutoff_min: int
    long_sig: np.ndarray
    short_sig: np.ndarray
    stop_long: np.ndarray
    stop_short: np.ndarray
    exit_long: np.ndarray | None = None
    exit_short: np.ndarray | None = None
    vol_filter: np.ndarray | None = None
    start_min: int = 9 * 60 + 20
    extra: dict = field(default_factory=dict)


def _fmt(minute: int) -> str:
    return f"{minute // 60:02d}:{minute % 60:02d}"


def _map5(mtf: dict, values: np.ndarray, n1: int, fill, dtype) -> np.ndarray:
    """Map a 5-minute bar array to the next 1-minute bar (no look-ahead)."""
    out = np.full(n1, fill, dtype=dtype)
    tgt = mtf["target"]
    valid = tgt >= 0
    out[tgt[valid]] = values[valid]
    return out


def build_suite(feat: Features, family_filter: str | None = None) -> list[StrategySetup]:
    setups: list[StrategySetup] = []
    c = feat.close
    o = feat.open
    h = feat.high
    l = feat.low
    minute = feat.minute
    atr14 = feat.atr[14]
    valid_prior = (
        np.isfinite(feat.prev_close)
        & np.isfinite(feat.prev_high)
        & np.isfinite(feat.prev_low)
        & np.isfinite(feat.prev_range_pct)
        & np.isfinite(feat.prev_atr14_pct)
    )

    def add(name: str, family: str, params: dict, rr: float, cutoff: int,
            long_sig, short_sig, stop_long, stop_short,
            exit_long=None, exit_short=None, vol_filter=None) -> None:
        if family_filter and family.upper() != family_filter.upper():
            return
        setups.append(StrategySetup(
            name=name, family=family, params=params, rr=rr, cutoff_min=cutoff,
            long_sig=long_sig, short_sig=short_sig,
            stop_long=stop_long, stop_short=stop_short,
            exit_long=exit_long, exit_short=exit_short, vol_filter=vol_filter,
        ))

    # 1) Opening Range Breakout (ORB)
    for rng, rr, cutoff, vol in product(
        (15, 20, 30, 45, 60), (1.5, 2.0, 2.5, 3.0), (10 * 60 + 15, 11 * 60, CUTOFF_MIN), (False, True)
    ):
        or_high, or_low = feat.orb[rng]
        long_sig = np.isfinite(or_high) & (c > or_high)
        short_sig = np.isfinite(or_low) & (c < or_low)
        add(
            name=f"ORB-{rng}m | RR{rr} | cut {_fmt(cutoff)} | vol={'Y' if vol else 'N'}",
            family="ORB",
            params={"range_min": rng, "cutoff": _fmt(cutoff), "vol_filter": vol},
            rr=rr, cutoff=cutoff,
            long_sig=long_sig, short_sig=short_sig,
            stop_long=or_low, stop_short=or_high,
            vol_filter=feat.vol_ok if vol else None,
        )

    # 2) EMA crossover + optional EMA200 trend filter
    for (fast, slow), rr, mult, trend in product(
        ((9, 21), (20, 50)), (1.5, 2.0, 3.0), (1.0, 1.5), (False, True)
    ):
        f = feat.ema[fast]
        s = feat.ema[slow]
        pf = _shift1(f)
        ps = _shift1(s)
        cross_up = (f > s) & (pf <= ps)
        cross_dn = (f < s) & (pf >= ps)
        if trend:
            cross_up = cross_up & (c > feat.ema[200])
            cross_dn = cross_dn & (c < feat.ema[200])
        add(
            name=f"EMA{fast}/{slow} | RR{rr} | ATRx{mult} | trend={'Y' if trend else 'N'}",
            family="EMA_CROSS",
            params={"fast": fast, "slow": slow, "atr_mult": mult, "ema200_filter": trend},
            rr=rr, cutoff=CUTOFF_MIN,
            long_sig=cross_up, short_sig=cross_dn,
            stop_long=c - mult * atr14, stop_short=c + mult * atr14,
            exit_long=cross_dn, exit_short=cross_up,
        )

    # 3) Supertrend flip
    for period, mult, rr in product((7, 10), (2.0, 3.0), (1.5, 2.0, 3.0)):
        direction, line = feat.supertrend[(period, mult)]
        prev_dir = _shift1(direction)
        long_sig = (direction == 1) & (prev_dir == -1)
        short_sig = (direction == -1) & (prev_dir == 1)
        add(
            name=f"Supertrend({period},{mult}) | RR{rr}",
            family="SUPERTREND",
            params={"st_period": period, "st_mult": mult},
            rr=rr, cutoff=CUTOFF_MIN,
            long_sig=long_sig, short_sig=short_sig,
            stop_long=line, stop_short=line,
            exit_long=direction == -1, exit_short=direction == 1,
        )

    # 4) VWAP breakout / pullback (VWAP = day cumulative typical price proxy)
    vwap = feat.vwap
    pv = _shift1(vwap)
    pc = _shift1(c)
    for mode, rr, cutoff in product(("breakout", "pullback"), (1.5, 2.0, 3.0), (11 * 60, CUTOFF_MIN)):
        if mode == "breakout":
            long_sig = (pc <= pv) & (c > vwap)
            short_sig = (pc >= pv) & (c < vwap)
        else:
            long_sig = (c > vwap) & (l <= vwap)
            short_sig = (c < vwap) & (h >= vwap)
        long_sig = long_sig & (minute >= 9 * 60 + 30)
        short_sig = short_sig & (minute >= 9 * 60 + 30)
        add(
            name=f"VWAP-{mode} | RR{rr} | cut {_fmt(cutoff)}",
            family="VWAP",
            params={"mode": mode, "cutoff": _fmt(cutoff)},
            rr=rr, cutoff=cutoff,
            long_sig=long_sig, short_sig=short_sig,
            stop_long=feat.rollmin[10], stop_short=feat.rollmax[10],
        )

    # 5) RSI reversal
    for period, (os_, ob_), rr in product((9, 14), ((30, 70), (35, 65)), (1.5, 2.0, 2.5)):
        r = feat.rsi[period]
        pr = _shift1(r)
        long_sig = (pr < os_) & (r >= os_)
        short_sig = (pr > ob_) & (r <= ob_)
        add(
            name=f"RSI{period} | {os_}/{ob_} | RR{rr}",
            family="RSI_REVERSAL",
            params={"rsi_period": period, "oversold": os_, "overbought": ob_},
            rr=rr, cutoff=CUTOFF_MIN,
            long_sig=long_sig, short_sig=short_sig,
            stop_long=c - 1.5 * atr14, stop_short=c + 1.5 * atr14,
        )

    # 6) Donchian channel breakout
    for lb, rr, stop_mode in product((15, 30, 60), (1.5, 2.0, 2.5), ("channel", "atr")):
        maxh = feat.rollmax[lb]
        minl = feat.rollmin[lb]
        long_sig = c > maxh
        short_sig = c < minl
        if stop_mode == "channel":
            stop_long, stop_short = minl, maxh
        else:
            stop_long, stop_short = c - 1.5 * atr14, c + 1.5 * atr14
        add(
            name=f"Donchian-{lb} | RR{rr} | stop={stop_mode}",
            family="DONCHIAN",
            params={"lookback": lb, "stop_mode": stop_mode},
            rr=rr, cutoff=CUTOFF_MIN,
            long_sig=long_sig, short_sig=short_sig,
            stop_long=stop_long, stop_short=stop_short,
        )

    # 7) Previous day high/low breakout
    for buf, rr in product((0.0, 0.05), (1.5, 2.0, 3.0)):
        long_sig = valid_prior & (c > feat.prev_high * (1.0 + buf / 100.0))
        short_sig = valid_prior & (c < feat.prev_low * (1.0 - buf / 100.0))
        add(
            name=f"PDH/PDL breakout | buf{buf}% | RR{rr}",
            family="PDH_PDL",
            params={"buffer_pct": buf},
            rr=rr, cutoff=CUTOFF_MIN,
            long_sig=long_sig, short_sig=short_sig,
            stop_long=feat.prev_low, stop_short=feat.prev_high,
        )

    # 8) Central Pivot Range (CPR) breakout
    pivot = (feat.prev_high + feat.prev_low + feat.prev_close) / 3.0
    bc = (feat.prev_high + feat.prev_low) / 2.0
    tc = 2.0 * pivot - bc
    top = np.maximum(bc, tc)
    bottom = np.minimum(bc, tc)
    for rr in (1.5, 2.0, 3.0):
        add(
            name=f"CPR breakout | RR{rr}",
            family="CPR",
            params={},
            rr=rr, cutoff=CUTOFF_MIN,
            long_sig=valid_prior & (c > top),
            short_sig=valid_prior & (c < bottom),
            stop_long=bottom, stop_short=top,
        )

    # 9) Gap-open momentum (trade in gap direction at first bar after 09:20)
    for thresh, rr in product((0.2, 0.4, 0.6), (1.5, 2.0, 3.0)):
        base = valid_prior & feat.first_bar
        add(
            name=f"Gap momentum >{thresh}% | RR{rr}",
            family="GAP_MOMENTUM",
            params={"gap_pct": thresh},
            rr=rr, cutoff=9 * 60 + 30,
            long_sig=base & (feat.gap_pct > thresh),
            short_sig=base & (feat.gap_pct < -thresh),
            stop_long=feat.prev_close, stop_short=feat.prev_close,
        )

    # 10) First 15/30 minute candle direction
    for w, rr in product((15, 30), (1.5, 2.0, 3.0)):
        wm = feat.window_mom[w]
        add(
            name=f"First-{w}m momentum | RR{rr}",
            family="WINDOW_MOMENTUM",
            params={"window_min": w},
            rr=rr, cutoff=10 * 60 + 30,
            long_sig=wm["long"], short_sig=wm["short"],
            stop_long=wm["stop_long"], stop_short=wm["stop_short"],
        )

    # 11) MACD crossover
    for (fast, slow, sigp), rr in product(((12, 26, 9), (9, 21, 7)), (1.5, 2.0, 3.0)):
        macd_line, signal_line = feat.macd[(fast, slow, sigp)]
        pm = _shift1(macd_line)
        ps = _shift1(signal_line)
        cross_up = (macd_line > signal_line) & (pm <= ps)
        cross_dn = (macd_line < signal_line) & (pm >= ps)
        add(
            name=f"MACD({fast},{slow},{sigp}) | RR{rr}",
            family="MACD",
            params={"fast": fast, "slow": slow, "signal": sigp},
            rr=rr, cutoff=CUTOFF_MIN,
            long_sig=cross_up, short_sig=cross_dn,
            stop_long=c - 1.5 * atr14, stop_short=c + 1.5 * atr14,
            exit_long=cross_dn, exit_short=cross_up,
        )

    # 12) Consecutive same-colour candles
    green = (c > o).astype(int)
    red = (c < o).astype(int)
    for n_cand, rr in product((2, 3, 4), (1.5, 2.0, 2.5)):
        gs = pd.Series(green).rolling(n_cand, min_periods=n_cand).sum().to_numpy() == n_cand
        rs = pd.Series(red).rolling(n_cand, min_periods=n_cand).sum().to_numpy() == n_cand
        add(
            name=f"Consec-{n_cand} candles | RR{rr}",
            family="CONSECUTIVE",
            params={"candles": n_cand},
            rr=rr, cutoff=CUTOFF_MIN,
            long_sig=gs, short_sig=rs,
            stop_long=feat.rollmin[n_cand], stop_short=feat.rollmax[n_cand],
        )

    # 13) ATR channel / Keltner breakout
    for ema_p, mult, rr in product((20, 50), (1.5, 2.0), (1.5, 2.0, 3.0)):
        e = feat.ema[ema_p]
        upper = e + mult * atr14
        lower = e - mult * atr14
        long_sig = (c > upper) & (_shift1(c) <= _shift1(upper))
        short_sig = (c < lower) & (_shift1(c) >= _shift1(lower))
        add(
            name=f"Keltner EMA{ema_p} x{mult} | RR{rr}",
            family="ATR_CHANNEL",
            params={"ema_period": ema_p, "atr_mult": mult},
            rr=rr, cutoff=CUTOFF_MIN,
            long_sig=long_sig, short_sig=short_sig,
            stop_long=lower, stop_short=upper,
        )

    # 14) Bollinger band re-entry / breakout (1m)
    for mode, rr in product(("reentry", "breakout"), (1.5, 2.0)):
        pc = _shift1(c)
        pl = _shift1(feat.bb_lower)
        pu = _shift1(feat.bb_upper)
        if mode == "reentry":
            long_sig = (pc < pl) & (c > feat.bb_lower)
            short_sig = (pc > pu) & (c < feat.bb_upper)
        else:
            long_sig = (pc <= pu) & (c > feat.bb_upper)
            short_sig = (pc >= pl) & (c < feat.bb_lower)
        add(
            name=f"BB-{mode} 20/2 | RR{rr}",
            family="BOLLINGER",
            params={"mode": mode},
            rr=rr, cutoff=CUTOFF_MIN,
            long_sig=long_sig, short_sig=short_sig,
            stop_long=c - 1.5 * atr14, stop_short=c + 1.5 * atr14,
        )

    # 15) Renko 9/21 (day-reset approximation of the bot's Renko engine)
    for (box, rev), rr in product(
        ((10.0, 2), (10.0, 4), (12.5, 2), (12.5, 4), (15.0, 2), (15.0, 4)),
        (1.5, 2.0, 2.5),
    ):
        st = feat.renko[(box, rev)]
        fin = np.isfinite(st["ema21"])
        long_sig = fin & st["green"] & (c > st["ema9"]) & (c > st["ema21"])
        short_sig = fin & (~st["green"]) & (c < st["ema9"]) & (c < st["ema21"])
        add(
            name=f"Renko-Q box{box}/rev{rev} | RR{rr}",
            family="RENKO",
            params={"box": box, "reversal": rev},
            rr=rr, cutoff=CUTOFF_MIN,
            long_sig=long_sig, short_sig=short_sig,
            stop_long=st["prev_low"], stop_short=st["prev_high"],
            exit_long=(c < st["ema9"]) & (c < st["ema21"]),
            exit_short=(c > st["ema9"]) & (c > st["ema21"]),
        )

    # 16) 5-minute EMA crossover
    mtf = feat.mtf
    mc5 = mtf["close"]
    atr5 = mtf["atr14"]
    if len(mc5) > 0:
        for (fast, slow), rr in product(((9, 21), (20, 50)), (1.5, 2.0, 3.0)):
            f = mtf["ema"][fast]
            s = mtf["ema"][slow]
            pf = _shift1(f)
            ps = _shift1(s)
            cu = (f > s) & (pf <= ps)
            cd = (f < s) & (pf >= ps)
            add(
                name=f"5m EMA{fast}/{slow} | RR{rr}",
                family="MTF_EMA_5M",
                params={"fast": fast, "slow": slow},
                rr=rr, cutoff=CUTOFF_MIN,
                long_sig=_map5(mtf, cu, feat.n, False, bool),
                short_sig=_map5(mtf, cd, feat.n, False, bool),
                stop_long=_map5(mtf, mc5 - 1.5 * atr5, feat.n, np.nan, float),
                stop_short=_map5(mtf, mc5 + 1.5 * atr5, feat.n, np.nan, float),
                exit_long=_map5(mtf, cd, feat.n, False, bool),
                exit_short=_map5(mtf, cu, feat.n, False, bool),
            )

        # 17) 5-minute Supertrend flip
        for period, mult, rr in product((7, 10), (2.0, 3.0), (1.5, 2.0, 3.0)):
            direction, line = mtf["supertrend"][(period, mult)]
            prev_dir = _shift1(direction)
            lu = (direction == 1) & (prev_dir == -1)
            sd_ = (direction == -1) & (prev_dir == 1)
            add(
                name=f"5m Supertrend({period},{mult}) | RR{rr}",
                family="MTF_SUPERTREND_5M",
                params={"st_period": period, "st_mult": mult},
                rr=rr, cutoff=CUTOFF_MIN,
                long_sig=_map5(mtf, lu, feat.n, False, bool),
                short_sig=_map5(mtf, sd_, feat.n, False, bool),
                stop_long=_map5(mtf, line, feat.n, np.nan, float),
                stop_short=_map5(mtf, line, feat.n, np.nan, float),
                exit_long=_map5(mtf, direction == -1, feat.n, False, bool),
                exit_short=_map5(mtf, direction == 1, feat.n, False, bool),
            )

        # 18) 5-minute Bollinger re-entry / breakout
        for mode, rr in product(("reentry", "breakout"), (1.5, 2.0, 2.5)):
            pc5 = _shift1(mc5)
            pl5 = _shift1(mtf["bb_lower"])
            pu5 = _shift1(mtf["bb_upper"])
            if mode == "reentry":
                lu = (pc5 < pl5) & (mc5 > mtf["bb_lower"])
                sd_ = (pc5 > pu5) & (mc5 < mtf["bb_upper"])
            else:
                lu = (pc5 <= pu5) & (mc5 > mtf["bb_upper"])
                sd_ = (pc5 >= pl5) & (mc5 < mtf["bb_lower"])
            add(
                name=f"5m BB-{mode} 20/2 | RR{rr}",
                family="MTF_BOLLINGER_5M",
                params={"mode": mode},
                rr=rr, cutoff=CUTOFF_MIN,
                long_sig=_map5(mtf, lu, feat.n, False, bool),
                short_sig=_map5(mtf, sd_, feat.n, False, bool),
                stop_long=_map5(mtf, mc5 - 1.5 * atr5, feat.n, np.nan, float),
                stop_short=_map5(mtf, mc5 + 1.5 * atr5, feat.n, np.nan, float),
            )

    # 19) Previous-day range fraction breakout from previous close
    prev_range_pts = feat.prev_high - feat.prev_low
    for k, rr in product((0.25, 0.5, 1.0), (1.5, 2.0, 2.5)):
        add(
            name=f"PrevRange x{k} breakout | RR{rr}",
            family="PREV_RANGE",
            params={"range_mult": k},
            rr=rr, cutoff=CUTOFF_MIN,
            long_sig=valid_prior & (c > feat.prev_close + k * prev_range_pts),
            short_sig=valid_prior & (c < feat.prev_close - k * prev_range_pts),
            stop_long=feat.prev_close, stop_short=feat.prev_close,
        )

    # 20) EMA20 pullback + EMA200/VWAP trend filter
    for mode, rr in product(("pullback", "cross_vwap"), (1.5, 2.0, 3.0)):
        e20 = feat.ema[20]
        if mode == "pullback":
            lu = (c > feat.ema[50]) & (c > vwap) & (l <= e20) & (c > e20)
            sd_ = (c < feat.ema[50]) & (c < vwap) & (h >= e20) & (c < e20)
        else:
            lu = (_shift1(c) <= _shift1(e20)) & (c > e20) & (c > vwap) & (c > feat.ema[50])
            sd_ = (_shift1(c) >= _shift1(e20)) & (c < e20) & (c < vwap) & (c < feat.ema[50])
        add(
            name=f"EMA20 {mode} + VWAP/EMA50 | RR{rr}",
            family="EMA_VWAP_CONFLUENCE",
            params={"mode": mode},
            rr=rr, cutoff=CUTOFF_MIN,
            long_sig=lu, short_sig=sd_,
            stop_long=feat.rollmin[10], stop_short=feat.rollmax[10],
        )

    # 21) ORB on the bot's scheduled Renko days (Mon/Tue/Thu/Fri, no Wednesday)
    sched = feat.weekday != 2
    for rng, rr, cutoff, vol in product(
        (20, 30, 45), (1.5, 2.0, 2.5, 3.0), (10 * 60 + 15, 11 * 60, CUTOFF_MIN), (False, True)
    ):
        or_high, or_low = feat.orb[rng]
        vf = (feat.vol_ok & sched) if vol else sched
        add(
            name=f"ORB-SCHED-{rng}m | RR{rr} | cut {_fmt(cutoff)} | vol={'Y' if vol else 'N'}",
            family="ORB_SCHED",
            params={"range_min": rng, "cutoff": _fmt(cutoff), "vol_filter": vol},
            rr=rr, cutoff=cutoff,
            long_sig=np.isfinite(or_high) & (c > or_high),
            short_sig=np.isfinite(or_low) & (c < or_low),
            stop_long=or_low, stop_short=or_high,
            vol_filter=vf,
        )

    # 22) ORB with tighter stop at opening-range midpoint
    for rng, rr, cutoff, vol in product(
        (20, 30), (1.5, 2.0, 2.5, 3.0), (10 * 60 + 15, CUTOFF_MIN), (False, True)
    ):
        or_high, or_low = feat.orb[rng]
        mid = (or_high + or_low) / 2.0
        add(
            name=f"ORB-MIDSTOP-{rng}m | RR{rr} | cut {_fmt(cutoff)} | vol={'Y' if vol else 'N'}",
            family="ORB_MIDSTOP",
            params={"range_min": rng, "cutoff": _fmt(cutoff), "vol_filter": vol},
            rr=rr, cutoff=cutoff,
            long_sig=np.isfinite(or_high) & (c > or_high),
            short_sig=np.isfinite(or_low) & (c < or_low),
            stop_long=mid, stop_short=mid,
            vol_filter=feat.vol_ok if vol else None,
        )

    # 23) Classic pivot point breakout (R1 / S1 from previous day, S-R idea)
    pivot_p = (feat.prev_high + feat.prev_low + feat.prev_close) / 3.0
    r1 = 2.0 * pivot_p - feat.prev_low
    s1 = 2.0 * pivot_p - feat.prev_high
    for rr in (1.5, 2.0, 3.0):
        add(
            name=f"Pivot R1/S1 breakout | RR{rr}",
            family="PIVOT_BREAKOUT",
            params={},
            rr=rr, cutoff=CUTOFF_MIN,
            long_sig=valid_prior & (c > r1),
            short_sig=valid_prior & (c < s1),
            stop_long=pivot_p, stop_short=pivot_p,
        )

    # 24) Bollinger band squeeze breakout (low volatility -> expansion)
    width_pct = (feat.bb_upper - feat.bb_lower) / feat.bb_mid * 100.0
    prev_width = _shift1(width_pct)
    for squeeze_pct, rr in product((0.15, 0.25, 0.35), (1.5, 2.0, 3.0)):
        squeezed = prev_width < squeeze_pct
        add(
            name=f"BB squeeze <{squeeze_pct}% breakout | RR{rr}",
            family="BB_SQUEEZE",
            params={"squeeze_width_pct": squeeze_pct},
            rr=rr, cutoff=CUTOFF_MIN,
            long_sig=squeezed & (c > feat.bb_upper) & (_shift1(c) <= _shift1(feat.bb_upper)),
            short_sig=squeezed & (c < feat.bb_lower) & (_shift1(c) >= _shift1(feat.bb_lower)),
            stop_long=c - 1.5 * atr14, stop_short=c + 1.5 * atr14,
        )

    # 25) Bollinger puncture + return inside + Stochastic extreme/divergence
    # (from "Trading Options Intraday" - Bharat Jhunjhunwala)
    prev_c_bb = _shift1(c)
    prev_upper = _shift1(feat.bb_upper)
    prev_lower = _shift1(feat.bb_lower)
    for sp, (ob, os_), rr, use_div in product(
        (9, 14), ((80, 20), (75, 25)), (1.5, 2.0, 2.5), (False, True)
    ):
        k_val = feat.stoch[sp]
        back_from_upper = (prev_c_bb > prev_upper) & (c <= feat.bb_upper)
        back_from_lower = (prev_c_bb < prev_lower) & (c >= feat.bb_lower)
        long_sig = back_from_lower & (k_val < os_)
        short_sig = back_from_upper & (k_val > ob)
        if use_div:
            k10 = pd.Series(k_val).shift(10).to_numpy()
            bear_div = (h >= feat.rollmax[10]) & (k_val < k10)
            bull_div = (l <= feat.rollmin[10]) & (k_val > k10)
            short_sig = short_sig & bear_div
            long_sig = long_sig & bull_div
        add(
            name=f"BB-Stoch reversal {sp} | {os_}/{ob_} | RR{rr} | div={'Y' if use_div else 'N'}",
            family="BB_STOCH_REVERSAL",
            params={"stoch_period": sp, "oversold": os_, "overbought": ob_, "divergence": use_div},
            rr=rr, cutoff=CUTOFF_MIN,
            long_sig=long_sig, short_sig=short_sig,
            stop_long=c - 1.5 * atr14, stop_short=c + 1.5 * atr14,
        )

    return setups
