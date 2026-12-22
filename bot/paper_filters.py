"""PAPER-only pre-trade filters. LIVE mode always bypasses all filters.

PF filter (enabled by default in PAPER):
- Skip fresh entries if previous day range >= PAPER_PREV_DAY_RANGE_MAX_PCT (default 1.5%).
- Skip fresh entries if 14-day ATR >= PAPER_ATR14_MAX_PCT (default 1.6%).
- No fresh entry at/after PAPER_LAST_ENTRY_TIME (default 09:45).

Option-chain OI filter (optional, disabled by default in PAPER):
- Uses Dhan option chain PCR, max pain, and OI support/resistance.
- CE/LONG requires PCR >= min, spot >= max pain, and room below OI resistance.
- PE/SHORT requires PCR <= max, spot <= max pain, and room above OI support.
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import date, time as dt_time

import pandas as pd

DAILY_COLS = ["date", "open", "high", "low", "close"]


@dataclass(frozen=True)
class PaperPFFilterState:
    active: bool
    allowed: bool
    reason: str
    prev_day_range_pct: float | None = None
    atr14_pct: float | None = None


@dataclass(frozen=True)
class OptionChainMetrics:
    spot: float
    pcr: float
    max_pain: float
    oi_support: float
    oi_resistance: float
    expiry: str = ""


@dataclass(frozen=True)
class PaperOIFilterState:
    active: bool
    allowed: bool
    reason: str
    metrics: OptionChainMetrics | None = None


def is_active(cfg) -> bool:
    """True only in PAPER mode with the PF filter enabled."""
    return (not bool(cfg.live_trading)) and bool(cfg.paper_pf_filter_enabled)


def parse_skip_trading_days(raw: str) -> set[int]:
    """Parse a comma list of weekday ints (0=Monday). Invalid entries ignored."""
    out: set[int] = set()
    for part in str(raw or "").split(","):
        part = part.strip()
        if not part:
            continue
        try:
            d = int(part)
        except (TypeError, ValueError):
            continue
        if 0 <= d <= 6:
            out.add(d)
    return out


def is_oi_filter_active(cfg) -> bool:
    """True only in PAPER mode with the optional option-chain filter enabled."""
    return (not bool(cfg.live_trading)) and bool(cfg.paper_oi_filter_enabled)


def effective_last_entry_time(cfg, strategy_mode=None) -> dt_time:
    """PAPER PF filter tightens the entry cutoff; LIVE keeps its normal cutoff.

    An explicit ORB strategy mode keeps the normal ``cfg.last_entry_time``
    cutoff (default 13:30) instead of the tight PAPER cutoff (default 09:45).
    """
    if strategy_mode is not None and str(strategy_mode).strip().upper() in (
        "ORB",
        "ORB_SCHED",
        "ORB-SCHED",
        "ORBSCHED",
    ):
        return cfg.last_entry_time
    if is_active(cfg):
        return min(cfg.last_entry_time, cfg.paper_last_entry_time)
    return cfg.last_entry_time


def _normalize_daily(daily: pd.DataFrame | None, today: date) -> pd.DataFrame:
    if daily is None or not isinstance(daily, pd.DataFrame) or daily.empty:
        return pd.DataFrame(columns=DAILY_COLS)
    df = daily.copy()
    if "date" not in df.columns:
        if "timestamp" not in df.columns:
            return pd.DataFrame(columns=DAILY_COLS)
        df["timestamp"] = pd.to_datetime(df["timestamp"], errors="coerce")
        df = df.dropna(subset=["timestamp"])
        df["date"] = df["timestamp"].dt.date
    for col in ("high", "low", "close"):
        if col not in df.columns:
            return pd.DataFrame(columns=DAILY_COLS)
        df[col] = pd.to_numeric(df[col], errors="coerce")
    df = df.dropna(subset=["date", "high", "low", "close"])
    if df.empty:
        return pd.DataFrame(columns=DAILY_COLS)
    df = df[df["date"].apply(lambda d: hasattr(d, "weekday") and d.weekday() < 5)]
    df = df[df["date"] < today]
    if df.empty:
        return pd.DataFrame(columns=DAILY_COLS)
    return df.sort_values("date").drop_duplicates("date", keep="last").reset_index(drop=True)


def compute_prior_day_metrics(daily: pd.DataFrame | None, today: date) -> tuple[float | None, float | None]:
    """Return (previous-day range %, ATR14 %) from completed days before today.

    prev range % = (prev high - prev low) / prev close * 100
    ATR14 % = mean(true range of last 14 completed days) / prev close * 100
    Returns (None, None) when fewer than 15 completed history days exist.
    """
    df = _normalize_daily(daily, today)
    if len(df) < 15:
        return None, None
    tail = df.iloc[-15:].reset_index(drop=True)
    prev_close = float(tail.iloc[-1]["close"])
    if prev_close <= 0:
        return None, None
    prev_range_pct = (float(tail.iloc[-1]["high"]) - float(tail.iloc[-1]["low"])) / prev_close * 100.0
    trs: list[float] = []
    for i in range(1, 15):
        high = float(tail.iloc[i]["high"])
        low = float(tail.iloc[i]["low"])
        pc = float(tail.iloc[i - 1]["close"])
        trs.append(max(high - low, abs(high - pc), abs(low - pc)))
    atr14_pct = (sum(trs) / len(trs)) / prev_close * 100.0
    return round(prev_range_pct, 4), round(atr14_pct, 4)


def evaluate_paper_pf_filter(cfg, daily: pd.DataFrame | None, today: date) -> PaperPFFilterState:
    """Evaluate the PAPER-only PF filter for today's fresh entries."""
    if not is_active(cfg):
        return PaperPFFilterState(False, True, "filter inactive (LIVE mode or disabled)")
    prev_range, atr14 = compute_prior_day_metrics(daily, today)
    if prev_range is None or atr14 is None:
        return PaperPFFilterState(True, False, "insufficient completed prior-day history (need 15 trading days)")

    violations: list[str] = []
    max_range = float(cfg.paper_prev_day_range_max_pct or 0.0)
    max_atr = float(cfg.paper_atr14_max_pct or 0.0)
    if max_range > 0 and prev_range >= max_range:
        violations.append(f"prev day range {prev_range:.2f}% >= {max_range:g}%")
    if max_atr > 0 and atr14 >= max_atr:
        violations.append(f"ATR14 {atr14:.2f}% >= {max_atr:g}%")
    if violations:
        return PaperPFFilterState(True, False, "; ".join(violations), prev_range, atr14)
    return PaperPFFilterState(True, True, f"prev day range {prev_range:.2f}%, ATR14 {atr14:.2f}%", prev_range, atr14)


