from __future__ import annotations

import sys as _sys
from pathlib import Path as _Path
_ROOT = _Path(__file__).resolve().parent.parent
if str(_ROOT) not in _sys.path:
    _sys.path.insert(0, str(_ROOT))
_DATA = _ROOT / "data"
_RESULTS = _ROOT / "results"

import argparse
import itertools
import time
from datetime import time as dt_time
import numpy as np
import pandas as pd
from bot.config import BotConfig
from bot.renko import RenkoConfig, RenkoSignalState, build_renko_bricks, evaluate_renko_entry, evaluate_renko_exit
from bot.strategies import BollingerBandsEngine


def run_combo(
    df: pd.DataFrame,
    cfg: BotConfig,
    box_size: float,
    renko_cap: float,
    bb_cap: float,
    renko_no_midday: bool,
    rr_mult: float,
    lot_size: int = 65,
    delta: float = 0.5,
    fee: float = 120.0,
) -> dict:
    bb = BollingerBandsEngine(cfg.bb_period, cfg.bb_std, cfg.bb_stop_loss_pct)
    renko_cfg = RenkoConfig(box_size=box_size)

    pnls: list[float] = []
    dates = df["date"].to_numpy()
    times = df["time"].to_numpy()
    closes_all = df["close"].to_numpy(dtype=float)

    for d in sorted(df["date"].unique()):
        wd = d.weekday()
        if wd >= 5:
            continue
        strat = "BollingerBands" if wd == 2 else "Renko"
        qty = (cfg.bollinger_lots if strat == "BollingerBands" else cfg.renko_lots) * lot_size
        cap = bb_cap if strat == "BollingerBands" else renko_cap
        idxs = np.where(dates == d)[0]
        if len(idxs) == 0:
            continue

        is_open = False
        side = ""
        ep = sp = tp = 0.0
        armed = False
        done = False
        signal_state = RenkoSignalState()

        for i in idxs:
            ct: dt_time = times[i]
            cc = float(closes_all[i])

            if ct >= cfg.square_off_time:
                if is_open:
                    pts = (cc - ep) if side == "LONG" else (ep - cc)
                    pnls.append(round(pts * delta * qty - fee, 2))
                break

            if ct < cfg.trading_start or done:
                continue

            if is_open:
                pts = (cc - ep) if side == "LONG" else (ep - cc)
                if pts * delta * qty <= -abs(cap):
                    pnls.append(round(-abs(cap) - fee, 2))
                    is_open = False
                    done = True
                    break

            if strat == "Renko":
                if not is_open and renko_no_midday and (cfg.no_trade_start <= ct < cfg.no_trade_end):
                    continue
                st = build_renko_bricks(closes_all[max(0, i - 400) : i + 1], renko_cfg)
                if st is None:
                    continue

                if not is_open:
                    sig_dir, stop = evaluate_renko_entry(st, signal_state)
                    if sig_dir == "LONG":
                        is_open, side, ep, sp, armed = True, "LONG", cc, stop, False
                    elif sig_dir == "SHORT":
                        is_open, side, ep, sp, armed = True, "SHORT", cc, stop, False
                else:
                    action, armed = evaluate_renko_exit(
                        st,
                        direction=side,
                        entry_price=ep,
                        stop_price=sp,
                        rr_armed=armed,
                        rr_threshold=rr_mult,
                    )
                    if action == "EXIT":
                        pts = (cc - ep) if side == "LONG" else (ep - cc)
                        pnls.append(round(pts * delta * qty - fee, 2))
                        is_open = False
                        done = True
                        break
            else:
                if cfg.no_trade_start <= ct < cfg.no_trade_end and not is_open:
                    continue
                dec = bb.evaluate(
                    df.iloc[max(0, i - 400) : i + 1][["timestamp", "open", "high", "low", "close"]],
                    is_open=is_open,
                    direction=side,
                    stop_underlying=sp,
                    target_underlying=tp,
                )
                if is_open and dec.action == "EXIT":
                    pts = (cc - ep) if side == "LONG" else (ep - cc)
                    pnls.append(round(pts * delta * qty - fee, 2))
                    is_open = False
                    done = True
                    break
                if not is_open and dec.action in ("ENTER_LONG", "ENTER_SHORT"):
                    is_open = True
                    side = "LONG" if dec.action == "ENTER_LONG" else "SHORT"
                    ep = cc
                    sp = dec.stop_underlying
                    tp = dec.target_underlying

    if not pnls:
        return {
            "Box": box_size, "RenkoCap": renko_cap, "BBCap": bb_cap,
            "NoMiddayRenko": renko_no_midday, "RR": rr_mult,
            "Trades": 0, "Win%": 0.0, "Net_PnL": 0.0, "MaxDD": 0.0,
        }
    arr = np.asarray(pnls, dtype=float)
    cum = np.cumsum(arr)
    mdd = float(np.min(cum - np.maximum.accumulate(cum)))
    wins = int(np.sum(arr > 0))
    return {
        "Box": box_size, "RenkoCap": renko_cap, "BBCap": bb_cap,
        "NoMiddayRenko": renko_no_midday, "RR": rr_mult,
        "Trades": len(arr), "Win%": round(wins / len(arr) * 100, 1),
        "Net_PnL": round(float(np.sum(arr)), 2), "MaxDD": round(mdd, 2),
    }


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--full", action="store_true", help="Run all 720 combinations")
    args = parser.parse_args()

    t0 = time.time()
    cfg = BotConfig.from_env()
    df = pd.read_csv(str(_DATA / "nifty_1m_history.csv"))
    df["timestamp"] = pd.to_datetime(df["timestamp"])
    df = df.sort_values("timestamp").drop_duplicates("timestamp").reset_index(drop=True)
    df["date"] = df["timestamp"].dt.date
    df["time"] = df["timestamp"].dt.time

    if args.full:
        boxes = [5.0, 10.0, 12.5, 15.0, 20.0, 25.0]
        renko_caps = [2500.0, 3500.0, 4500.0, 5500.0, 7500.0]
        bb_caps = [2000.0, 2500.0, 3500.0, 5000.0]
        midday_opts = [False, True]
        rr_targets = [1.0, 1.5, 2.0]
    else:
        boxes = [10.0, 12.5, 15.0]
        renko_caps = [3500.0, 4500.0, 5500.0]
        bb_caps = [2500.0, 3500.0]
        midday_opts = [False, True]
        rr_targets = [1.0, 1.5, 2.0]

    combos = list(itertools.product(boxes, renko_caps, bb_caps, midday_opts, rr_targets))
    print(f"Running {len(combos)} combinations in one run...", flush=True)

    results = []
    for idx, (bx, rc, bc, nm, rr) in enumerate(combos, 1):
        ws = time.time()
        row = run_combo(df, cfg, bx, rc, bc, nm, rr)
        results.append(row)
        print(
            f"[{idx}/{len(combos)}] Box={bx} RCap={rc} BBCap={bc} NoMid={nm} RR={rr} -> "
            f"Trades={row['Trades']} Win%={row['Win%']} Net={row['Net_PnL']} MaxDD={row['MaxDD']} ({time.time()-ws:.1f}s)",
            flush=True,
        )

    out = pd.DataFrame(results).sort_values(by=["Net_PnL", "MaxDD"], ascending=[False, False])
    out.to_csv(str(_RESULTS / "grid_results.csv"), index=False)
    print("\n================ TOP 15 COMBINATIONS (BY NET P&L) ================")
    print(out.head(15).to_string(index=False))
    print(f"\nSaved {len(combos)} combinations to grid_results.csv in {time.time()-t0:.1f}s")


if __name__ == "__main__":
    main()