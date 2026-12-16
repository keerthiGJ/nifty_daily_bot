
import sys as _sys
from pathlib import Path as _Path
_ROOT = _Path(__file__).resolve().parent.parent
if str(_ROOT) not in _sys.path:
    _sys.path.insert(0, str(_ROOT))
_DATA = _ROOT / "data"
_RESULTS = _ROOT / "results"
import time
from datetime import datetime, timedelta
from pathlib import Path
import numpy as np
import pandas as pd
from bot.config import BotConfig
from bot.strategies import BollingerBandsEngine

t0 = time.time()
cfg = BotConfig.from_env()
csv_path = _DATA / "nifty_1m_history.csv"
if not csv_path.is_file():
    raise FileNotFoundError("nifty_1m_history.csv not found in current folder.")

df = pd.read_csv(csv_path)
df["timestamp"] = pd.to_datetime(df["timestamp"])
df = df.sort_values("timestamp").drop_duplicates("timestamp").reset_index(drop=True)
df["date"] = df["timestamp"].dt.date
df["time"] = df["timestamp"].dt.time
print(f"Loaded {len(df)} bars in {time.time()-t0:.1f}s | Range: {df['date'].min()} -> {df['date'].max()}", flush=True)

now_dt = datetime.now()
windows = [
    ("Last 365 Days", now_dt - timedelta(days=365)),
    ("Last 12 Months", now_dt - pd.DateOffset(months=12)),
    ("Last 3 Years", now_dt - timedelta(days=365*3)),
    ("Last 5 Years", now_dt - timedelta(days=365*5)),
    ("Last 10 Years", now_dt - timedelta(days=365*10)),
    ("Last 100 Years", now_dt - timedelta(days=365*100)),
]