def prepare_gap_filter(client, cfg, today: date) -> tuple[bool, str, float]:
    """Return (blocked, reason, prev_close) for the opening-gap filter.

    Inactive when disabled. Fetches prior daily data; if fetch fails, entries
    are blocked (fail closed) when enabled.
    """
    if not bool(getattr(cfg, "gap_filter_enabled", False)):
        return False, "gap filter inactive", 0.0
    max_pct = float(getattr(cfg, "gap_max_pct", 0.0) or 0.0)
    if max_pct <= 0:
        return False, "gap filter disabled (threshold 0)", 0.0
    try:
        daily = client.fetch_nifty_daily_ohlc(days=10)
    except Exception as exc:
        return True, f"prior-day data unavailable ({exc})", 0.0
    df = _normalize_daily(daily, today)
    if df.empty:
        return True, "insufficient prior-day history for gap filter", 0.0
    prev_close = float(df.iloc[-1]["close"])
    if prev_close <= 0:
        return True, "invalid previous close for gap filter", 0.0
    return False, f"prev close {prev_close:.2f}", prev_close


def wick_ratio_ok(ohlc_1m, direction: str, max_pct: float) -> bool:
    """Return True if the last bar's wick ratio is within max_pct (0 disables)."""
    if max_pct is None or float(max_pct) <= 0:
        return True
    if ohlc_1m is None:
        return True
    try:
        import pandas as pd
        df = ohlc_1m
        if not isinstance(df, pd.DataFrame) or df.empty:
            return True
        last = df.iloc[-1]
        high = float(last["high"])
        low = float(last["low"])
        close = float(last["close"])
    except (KeyError, TypeError, ValueError):
        return True
    rng = high - low
    if rng <= 0:
        return True
    if str(direction).upper() == "LONG":
        ratio = (high - close) / rng
    else:
        ratio = (close - low) / rng
    return bool(ratio <= float(max_pct))


