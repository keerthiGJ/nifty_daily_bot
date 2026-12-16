from __future__ import annotations

import sys as _sys
from pathlib import Path as _Path
_ROOT = _Path(__file__).resolve().parent.parent
if str(_ROOT) not in _sys.path:
    _sys.path.insert(0, str(_ROOT))
_DATA = _ROOT / "data"
_RESULTS = _ROOT / "results"

import itertools
import time
from datetime import time as dt_time
import numpy as np
import pandas as pd
from bot.config import BotConfig
from bot.renko import RenkoConfig, RenkoSignalState, build_renko_bricks, evaluate_renko_entry, evaluate_renko_exit
from bot.strategies import BollingerBandsEngine


def main() -> None:
    t0 = time.time()
    cfg = BotConfig.from_env()
    df = pd.read_csv(str(_DATA / "nifty_1m_history.csv"))
    df["timestamp"] = pd.to_datetime(df["timestamp"])
    df = df.sort_values("timestamp").drop_duplicates("timestamp").reset_index(drop=True)
    df["date"] = df["timestamp"].dt.date
    df["time"] = df["timestamp"].dt.time

    boxes = [5.0, 10.0, 12.5, 15.0, 20.0, 25.0]
    renko_caps = [2500.0, 3500.0, 4500.0, 5500.0, 7500.0]
    bb_caps = [2000.0, 2500.0, 3500.0, 5000.0]
    midday_opts = [False, True]
    rr_targets = [1.0, 1.5, 2.0]

    dates = df["date"].to_numpy()
    times = df["time"].to_numpy()
    closes_all = df["close"].to_numpy(dtype=float)
    unique_days = [d for d in sorted(df["date"].unique()) if d.weekday() < 5]
    day_idxs = {d: np.where(dates == d)[0] for d in unique_days}

    # 1. Precompute Wednesday BB decisions once
    print("Step 1/7: Precomputing Wednesday Bollinger Bands signals...", flush=True)
    bb = BollingerBandsEngine(cfg.bb_period, cfg.bb_std, cfg.bb_stop_loss_pct)
    wed_days = [d for d in unique_days if d.weekday() == 2]
    bb_results_by_cap: dict[float, list[float]] = {bc: [] for bc in bb_caps}
    bb_qty = cfg.bollinger_lots * 65

    for d in wed_days:
        idxs = day_idxs[d]
        is_open = False
        side = ""
        ep = sp = tp = 0.0
        bars_trace = []
        for i in idxs:
            ct = times[i]
            cc = float(closes_all[i])
            if ct >= cfg.square_off_time:
                bars_trace.append(("SQOFF", cc))
                break
            if ct < cfg.trading_start:
                continue
            if cfg.no_trade_start <= ct < cfg.no_trade_end and not is_open:
                continue
            dec = bb.evaluate(
                df.iloc[max(0, i - 400) : i + 1][["timestamp", "open", "high", "low", "close"]],
                is_open=is_open, direction=side, stop_underlying=sp, target_underlying=tp
            )
            if is_open:
                pts = (cc - ep) if side == "LONG" else (ep - cc)
                bars_trace.append(("TICK", cc, pts * 0.5 * bb_qty, dec.action == "EXIT"))
                if dec.action == "EXIT":
                    break
            elif dec.action in ("ENTER_LONG", "ENTER_SHORT"):
                is_open = True
                side = "LONG" if dec.action == "ENTER_LONG" else "SHORT"
                ep = cc
                sp = dec.stop_underlying
                tp = dec.target_underlying
                bars_trace.append(("ENTER", cc))

        for bc in bb_caps:
            opened = False
            for ev in bars_trace:
                if ev[0] == "ENTER":
                    opened = True
                elif ev[0] == "TICK" and opened:
                    _, cc, pnl_raw, is_exit = ev
                    if pnl_raw <= -abs(bc):
                        bb_results_by_cap[bc].append(round(-abs(bc) - 120.0, 2))
                        opened = False
                        break
                    if is_exit:
                        bb_results_by_cap[bc].append(round(pnl_raw - 120.0, 2))
                        opened = False
                        break
                elif ev[0] == "SQOFF" and opened:
                    last_tick = [x for x in bars_trace if x[0] == "TICK"]
                    if last_tick:
                        bb_results_by_cap[bc].append(round(last_tick[-1][2] - 120.0, 2))
                    opened = False
                    break

    # 2. Precompute Renko states per Box Size and sweep all 120 sub-combos per box
    renko_days = [d for d in unique_days if d.weekday() != 2]
    renko_qty = cfg.renko_lots * 65
    all_rows = []

    for b_idx, bx in enumerate(boxes, 2):
        bs_t0 = time.time()
        print(f"Step {b_idx}/7: Computing Renko Box={bx} across {len(renko_days)} days...", flush=True)
        day_states = {}
        renko_cfg = RenkoConfig(box_size=bx)

        for d in renko_days:
            st_list = []
            for i in day_idxs[d]:
                ct = times[i]
                if ct < cfg.trading_start:
                    continue
                if ct >= cfg.square_off_time:
                    st_list.append((ct, float(closes_all[i]), None))
                    break
                st = build_renko_bricks(closes_all[max(0, i - 400) : i + 1], renko_cfg)
                st_list.append((ct, float(closes_all[i]), st))
            day_states[d] = st_list

        sub_combos = list(itertools.product(renko_caps, bb_caps, midday_opts, rr_targets))
        for rc, bc, nm, rr in sub_combos:
            pnls = list(bb_results_by_cap[bc])
            for d in renko_days:
                is_open = False
                side = ""
                ep = sp = 0.0
                armed = False
                signal_state = RenkoSignalState()

                for ct, cc, st in day_states[d]:
                    if ct >= cfg.square_off_time:
                        if is_open:
                            pts = (cc - ep) if side == "LONG" else (ep - cc)
                            pnls.append(round(pts * 0.5 * renko_qty - 120.0, 2))
                        break
                    if is_open:
                        pts = (cc - ep) if side == "LONG" else (ep - cc)
                        if pts * 0.5 * renko_qty <= -abs(rc):
                            pnls.append(round(-abs(rc) - 120.0, 2))
                            is_open = False
                            break
                    if not is_open and nm and (cfg.no_trade_start <= ct < cfg.no_trade_end):
                        continue
                    if st is None:
                        continue

                    # Use shared entry/exit logic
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
                            rr_threshold=rr,
                        )
                        if action == "EXIT":
                            pts = (cc - ep) if side == "LONG" else (ep - cc)
                            pnls.append(round(pts * 0.5 * renko_qty - 120.0, 2))
                            is_open = False
                            break

            arr = np.asarray(pnls, dtype=float) if pnls else np.array([0.0])
            cum = np.cumsum(arr)
            mdd = float(np.min(cum - np.maximum.accumulate(cum)))
            wins = int(np.sum(arr > 0)) if pnls else 0
            all_rows.append({
                "Box": bx, "RenkoCap": rc, "BBCap": bc, "NoMiddayRenko": nm, "RR": rr,
                "Trades": len(pnls), "Win%": round(wins / len(pnls) * 100, 1) if pnls else 0.0,
                "Net_PnL": round(float(np.sum(arr)) if pnls else 0.0, 2), "MaxDD": round(mdd, 2),
            })

        best_b = max([r for r in all_rows if r["Box"] == bx], key=lambda x: x["Net_PnL"])
        print(
            f"   -> Box={bx} done ({len(sub_combos)} combos) in {time.time()-bs_t0:.1f}s | "
            f"Best for Box={bx}: Net={best_b['Net_PnL']} MaxDD={best_b['MaxDD']} (RCap={best_b['RenkoCap']}, BBCap={best_b['BBCap']}, RR={best_b['RR']})",
            flush=True,
        )

    out = pd.DataFrame(all_rows).sort_values(by=["Net_PnL", "MaxDD"], ascending=[False, False])
    out.to_csv(str(_RESULTS / "grid_720_results.csv"), index=False)
    print("\n================ TOP 15 OUT OF 720 COMBINATIONS ================")
    print(out.head(15).to_string(index=False))
    print(f"\nAll 720 combinations saved to grid_720_results.csv in {time.time()-t0:.1f}s")


if __name__ == "__main__":
    main()