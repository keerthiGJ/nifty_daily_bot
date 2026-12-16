"""Statistical validation for the Renko Q-Renko reversal ratio.

Runs the Renko 9/21 strategy (bot rules) on the stored 1-minute NIFTY history
with a spot-option proxy, then reports:
  - per-trade mean / std / t-stat  (t > 2 normal bar, t > 3 for multi-variant tests)
  - in-sample vs out-of-sample (holdout) split
  - Monte Carlo bootstrap of trades: final PnL percentiles and worst drawdown

Usage (from project root):
    python scripts/validate_renko.py
Outputs:
    results/renko_validation.csv
    results/renko_validation.txt
"""
from __future__ import annotations

import sys as _sys
from pathlib import Path as _Path

_ROOT = _Path(__file__).resolve().parent.parent
if str(_ROOT) not in _sys.path:
    _sys.path.insert(0, str(_ROOT))
_DATA = _ROOT / "data"
_RESULTS = _ROOT / "results"

import numpy as np
import pandas as pd

BOX = 12.5
LOT_SIZE = 65
DELTA = 0.5
FEE = 120.0
MAX_LOSS = 3500.0
RR_THRESHOLD = 1.5
HOLDOUT_START = pd.Timestamp("2025-01-01")
N_BOOTSTRAP = 10_000
RANDOM_SEED = 42


class Ema:
    def __init__(self, period: int) -> None:
        self.period = period
        self.count = 0
        self.seed_sum = 0.0
        self.value = float("nan")
        self.alpha = 2.0 / (period + 1.0)

    def add(self, price: float) -> None:
        self.count += 1
        if self.count < self.period:
            self.seed_sum += price
        elif self.count == self.period:
            self.seed_sum += price
            self.value = self.seed_sum / self.period
        else:
            self.value = self.alpha * price + (1 - self.alpha) * self.value

    @property
    def ready(self) -> bool:
        return self.count >= self.period