def consolidation_ok(ohlc_1m, bars: int, min_range_pct: float) -> bool:
    """Return True if recent bars show enough range (not consolidating)."""
    if min_range_pct is None or float(min_range_pct) <= 0:
        return True
    if ohlc_1m is None:
        return True
    try:
        import pandas as pd
        df = ohlc_1m
        if not isinstance(df, pd.DataFrame) or df.empty:
            return True
        n = max(1, int(bars or 1))
        tail = df.tail(n)
        hi = float(tail["high"].max())
        lo = float(tail["low"].min())
        last_close = float(tail.iloc[-1]["close"])
    except (KeyError, TypeError, ValueError):
        return True
    if last_close <= 0:
        return True
    rng_pct = (hi - lo) / last_close * 100.0
    return bool(rng_pct >= float(min_range_pct))


def compute_pivot(prev_high: float, prev_low: float, prev_close: float) -> float:
    """Classic daily pivot from previous day HLC."""
    try:
        h, l, c = float(prev_high), float(prev_low), float(prev_close)
    except (TypeError, ValueError):
        return 0.0
    if h <= 0 or l <= 0 or c <= 0:
        return 0.0
    return (h + l + c) / 3.0


def near_pivot(spot: float, pivot: float, proximity_pct: float) -> bool:
    """Return True if spot is within proximity_pct of pivot."""
    if proximity_pct is None or float(proximity_pct) <= 0:
        return False
    try:
        s, p = float(spot), float(pivot)
    except (TypeError, ValueError):
        return False
    if s <= 0 or p <= 0:
        return False
    return abs(s - p) / s * 100.0 <= float(proximity_pct)


def prepare_pivot_level(client, today: date) -> float:
    """Return classic pivot from the last completed trading day (0.0 on failure)."""
    try:
        daily = client.fetch_nifty_daily_ohlc(days=5)
    except Exception:
        return 0.0
    df = _normalize_daily(daily, today)
    if df.empty:
        return 0.0
    last = df.iloc[-1]
    return compute_pivot(float(last["high"]), float(last["low"]), float(last["close"]))


def mtf_trend_ok(ohlc_1m, direction: str) -> bool:
    """Return True if the 5m trend agrees with direction (EMA9 vs EMA21).

    Returns True when there is not enough data to decide (fail open).
    """
    if ohlc_1m is None:
        return True
    try:
        import pandas as pd
        df = ohlc_1m
        if not isinstance(df, pd.DataFrame) or df.empty or "timestamp" not in df.columns:
            return True
        work = df.copy()
        work["timestamp"] = pd.to_datetime(work["timestamp"], errors="coerce")
        work = work.dropna(subset=["timestamp", "close"])
        if work.empty:
            return True
        work = work.set_index("timestamp").sort_index()
        bars5 = work.resample("5min", label="right", closed="right").agg(
            {"open": "first", "high": "max", "low": "min", "close": "last"}
        ).dropna(subset=["close"])
        if len(bars5) < 22:
            return True
        close = bars5["close"]
        ema9 = close.ewm(span=9, adjust=False).mean()
        ema21 = close.ewm(span=21, adjust=False).mean()
        last_close = float(close.iloc[-1])
        last_ema9 = float(ema9.iloc[-1])
        last_ema21 = float(ema21.iloc[-1])
    except Exception:
        return True
    d = str(direction).upper()
    if d == "LONG":
        return bool(last_ema9 > last_ema21 and last_close > last_ema9)
    if d == "SHORT":
        return bool(last_ema9 < last_ema21 and last_close < last_ema9)
    return True


