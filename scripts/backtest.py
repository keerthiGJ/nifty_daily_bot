from __future__ import annotations

import sys as _sys
from pathlib import Path as _Path
_ROOT = _Path(__file__).resolve().parent.parent
if str(_ROOT) not in _sys.path:
    _sys.path.insert(0, str(_ROOT))
_DATA = _ROOT / "data"
_RESULTS = _ROOT / "results"

import argparse
import logging
import time
from dataclasses import dataclass
from datetime import date, datetime, time as dt_time, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

import numpy as np
import pandas as pd

from bot.broker_dhan import DhanClient
from bot.config import BotConfig
from bot.strategies import BollingerBandsEngine, RenkoEngine

IST = ZoneInfo("Asia/Kolkata")
logging.basicConfig(level=logging.INFO, format="%(asctime)s | %(levelname)s | %(message)s")
log = logging.getLogger("nifty_backtest")


@dataclass
class BacktestTrade:
    date: str
    weekday: str
    strategy: str
    direction: str
    entry_time: str
    exit_time: str
    entry_spot: float
    exit_spot: float
    spot_points: float
    est_option_pnl: float
    exit_reason: str


def fetch_chunked_1m_history(client: DhanClient, start_date: date, end_date: date, chunk_days: int = 60) -> pd.DataFrame:
    chunks: list[pd.DataFrame] = []
    cursor = start_date
    while cursor <= end_date:
        chunk_end = min(cursor + timedelta(days=chunk_days - 1), end_date)
        log.info("Fetching 1m OHLC chunk: %s -> %s", cursor, chunk_end)
        try:
            resp = client.dhan.intraday_minute_data(
                security_id="13",
                exchange_segment="IDX_I",
                instrument_type="INDEX",
                from_date=cursor.strftime("%Y-%m-%d"),
                to_date=chunk_end.strftime("%Y-%m-%d"),
                interval=1,
            )
            if isinstance(resp, dict) and str(resp.get("status", "")).lower() == "success":
                data = resp.get("data") or {}
                df = pd.DataFrame(data)
                if not df.empty:
                    ts_col = next((c for c in ("timestamp", "start_time", "datetime", "time") if c in df.columns), None)
                    if ts_col:
                        ts_num = pd.to_numeric(df[ts_col], errors="coerce")
                        if ts_num.notna().sum() >= len(df) // 2:
                            unit = "ms" if ts_num.dropna().iloc[0] > 1e11 else "s"
                            ts = pd.to_datetime(ts_num, unit=unit, utc=True)
                        else:
                            ts = pd.to_datetime(df[ts_col], utc=True)
                        out = pd.DataFrame(
                            {
                                "timestamp": ts.dt.tz_convert("Asia/Kolkata").dt.tz_localize(None),
                                "open": pd.to_numeric(df["open"], errors="coerce"),
                                "high": pd.to_numeric(df["high"], errors="coerce"),
                                "low": pd.to_numeric(df["low"], errors="coerce"),
                                "close": pd.to_numeric(df["close"], errors="coerce"),
                            }
                        ).dropna()
                        chunks.append(out)
        except Exception as exc:
            log.warning("Chunk %s -> %s skipped (%s)", cursor, chunk_end, exc)
        cursor = chunk_end + timedelta(days=1)
        time.sleep(0.35)

    if not chunks:
        return pd.DataFrame(columns=["timestamp", "open", "high", "low", "close"])
    full = pd.concat(chunks, ignore_index=True)
    return full.sort_values("timestamp").drop_duplicates("timestamp").reset_index(drop=True)