bb = BollingerBandsEngine(cfg.bb_period, cfg.bb_std, cfg.bb_stop_loss_pct)
rows = []
for lbl, s_dt in windows:
    ws = time.time()
    s_py = pd.Timestamp(s_dt).to_pydatetime()
    sub = df[df["timestamp"] >= (s_py - timedelta(days=5))].reset_index(drop=True)
    days = sorted(d for d in sub["date"].unique() if d >= s_py.date())
    pnls = []
    for d in days:
        wd = d.weekday()
        if wd >= 5:
            continue
        strat = "BollingerBands" if wd == 2 else "Renko"
        qty = (cfg.bollinger_lots if strat == "BollingerBands" else cfg.renko_lots) * 65
        cap = cfg.bollinger_max_loss if strat == "BollingerBands" else cfg.renko_max_loss
        idxs = np.where(sub["date"] == d)[0]
        is_open = False; side = ""; ep = sp = tp = 0.0; armed = False; done = False
        p5 = p21 = q5 = q21 = False
        for i in idxs:
            ct = sub.at[i, "time"]; cc = float(sub.at[i, "close"])
            if ct >= cfg.square_off_time:
                if is_open:
                    pts = (cc - ep) if side == "LONG" else (ep - cc)
                    pnls.append(round(pts * 0.5 * qty - 120.0, 2))
                break
            if ct < cfg.trading_start or done:
                continue
            if is_open:
                pts = (cc - ep) if side == "LONG" else (ep - cc)
                if pts * 0.5 * qty <= -abs(cap):
                    pnls.append(round(-abs(cap) - 120.0, 2))
                    is_open = False; done = True; break
            if strat == "Renko":
                closes = sub["close"].to_numpy(dtype=float)[max(0, i-400):i+1]
                if len(closes) < 52:
                    continue
                lo = lc = float(closes[0]); rc = []; rl = []; rh = []; rg = []
                for px in closes[1:]:
                    ph, pl = max(lo, lc), min(lo, lc)
                    while px >= ph + cfg.renko_box_size:
                        lo, lc = ph, ph + cfg.renko_box_size
                        rc.append(lc); rl.append(lo); rh.append(lc); rg.append(True)
                        ph, pl = max(lo, lc), min(lo, lc)
                    while px <= pl - cfg.renko_box_size:
                        lo, lc = pl, pl - cfg.renko_box_size
                        rc.append(lc); rl.append(lc); rh.append(lo); rg.append(False)
                        ph, pl = max(lo, lc), min(lo, lc)
                if len(rc) < 50:
                    continue
                c_arr = np.asarray(rc, dtype=float)
                e5 = pd.Series(c_arr).ewm(span=5, adjust=False).mean().iloc[-1]
                e21 = pd.Series(c_arr).ewm(span=21, adjust=False).mean().iloc[-1]
                e44 = pd.Series(c_arr).ewm(span=44, adjust=False).mean().iloc[-1]
                c_val, g_val = float(c_arr[-1]), bool(rg[-1])
                if not is_open:
                    if c_val < e5: p5 = True
                    if c_val < e21: p21 = True
                    if c_val > e5: q5 = True
                    if c_val > e21: q21 = True
                    if (g_val and c_val > e5 and c_val > e21 and c_val > e44) or ((p5 and g_val and c_val > e5) or (p21 and g_val and c_val > e21)):
                        sv = float(rl[-2])
                        if sv < c_val:
                            p5 = p21 = False; is_open = True; side = "LONG"; ep = cc; sp = sv; armed = False
                    elif ((not g_val) and c_val < e5 and c_val < e21 and c_val < e44) or ((q5 and (not g_val) and c_val < e5) or (q21 and (not g_val) and c_val < e21)):
                        sv = float(rh[-2])
                        if sv > c_val:
                            q5 = q21 = False; is_open = True; side = "SHORT"; ep = cc; sp = sv; armed = False
                else:
                    rk = abs(ep - sp)
                    if rk > 0 and (((c_val - ep)/rk >= 1.5) if side=="LONG" else ((ep - c_val)/rk >= 1.5)):
                        armed = True
                    exit_hit = ((c_val <= sp or (c_val < e5 and c_val < e21 and c_val < e44) or (armed and not g_val)) if side=="LONG" else (c_val >= sp or (c_val > e5 and c_val > e21 and c_val > e44) or (armed and g_val)))
                    if exit_hit:
                        pts = (cc - ep) if side == "LONG" else (ep - cc)
                        pnls.append(round(pts * 0.5 * qty - 120.0, 2))
                        is_open = False; done = True; break
            else:
                if cfg.no_trade_start <= ct < cfg.no_trade_end and not is_open:
                    continue
                dec = bb.evaluate(sub.iloc[max(0, i-400):i+1][["timestamp","open","high","low","close"]], is_open=is_open, direction=side, stop_underlying=sp, target_underlying=tp)
                if is_open and dec.action == "EXIT":
                    pts = (cc - ep) if side == "LONG" else (ep - cc)
                    pnls.append(round(pts * 0.5 * qty - 120.0, 2))
                    is_open = False; done = True; break
                if not is_open and dec.action in ("ENTER_LONG", "ENTER_SHORT"):
                    is_open = True; side = "LONG" if dec.action == "ENTER_LONG" else "SHORT"; ep = cc; sp = dec.stop_underlying; tp = dec.target_underlying
    arr = np.asarray(pnls, dtype=float) if pnls else np.array([0.0])
    cum = np.cumsum(arr)
    mdd = float(np.min(cum - np.maximum.accumulate(cum)))
    wins = int(np.sum(arr > 0)) if pnls else 0
    row = {"Window": lbl, "Trades": len(pnls), "Win%": round(wins/len(pnls)*100, 1) if pnls else 0.0, "Net_PnL_Rs": round(float(np.sum(arr)) if pnls else 0.0, 2), "Max_DD_Rs": round(mdd, 2)}
    rows.append(row)
    print(f"[{lbl}] Trades={row['Trades']} | Win%={row['Win%']} | Net_PnL={row['Net_PnL_Rs']} | MaxDD={row['Max_DD_Rs']} ({time.time()-ws:.1f}s)", flush=True)

pd.DataFrame(rows).to_csv(str(_RESULTS / "backtest_summary.csv"), index=False)
print("Saved backtest_summary.csv in", round(time.time()-t0, 1), "s", flush=True)