def gap_blocked_now(ohlc_1m, today: date, prev_close: float, max_pct: float) -> tuple[bool, str]:
    """Evaluate the opening gap from the first bar of today. Returns (blocked, reason)."""
    if max_pct is None or float(max_pct) <= 0 or prev_close is None or float(prev_close) <= 0:
        return False, "gap filter inactive"
    if ohlc_1m is None:
        return False, "no ohlc"
    try:
        import pandas as pd
        df = ohlc_1m
        if not isinstance(df, pd.DataFrame) or df.empty:
            return False, "no ohlc"
        work = df.copy()
        work["_ts"] = pd.to_datetime(work["timestamp"], errors="coerce")
        today_bars = work[work["_ts"].dt.date == today]
        if today_bars.empty:
            return False, "no today bars"
        today_open = float(today_bars.iloc[0]["open"])
    except Exception as exc:
        return True, f"gap eval failed ({exc})"
    gap_pct = abs(today_open - float(prev_close)) / float(prev_close) * 100.0
    if gap_pct > float(max_pct):
        return True, f"opening gap {gap_pct:.2f}% > {float(max_pct):.2f}% (open {today_open:.2f} vs prev close {float(prev_close):.2f})"
    return False, f"opening gap {gap_pct:.2f}% <= {float(max_pct):.2f}%"


def prepare_paper_pf_filter(client, cfg, today: date) -> PaperPFFilterState:
    """Fetch prior daily data and build today's PF filter state.

    Inactive modes make no API call. If active but fetch fails, entries are
    blocked (fail closed).
    """
    if not is_active(cfg):
        return PaperPFFilterState(False, True, "filter inactive (LIVE mode or disabled)")
    try:
        daily = client.fetch_nifty_daily_ohlc(days=60)
    except Exception as exc:
        return PaperPFFilterState(True, False, f"prior-day data unavailable ({exc})")
    return evaluate_paper_pf_filter(cfg, daily, today)