def run_backtest_window(
    ohlc_1m: pd.DataFrame,
    window_label: str,
    start_dt: datetime,
    end_dt: datetime,
    cfg: BotConfig,
    lot_size: int = 65,
    atm_delta: float = 0.50,
    slippage_and_charges_per_trade: float = 120.0,
) -> tuple[dict, list[BacktestTrade]]:
    warmup_start = start_dt - timedelta(days=5)
    df = ohlc_1m[(ohlc_1m["timestamp"] >= warmup_start) & (ohlc_1m["timestamp"] <= end_dt)].copy().reset_index(drop=True)
    if df.empty:
        return {"Window": window_label, "Trades": 0, "Win%": 0.0, "Net_PnL_Rs": 0.0, "Max_DD_Rs": 0.0}, []

    df["date"] = df["timestamp"].dt.date
    df["time"] = df["timestamp"].dt.time
    trading_days = sorted(d for d in df["date"].unique() if start_dt.date() <= d <= end_dt.date())

    renko_engine = RenkoEngine(box_size=cfg.renko_box_size)
    bb_engine = BollingerBandsEngine(period=cfg.bb_period, std_dev=cfg.bb_std, stop_loss_pct=cfg.bb_stop_loss_pct)

    trades: list[BacktestTrade] = []

    for day in trading_days:
        wd = day.weekday()
        if wd >= 5:
            continue
        strat_name = "BollingerBands" if wd == 2 else "Renko"
        lots = cfg.bollinger_lots if strat_name == "BollingerBands" else cfg.renko_lots
        max_loss_cap = cfg.bollinger_max_loss if strat_name == "BollingerBands" else cfg.renko_max_loss
        qty = lots * lot_size

        day_indices = np.where(df["date"] == day)[0]
        if len(day_indices) == 0:
            continue

        is_open = False
        direction = ""
        entry_spot = 0.0
        stop_spot = 0.0
        target_spot = 0.0
        rr_armed = False
        entry_time_str = ""
        trade_done_today = False

        for idx in day_indices:
            row = df.iloc[idx]
            cur_t: dt_time = row["time"]
            cur_close = float(row["close"])

            if cur_t >= cfg.square_off_time:
                if is_open:
                    pts = (cur_close - entry_spot) if direction == "LONG" else (entry_spot - cur_close)
                    pnl = round(pts * atm_delta * qty - slippage_and_charges_per_trade, 2)
                    trades.append(
                        BacktestTrade(
                            date=str(day),
                            weekday=day.strftime("%a"),
                            strategy=strat_name,
                            direction=direction,
                            entry_time=entry_time_str,
                            exit_time=cur_t.strftime("%H:%M"),
                            entry_spot=round(entry_spot, 2),
                            exit_spot=round(cur_close, 2),
                            spot_points=round(pts, 2),
                            est_option_pnl=pnl,
                            exit_reason="EOD_SQUARE_OFF",
                        )
                    )
                    is_open = False
                break

            if cur_t < cfg.trading_start or trade_done_today:
                continue

            if is_open:
                mtm_pts = (cur_close - entry_spot) if direction == "LONG" else (entry_spot - cur_close)
                mtm_rs = mtm_pts * atm_delta * qty
                if mtm_rs <= -abs(max_loss_cap):
                    pnl = round(-abs(max_loss_cap) - slippage_and_charges_per_trade, 2)
                    trades.append(
                        BacktestTrade(
                            date=str(day),
                            weekday=day.strftime("%a"),
                            strategy=strat_name,
                            direction=direction,
                            entry_time=entry_time_str,
                            exit_time=cur_t.strftime("%H:%M"),
                            entry_spot=round(entry_spot, 2),
                            exit_spot=round(cur_close, 2),
                            spot_points=round(mtm_pts, 2),
                            est_option_pnl=pnl,
                            exit_reason="DAILY_MAX_LOSS",
                        )
                    )
                    is_open = False
                    trade_done_today = True
                    break

            start_slice = max(0, idx - 600)
            hist_slice = df.iloc[start_slice : idx + 1][["timestamp", "open", "high", "low", "close"]]

            if strat_name == "BollingerBands":
                decision = bb_engine.evaluate(
                    hist_slice,
                    is_open=is_open,
                    direction=direction,
                    stop_underlying=stop_spot,
                    target_underlying=target_spot,
                )
            else:
                decision = renko_engine.evaluate(
                    hist_slice,
                    is_open=is_open,
                    direction=direction,
                    entry_underlying=entry_spot,
                    stop_underlying=stop_spot,
                    rr_armed=rr_armed,
                )

            if is_open:
                if decision.action == "EXIT":
                    pts = (cur_close - entry_spot) if direction == "LONG" else (entry_spot - cur_close)
                    pnl = round(pts * atm_delta * qty - slippage_and_charges_per_trade, 2)
                    trades.append(
                        BacktestTrade(
                            date=str(day),
                            weekday=day.strftime("%a"),
                            strategy=strat_name,
                            direction=direction,
                            entry_time=entry_time_str,
                            exit_time=cur_t.strftime("%H:%M"),
                            entry_spot=round(entry_spot, 2),
                            exit_spot=round(cur_close, 2),
                            spot_points=round(pts, 2),
                            est_option_pnl=pnl,
                            exit_reason=decision.exit_reason or "SIGNAL_EXIT",
                        )
                    )
                    is_open = False
                    trade_done_today = True
                    break
                rr_armed = decision.rr_armed
                continue

            if cfg.no_trade_start <= cur_t < cfg.no_trade_end:
                continue

            if decision.action in ("ENTER_LONG", "ENTER_SHORT"):
                is_open = True
                direction = "LONG" if decision.action == "ENTER_LONG" else "SHORT"
                entry_spot = cur_close
                stop_spot = decision.stop_underlying
                target_spot = decision.target_underlying
                rr_armed = False
                entry_time_str = cur_t.strftime("%H:%M")

    if not trades:
        return {"Window": window_label, "Trades": 0, "Win%": 0.0, "Net_PnL_Rs": 0.0, "Max_DD_Rs": 0.0}, []

    tdf = pd.DataFrame([t.__dict__ for t in trades])
    cum = tdf["est_option_pnl"].cumsum()
    max_dd = float((cum - cum.cummax()).min())
    wins = int((tdf["est_option_pnl"] > 0).sum())
    summary = {
        "Window": window_label,
        "Data_From": str(df[df["date"] >= start_dt.date()]["date"].min()),
        "Data_To": str(df[df["date"] <= end_dt.date()]["date"].max()),
        "Trades": len(tdf),
        "Wins": wins,
        "Losses": len(tdf) - wins,
        "Win%": round(wins / len(tdf) * 100, 1),
        "Net_PnL_Rs": round(float(tdf["est_option_pnl"].sum()), 2),
        "Avg_PnL_Rs": round(float(tdf["est_option_pnl"].mean()), 2),
        "Max_DD_Rs": round(max_dd, 2),
    }
    return summary, trades


