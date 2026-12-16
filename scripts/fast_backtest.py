from __future__ import annotations

import sys as _sys
from pathlib import Path as _Path
_ROOT = _Path(__file__).resolve().parent.parent
if str(_ROOT) not in _sys.path:
    _sys.path.insert(0, str(_ROOT))
_DATA = _ROOT / "data"
_RESULTS = _ROOT / "results"

import logging
import time
from datetime import datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

import numpy as np
import pandas as pd

from bot.config import BotConfig
from bot.renko import RenkoConfig, RenkoSignalState, build_renko_bricks, evaluate_renko_entry, evaluate_renko_exit
from bot.strategies import BollingerBandsEngine

IST = ZoneInfo("Asia/Kolkata")
logging.basicConfig(level=logging.INFO, format="%(asctime)s | %(levelname)s | %(message)s")
log = logging.getLogger("fast_backtest")


def sim_fast(
    ohlc: pd.DataFrame,
    label: str,
    start_dt: datetime,
    end_dt: datetime,
    cfg: BotConfig,
    lot_size: int = 65,
    delta: float = 0.5,
    fee: float = 120.0,
    renko_rr_threshold: float = 1.5,
) -> dict:
    warmup = start_dt - timedelta(days=5)
    df = ohlc[(ohlc["timestamp"] >= warmup) & (ohlc["timestamp"] <= end_dt)].copy().reset_index(drop=True)
    if df.empty:
        return {"Window": label, "Trades": 0, "Win%": 0.0, "Net_PnL_Rs": 0.0, "Max_DD_Rs": 0.0}

    df["date"] = df["timestamp"].dt.date
    df["time"] = df["timestamp"].dt.time
    days = sorted(d for d in df["date"].unique() if start_dt.date() <= d <= end_dt.date())

    bb_engine = BollingerBandsEngine(period=cfg.bb_period, std_dev=cfg.bb_std, stop_loss_pct=cfg.bb_stop_loss_pct)
    renko_cfg = RenkoConfig(box_size=cfg.renko_box_size)

    pnls: list[float] = []
    for day in days:
        wd = day.weekday()
        if wd >= 5:
            continue
        strat = "BollingerBands" if wd == 2 else "Renko"
        lots = cfg.bollinger_lots if strat == "BollingerBands" else cfg.renko_lots
        max_loss = cfg.bollinger_max_loss if strat == "BollingerBands" else cfg.renko_max_loss
        qty = lots * lot_size

        idxs = np.where(df["date"] == day)[0]
        if len(idxs) == 0:
            continue

        is_open = False
        direction = ""
        entry_spot = stop_spot = target_spot = 0.0
        rr_armed = False
        done = False
        signal_state = RenkoSignalState()

        for idx in idxs:
            cur_t = df.at[idx, "time"]
            cur_close = float(df.at[idx, "close"])

            if cur_t >= cfg.square_off_time:
                if is_open:
                    pts = (cur_close - entry_spot) if direction == "LONG" else (entry_spot - cur_close)
                    pnls.append(round(pts * delta * qty - fee, 2))
                    is_open = False
                break

            if cur_t < cfg.trading_start or done:
                continue

            if is_open:
                mtm_pts = (cur_close - entry_spot) if direction == "LONG" else (entry_spot - cur_close)
                if mtm_pts * delta * qty <= -abs(max_loss):
                    pnls.append(round(-abs(max_loss) - fee, 2))
                    is_open = False
                    done = True
                    break

            if strat == "Renko":
                s0 = max(0, idx - 600)
                closes_slice = df["close"].to_numpy(dtype=float)[s0 : idx + 1]
                state = build_renko_bricks(closes_slice, renko_cfg)
                if state is None:
                    continue

                if not is_open:
                    # Midday filter
                    if cfg.no_trade_start <= cur_t < cfg.no_trade_end:
                        continue

                    sig_dir, stop = evaluate_renko_entry(state, signal_state)
                    if sig_dir == "LONG":
                        is_open, direction, entry_spot, stop_spot, rr_armed = True, "LONG", cur_close, stop, False
                    elif sig_dir == "SHORT":
                        is_open, direction, entry_spot, stop_spot, rr_armed = True, "SHORT", cur_close, stop, False
                else:
                    action, rr_armed = evaluate_renko_exit(
                        state,
                        direction=direction,
                        entry_price=entry_spot,
                        stop_price=stop_spot,
                        rr_armed=rr_armed,
                        rr_threshold=renko_rr_threshold,
                    )
                    if action == "EXIT":
                        pts = (cur_close - entry_spot) if direction == "LONG" else (entry_spot - cur_close)
                        pnls.append(round(pts * delta * qty - fee, 2))
                        is_open, done = False, True
                        break
            else:
                if cfg.no_trade_start <= cur_t < cfg.no_trade_end and not is_open:
                    continue
                s0 = max(0, idx - 600)
                dec = bb_engine.evaluate(
                    df.iloc[s0 : idx + 1][["timestamp", "open", "high", "low", "close"]],
                    is_open=is_open,
                    direction=direction,
                    stop_underlying=stop_spot,
                    target_underlying=target_spot,
                )
                if is_open and dec.action == "EXIT":
                    pts = (cur_close - entry_spot) if direction == "LONG" else (entry_spot - cur_close)
                    pnls.append(round(pts * delta * qty - fee, 2))
                    is_open, done = False, True
                    break
                if not is_open and dec.action in ("ENTER_LONG", "ENTER_SHORT"):
                    is_open = True
                    direction = "LONG" if dec.action == "ENTER_LONG" else "SHORT"
                    entry_spot = cur_close
                    stop_spot = dec.stop_underlying
                    target_spot = dec.target_underlying

    if not pnls:
        return {"Window": label, "Trades": 0, "Win%": 0.0, "Net_PnL_Rs": 0.0, "Max_DD_Rs": 0.0}
    arr = np.asarray(pnls, dtype=float)
    cum = np.cumsum(arr)
    mdd = float(np.min(cum - np.maximum.accumulate(cum)))
    wins = int(np.sum(arr > 0))
    return {
        "Window": label,
        "From": str(df[df["date"] >= start_dt.date()]["date"].min()),
        "To": str(df[df["date"] <= end_dt.date()]["date"].max()),
        "Trades": len(arr),
        "Win%": round(wins / len(arr) * 100, 1),
        "Net_PnL_Rs": round(float(np.sum(arr)), 2),
        "Max_DD_Rs": round(mdd, 2),
    }