def simulate(df: pd.DataFrame, ratio: int, one_trade_per_day: bool = True, anchor: str = "first_close") -> pd.DataFrame:
    """Return a DataFrame of closed trades (date, pnl) for Renko-only days."""
    trades: list[dict] = []
    last_open = None
    last_close = None
    last_green = True
    ema9 = Ema(9)
    ema21 = Ema(21)

    for day, day_df in df.groupby("date", sort=True):
        wd = day.weekday()
        if wd >= 5 or wd == 2:  # Renko only on Mon/Tue/Thu/Fri
            continue

        ce_pb9 = ce_pb21 = pe_pb9 = pe_pb21 = False
        prev_dir = ""
        pos = None
        day_done = False

        closes = day_df["close"].to_numpy(dtype=float)
        times = day_df["time"].to_numpy()

        def close_pos(exit_price: float, exit_time, reason: str) -> None:
            nonlocal pos, prev_dir, day_done
            pts = (exit_price - pos["entry"]) if pos["dir"] == "LONG" else (pos["entry"] - exit_price)
            pnl = round(pts * DELTA * LOT_SIZE - FEE, 2)
            trades.append({"date": day, "exit_time": str(exit_time), "dir": pos["dir"], "pnl": pnl, "reason": reason})
            prev_dir = pos["dir"]
            pos = None
            if one_trade_per_day:
                day_done = True

        for i in range(len(closes)):
            c = float(closes[i])
            t = times[i]

            if t >= pd.Timestamp("15:15").time():
                if pos is not None:
                    close_pos(c, day_df["timestamp"].iloc[i], "EOD")
                break

            if last_close is None:
                base = c
                if anchor == "grid":
                    base = round(c / BOX) * BOX
                last_open = last_close = base
                last_green = True
                continue

            if pos is not None:
                pts = (c - pos["entry"]) if pos["dir"] == "LONG" else (pos["entry"] - c)
                if pts * DELTA * LOT_SIZE <= -MAX_LOSS:
                    close_pos(c, day_df["timestamp"].iloc[i], "MAX_LOSS")
                    continue

            if last_green:
                up_trig = last_close + BOX
                down_trig = last_close - ratio * BOX
            else:
                up_trig = last_close + ratio * BOX
                down_trig = last_close - BOX

            while True:
                old_low = min(last_open, last_close)
                old_high = max(last_open, last_close)
                if c >= up_trig:
                    if last_green:
                        b_open, b_close = last_close, last_close + BOX
                    else:
                        b_open, b_close = last_close + (ratio - 1) * BOX, last_close + ratio * BOX
                    green = True
                elif c <= down_trig:
                    if not last_green:
                        b_open, b_close = last_close, last_close - BOX
                    else:
                        b_open, b_close = last_close - (ratio - 1) * BOX, last_close - ratio * BOX
                    green = False
                else:
                    break

                last_open, last_close, last_green = b_open, b_close, green
                bc = b_close
                ema9.add(bc)
                ema21.add(bc)

                if t >= pd.Timestamp("09:20").time() and ema9.ready and ema21.ready:
                    e9, e21 = ema9.value, ema21.value
                    if pos is not None:
                        risk = (pos["entry"] - pos["stop"]) if pos["dir"] == "LONG" else (pos["stop"] - pos["entry"])
                        if risk > 0:
                            rr = ((bc - pos["entry"]) / risk) if pos["dir"] == "LONG" else ((pos["entry"] - bc) / risk)
                            if rr >= RR_THRESHOLD:
                                pos["rr_armed"] = True
                        exit_now = False
                        if pos["dir"] == "LONG":
                            exit_now = bc <= pos["stop"] or (bc < e9 and bc < e21) or (pos["rr_armed"] and not green)
                        else:
                            exit_now = bc >= pos["stop"] or (bc > e9 and bc > e21) or (pos["rr_armed"] and green)
                        if exit_now and not day_done:
                            close_pos(c, day_df["timestamp"].iloc[i], "SIGNAL_EXIT")
                    else:
                        if bc < e9:
                            ce_pb9 = True
                        if bc < e21:
                            ce_pb21 = True
                        if bc > e9:
                            pe_pb9 = True
                        if bc > e21:
                            pe_pb21 = True

                        ce_fresh = green and bc > e9 and bc > e21
                        pe_fresh = (not green) and bc < e9 and bc < e21
                        long_re = (ce_pb9 and green and bc > e9) or (ce_pb21 and green and bc > e21)
                        short_re = (pe_pb9 and (not green) and bc < e9) or (pe_pb21 and (not green) and bc < e21)
                        allow_long_re = long_re and prev_dir in ("", "LONG")
                        allow_short_re = short_re and prev_dir in ("", "SHORT")

                        in_no_trade = pd.Timestamp("12:00").time() <= t < pd.Timestamp("13:00").time()
                        if not day_done and not in_no_trade:
                            if (ce_fresh or allow_long_re) and old_low < bc:
                                pos = {"dir": "LONG", "entry": c, "stop": old_low, "rr_armed": False}
                                ce_pb9 = ce_pb21 = False
                            elif (pe_fresh or allow_short_re) and old_high > bc:
                                pos = {"dir": "SHORT", "entry": c, "stop": old_high, "rr_armed": False}
                                pe_pb9 = pe_pb21 = False

                if last_green:
                    up_trig = last_close + BOX
                    down_trig = last_close - ratio * BOX
                else:
                    up_trig = last_close + ratio * BOX
                    down_trig = last_close - BOX

        if pos is not None:
            close_pos(float(closes[-1]), day_df["timestamp"].iloc[-1], "FINAL")

    return pd.DataFrame(trades, columns=["date", "exit_time", "dir", "pnl", "reason"])


def trade_stats(pnls: np.ndarray) -> dict:
    n = len(pnls)
    if n == 0:
        return {"trades": 0, "win%": 0.0, "net_pnl": 0.0, "mean": 0.0, "std": 0.0, "t_stat": 0.0, "max_dd": 0.0}
    mean = float(pnls.mean())
    std = float(pnls.std(ddof=1)) if n > 1 else 0.0
    t_stat = mean / (std / np.sqrt(n)) if std > 0 and n > 1 else 0.0
    cum = np.cumsum(pnls)
    peak = np.maximum.accumulate(np.concatenate([[0.0], cum]))
    dd = float((np.concatenate([[0.0], cum]) - peak).min())
    return {
        "trades": n,
        "win%": round(100.0 * float((pnls > 0).mean()), 1),
        "net_pnl": round(float(pnls.sum()), 2),
        "mean": round(mean, 2),
        "std": round(std, 2),
        "t_stat": round(float(t_stat), 2),
        "max_dd": round(dd, 2),
    }