def compute_option_chain_metrics(chain_response: dict, expiry: str = "") -> OptionChainMetrics:
    """Compute PCR, max pain, and OI support/resistance from a Dhan option chain."""
    if not isinstance(chain_response, dict):
        raise ValueError("invalid option chain response")
    data = chain_response.get("data")
    if isinstance(data, dict) and isinstance(data.get("data"), dict):
        data = data.get("data")
    if not isinstance(data, dict):
        raise ValueError("option chain response missing data")
    try:
        spot = float(data.get("last_price") or 0.0)
    except (TypeError, ValueError):
        spot = 0.0
    if spot <= 0:
        raise ValueError("option chain missing underlying price")
    oc = data.get("oc")
    if not isinstance(oc, dict) or not oc:
        raise ValueError("option chain has no strikes")

    strikes: list[float] = []
    call_oi: dict[float, float] = {}
    put_oi: dict[float, float] = {}
    for key, row in oc.items():
        if not isinstance(row, dict):
            continue
        try:
            strike = float(key)
        except (TypeError, ValueError):
            continue
        ce = row.get("ce") if isinstance(row.get("ce"), dict) else {}
        pe = row.get("pe") if isinstance(row.get("pe"), dict) else {}
        try:
            c_oi = max(0.0, float(ce.get("oi") or 0.0))
            p_oi = max(0.0, float(pe.get("oi") or 0.0))
        except (TypeError, ValueError):
            c_oi = p_oi = 0.0
        strikes.append(strike)
        call_oi[strike] = c_oi
        put_oi[strike] = p_oi
    if not strikes:
        raise ValueError("option chain has no valid strikes")
    total_call = sum(call_oi.values())
    total_put = sum(put_oi.values())
    if total_call <= 0 or total_put <= 0:
        raise ValueError("option chain has zero call/put OI")

    pcr = total_put / total_call
    best_strike = 0.0
    best_loss: float | None = None
    for cand in sorted(strikes):
        loss = 0.0
        for strike in strikes:
            if strike < cand:
                loss += call_oi[strike] * (cand - strike)
            elif strike > cand:
                loss += put_oi[strike] * (strike - cand)
        if best_loss is None or loss < best_loss:
            best_loss = loss
            best_strike = cand

    support_strikes = [k for k in strikes if k <= spot and put_oi[k] > 0]
    resistance_strikes = [k for k in strikes if k >= spot and call_oi[k] > 0]
    oi_support = max(support_strikes, key=lambda k: put_oi[k]) if support_strikes else 0.0
    oi_resistance = max(resistance_strikes, key=lambda k: call_oi[k]) if resistance_strikes else 0.0
    return OptionChainMetrics(
        spot=round(spot, 2),
        pcr=round(pcr, 4),
        max_pain=best_strike,
        oi_support=oi_support,
        oi_resistance=oi_resistance,
        expiry=expiry,
    )


def evaluate_paper_oi_filter(
    cfg, direction: str, metrics: OptionChainMetrics | None, error: str = ""
) -> PaperOIFilterState:
    """Evaluate the optional PAPER-only option-chain filter for a fresh entry."""
    if not is_oi_filter_active(cfg):
        return PaperOIFilterState(False, True, "OI filter inactive (LIVE mode or disabled)")
    if metrics is None:
        reason = f"option chain unavailable ({error})" if error else "option chain unavailable"
        return PaperOIFilterState(True, False, reason)

    long_side = str(direction).upper() in ("LONG", "CE", "ENTER_LONG")
    pcr_min = float(cfg.paper_oi_pcr_min or 0.0)
    pcr_max = float(cfg.paper_oi_pcr_max or 0.0)
    near_pct = max(0.0, float(cfg.paper_oi_near_pct or 0.0))
    violations: list[str] = []

    if long_side:
        if pcr_min > 0 and metrics.pcr < pcr_min:
            violations.append(f"PCR {metrics.pcr:.2f} < {pcr_min:g}")
        if metrics.max_pain > 0 and metrics.spot < metrics.max_pain:
            violations.append(f"spot {metrics.spot:.0f} below max pain {metrics.max_pain:.0f}")
        if metrics.oi_resistance > 0 and metrics.spot >= metrics.oi_resistance * (1.0 - near_pct / 100.0):
            violations.append(f"spot {metrics.spot:.0f} near OI resistance {metrics.oi_resistance:.0f}")
    else:
        if pcr_max > 0 and metrics.pcr > pcr_max:
            violations.append(f"PCR {metrics.pcr:.2f} > {pcr_max:g}")
        if metrics.max_pain > 0 and metrics.spot > metrics.max_pain:
            violations.append(f"spot {metrics.spot:.0f} above max pain {metrics.max_pain:.0f}")
        if metrics.oi_support > 0 and metrics.spot <= metrics.oi_support * (1.0 + near_pct / 100.0):
            violations.append(f"spot {metrics.spot:.0f} near OI support {metrics.oi_support:.0f}")

    reason = (
        "; ".join(violations)
        if violations
        else (
            f"PCR {metrics.pcr:.2f}, max pain {metrics.max_pain:.0f}, "
            f"support {metrics.oi_support:.0f}, resistance {metrics.oi_resistance:.0f}"
        )
    )
    return PaperOIFilterState(True, not violations, reason, metrics)