def main() -> None:
    t0 = time.time()
    cfg = BotConfig.from_env()
    p = _DATA / "nifty_1m_history.csv"
    if not p.is_file():
        raise FileNotFoundError("nifty_1m_history.csv not found. Run `python backtest.py --max-years 5` first.")
    ohlc = pd.read_csv(p)
    ohlc["timestamp"] = pd.to_datetime(ohlc["timestamp"])
    ohlc = ohlc.sort_values("timestamp").drop_duplicates("timestamp").reset_index(drop=True)

    now_dt = datetime.now(IST).replace(tzinfo=None)
    windows = [
        ("Last 365 Days", now_dt - timedelta(days=365), now_dt),
        ("Last 12 Months", now_dt - pd.DateOffset(months=12), now_dt),
        ("Last 3 Years", now_dt - timedelta(days=365 * 3), now_dt),
        ("Last 5 Years", now_dt - timedelta(days=365 * 5), now_dt),
        ("Last 10 Years", now_dt - timedelta(days=365 * 10), now_dt),
        ("Last 100 Years (Max Available)", now_dt - timedelta(days=365 * 100), now_dt),
    ]
    rows = [sim_fast(ohlc, lbl, pd.Timestamp(s).to_pydatetime(), e, cfg) for lbl, s, e in windows]
    out_df = pd.DataFrame(rows)
    out_df.to_csv(str(_RESULTS / "backtest_summary.csv"), index=False)
    print(out_df.to_string(index=False))
    print(f"\nDone in {time.time() - t0:.1f}s -> Saved backtest_summary.csv")


if __name__ == "__main__":
    main()