def main() -> None:
    parser = argparse.ArgumentParser(description="Multi-horizon backtest for Daily 1-Trade NIFTY Bot")
    parser.add_argument("--csv", type=str, default="", help="Optional local 1m OHLC CSV path")
    parser.add_argument("--cache", type=str, default=str(_DATA / "nifty_1m_history.csv"), help="Cache file for Dhan 1m history")
    parser.add_argument("--max-years", type=int, default=5, help="Max years to pull from Dhan API (default 5)")
    parser.add_argument("--lot-size", type=int, default=65, help="NIFTY lot size (default 65)")
    parser.add_argument("--delta", type=float, default=0.50, help="ATM option delta approximation (default 0.50)")
    args = parser.parse_args()

    cfg = BotConfig.from_env()
    base_dir = _RESULTS
    cache_path = Path(args.cache) if Path(args.cache).is_absolute() else (_DATA / args.cache)

    if args.csv:
        csv_p = Path(args.csv)
        log.info("Loading local 1m CSV: %s", csv_p)
        ohlc = pd.read_csv(csv_p)
        ohlc["timestamp"] = pd.to_datetime(ohlc["timestamp"])
        ohlc = ohlc.sort_values("timestamp").drop_duplicates("timestamp").reset_index(drop=True)
    else:
        client = DhanClient(cfg.dhan_client_code, cfg.dhan_access_token, cfg.instrument_master_csv, False)
        client.validate_session()
        end_d = datetime.now(IST).date()
        start_d = end_d - timedelta(days=365 * max(1, args.max_years) + 10)
        if cache_path.is_file():
            log.info("Loading cached 1m history from %s", cache_path)
            ohlc = pd.read_csv(cache_path)
            ohlc["timestamp"] = pd.to_datetime(ohlc["timestamp"])
        else:
            ohlc = fetch_chunked_1m_history(client, start_d, end_d, chunk_days=60)
            if not ohlc.empty:
                ohlc.to_csv(cache_path, index=False)
                log.info("Saved %d 1m bars to %s", len(ohlc), cache_path)

    if ohlc.empty:
        raise RuntimeError("No 1-minute OHLC data available for backtesting.")

    now_dt = datetime.now(IST).replace(tzinfo=None)
    horizons = [
        ("Last 365 Days", now_dt - timedelta(days=365), now_dt),
        ("Last 12 Months", now_dt - pd.DateOffset(months=12), now_dt),
        ("Last 3 Years", now_dt - timedelta(days=365 * 3), now_dt),
        ("Last 5 Years", now_dt - timedelta(days=365 * 5), now_dt),
        ("Last 10 Years", now_dt - timedelta(days=365 * 10), now_dt),
        ("Last 100 Years (Max Available)", now_dt - timedelta(days=365 * 100), now_dt),
    ]

    summaries = []
    all_trades_5y: list[BacktestTrade] = []
    for label, s_dt, e_dt in horizons:
        summary, tr_list = run_backtest_window(
            ohlc,
            label,
            pd.Timestamp(s_dt).to_pydatetime(),
            e_dt,
            cfg,
            lot_size=args.lot_size,
            atm_delta=args.delta,
        )
        summaries.append(summary)
        if label == "Last 5 Years":
            all_trades_5y = tr_list

    res_df = pd.DataFrame(summaries)
    print("\n================ MULTI-HORIZON BACKTEST SUMMARY ================")
    print(res_df.to_string(index=False))

    res_df.to_csv(base_dir / str(_RESULTS / "backtest_summary.csv"), index=False)
    if all_trades_5y:
        pd.DataFrame([t.__dict__ for t in all_trades_5y]).to_csv(base_dir / "backtest_trades.csv", index=False)
    print(f"\nSaved: {base_dir / 'backtest_summary.csv'} and {base_dir / 'backtest_trades.csv'}")


if __name__ == "__main__":
    main()
