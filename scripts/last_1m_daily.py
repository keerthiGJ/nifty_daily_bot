
import sys as _sys
from pathlib import Path as _Path
_ROOT = _Path(__file__).resolve().parent.parent
if str(_ROOT) not in _sys.path:
    _sys.path.insert(0, str(_ROOT))
_DATA = _ROOT / "data"
_RESULTS = _ROOT / "results"
import time
from datetime import timedelta
import numpy as np
import pandas as pd
from bot.config import BotConfig
from bot.renko import RenkoConfig, RenkoSignalState, build_renko_bricks, evaluate_renko_entry, evaluate_renko_exit
from bot.strategies import BollingerBandsEngine


t0 = time.time()
cfg = BotConfig.from_env()
box_size = 25.0
renko_cap = 2500.0
bb_cap = 2500.0
rr_mult = 1.0
lot_size = 65
delta = 0.5
fee = 120.0

df = pd.read_csv(str(_DATA / "nifty_1m_history.csv"))
df["timestamp"] = pd.to_datetime(df["timestamp"])
df = df.sort_values("timestamp").drop_duplicates("timestamp").reset_index(drop=True)
max_ts = df["timestamp"].max()
cutoff_ts = max_ts - timedelta(days=31)

# Keep 5 extra calendar days before cutoff_ts so indicators have warmup bars
sub = df[df["timestamp"] >= (cutoff_ts - timedelta(days=5))].reset_index(drop=True)
sub["date"] = sub["timestamp"].dt.date
sub["time"] = sub["timestamp"].dt.time

bb = BollingerBandsEngine(cfg.bb_period, cfg.bb_std, cfg.bb_stop_loss_pct)
renko_cfg = RenkoConfig(box_size=box_size)

dates = sub["date"].to_numpy()
times = sub["time"].to_numpy()
closes_all = sub["close"].to_numpy(dtype=float)

target_days = [d for d in sorted(sub["date"].unique()) if d >= cutoff_ts.date() and d.weekday() < 5]
day_names = ["Mon", "Tue", "Wed", "Thu", "Fri"]
records = []
cum_pnl = 0.0

for d in target_days:
    wd = d.weekday()
    strat = "BollingerBands" if wd == 2 else "Renko"
    qty = (cfg.bollinger_lots if strat == "BollingerBands" else cfg.renko_lots) * lot_size
    cap = bb_cap if strat == "BollingerBands" else renko_cap
    idxs = np.where(dates == d)[0]

    is_open = False
    side = "-"
    ep = sp = tp = 0.0
    armed = False
    done = False
    signal_state = RenkoSignalState()
    trade_pnl = 0.0
    reason = "NO_TRADE"
    traded = False

    for i in idxs:
        ct = times[i]
        cc = float(closes_all[i])

        if ct >= cfg.square_off_time:
            if is_open:
                pts = (cc - ep) if side == "LONG" else (ep - cc)
                trade_pnl = round(pts * delta * qty - fee, 2)
                reason = "SQUARE_OFF_1515"
                traded = True
                is_open = False
            break

        if ct < cfg.trading_start or done:
            continue

        if is_open:
            pts = (cc - ep) if side == "LONG" else (ep - cc)
            if pts * delta * qty <= -abs(cap):
                trade_pnl = round(-abs(cap) - fee, 2)
                reason = "DAILY_MAX_LOSS"
                traded = True
                is_open = False
                done = True
                break

        if strat == "Renko":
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
                    trade_pnl = round(pts * delta * qty - fee, 2)
                    reason = "RENKO_ARMED_EXIT" if armed else "RENKO_EXIT_OR_SL"
                    traded = True
                    is_open = False
                    done = True
                    break
        else:
            if cfg.no_trade_start <= ct < cfg.no_trade_end and not is_open:
                continue
            dec = bb.evaluate(
                sub.iloc[max(0, i - 400) : i + 1][["timestamp", "open", "high", "low", "close"]],
                is_open=is_open,
                direction=side,
                stop_underlying=sp,
                target_underlying=tp,
            )
            if is_open and dec.action == "EXIT":
                pts = (cc - ep) if side == "LONG" else (ep - cc)
                trade_pnl = round(pts * delta * qty - fee, 2)
                reason = "BB_EXIT"
                traded = True
                is_open = False
                done = True
                break
            if not is_open and dec.action in ("ENTER_LONG", "ENTER_SHORT"):
                is_open = True
                side = "LONG" if dec.action == "ENTER_LONG" else "SHORT"
                ep = cc
                sp = dec.stop_underlying
                tp = dec.target_underlying

    cum_pnl = round(cum_pnl + trade_pnl, 2)
    records.append({
        "Date": str(d),
        "Day": day_names[wd],
        "Strategy": strat,
        "Side": side if traded else "-",
        "Entry": round(ep, 2) if traded else 0.0,
        "PnL_Rs": trade_pnl,
        "Cum_PnL_Rs": cum_pnl,
        "Exit_Reason": reason,
    })

out = pd.DataFrame(records)
out.to_csv(str(_RESULTS / "last_1m_daily_backtest.csv"), index=False)
print(out.to_string(index=False))
print(f"\nTotal 1M Net PnL: {cum_pnl} | Trades: {(out['Exit_Reason'] != 'NO_TRADE').sum()}/{len(out)} | Time: {time.time()-t0:.1f}s")