def monte_carlo(pnls: np.ndarray, n_boot: int = N_BOOTSTRAP) -> dict:
    if len(pnls) == 0:
        return {}
    rng = np.random.default_rng(RANDOM_SEED)
    n = len(pnls)
    idx = rng.integers(0, n, size=(n_boot, n))
    samples = pnls[idx]
    finals = samples.sum(axis=1)
    cum = np.cumsum(samples, axis=1)
    peaks = np.maximum.accumulate(np.concatenate([np.zeros((n_boot, 1)), cum], axis=1), axis=1)
    dds = (np.concatenate([np.zeros((n_boot, 1)), cum], axis=1) - peaks).min(axis=1)
    pct = lambda a, q: round(float(np.percentile(a, q)), 2)
    return {
        "final_5%": pct(finals, 5),
        "final_25%": pct(finals, 25),
        "final_50%": pct(finals, 50),
        "final_75%": pct(finals, 75),
        "final_95%": pct(finals, 95),
        "prob_profit": round(float((finals > 0).mean()) * 100.0, 1),
        "worst_dd_median": pct(dds, 50),
        "worst_dd_95%": pct(dds, 95),
    }


def main() -> None:
    path = _DATA / "nifty_1m_history.csv"
    raw = pd.read_csv(path, parse_dates=["timestamp"])
    t = raw["timestamp"].dt.time
    clean = raw[(t >= pd.Timestamp("09:15").time()) & (t <= pd.Timestamp("15:29").time())].copy()
    clean = clean.sort_values("timestamp").drop_duplicates("timestamp").reset_index(drop=True)
    clean["date"] = clean["timestamp"].dt.date
    clean["time"] = clean["timestamp"].dt.time

    rows: list[dict] = []
    yearly_rows: list[dict] = []
    lines: list[str] = []
    lines.append("Renko validation | box=12.5 | EMA 9/21 | RR 1.5 | proxy: delta 0.5, fee Rs.120, max loss Rs.3500")
    lines.append(f"Data: {clean['timestamp'].min()} .. {clean['timestamp'].max()} | bars={len(clean)}")
    lines.append(f"Holdout (out-of-sample) starts: {HOLDOUT_START.date()}")
    lines.append("NOTE: tested ratios 2, 3, 4 -> use t > 3 as the bar (multiple-testing correction).")
    lines.append("")

    for ratio in (2, 4):
        trades = simulate(clean, ratio)
        if trades.empty:
            continue
        dates = pd.to_datetime(trades["date"].astype(str))
        for label, mask in (
            ("FULL", pd.Series(True, index=trades.index)),
            ("IN_SAMPLE", dates < HOLDOUT_START),
            ("HOLDOUT", dates >= HOLDOUT_START),
        ):
            pnls = trades.loc[mask, "pnl"].to_numpy(dtype=float)
            st = trade_stats(pnls)
            rows.append({"ratio": ratio, "period": label, **st})
            lines.append(f"ratio 1:{ratio} | {label:9s} | " + " | ".join(f"{k}={v}" for k, v in st.items()))
            if label == "FULL" and st["trades"] > 0:
                mc = monte_carlo(pnls)
                lines.append(
                    "  MonteCarlo (10k resamples): "
                    + " | ".join(f"{k}={v}" for k, v in mc.items())
                )
        # Walk-forward stability: one row per calendar year.
        years = pd.to_datetime(trades["date"].astype(str)).dt.year
        lines.append(f"ratio 1:{ratio} | YEARLY (walk-forward stability)")
        for year in sorted(years.unique()):
            pnls_y = trades.loc[years == year, "pnl"].to_numpy(dtype=float)
            st_y = trade_stats(pnls_y)
            yearly_rows.append({"ratio": ratio, "year": int(year), **st_y})
            lines.append(f"  YEAR {year} | " + " | ".join(f"{k}={v}" for k, v in st_y.items()))
        lines.append("")

    # Grid anchor comparison for ratio 1:4.
    lines.append("Anchor test (ratio 1:4, FULL):")
    for anchor in ("first_close", "grid"):
        trades_a = simulate(clean, 4, anchor=anchor)
        if trades_a.empty:
            continue
        st_a = trade_stats(trades_a["pnl"].to_numpy(dtype=float))
        rows.append({"ratio": 4, "period": f"ANCHOR_{anchor}", **st_a})
        lines.append(f"ratio 1:4 | ANCHOR_{anchor} | " + " | ".join(f"{k}={v}" for k, v in st_a.items()))
    lines.append("")
    lines.append("Sizing rule: t-stat < 3 on full/holdout -> keep 1 lot; do not increase size.")

    out_csv = _RESULTS / "renko_validation.csv"
    pd.DataFrame(rows).to_csv(out_csv, index=False)
    yearly_csv = _RESULTS / "renko_validation_yearly.csv"
    pd.DataFrame(yearly_rows).to_csv(yearly_csv, index=False)
    out_txt = _RESULTS / "renko_validation.txt"
    out_txt.write_text("\n".join(lines), encoding="utf-8")
    print("\n".join(lines))
    print(f"\nSaved: {out_csv}, {yearly_csv} and {out_txt}")


if __name__ == "__main__":
    main()
