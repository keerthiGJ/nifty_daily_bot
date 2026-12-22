"""Run the internal option-buying backtest suite and rank strategies.

Usage (from project root):
    python -m backtest_bot.run
    python -m backtest_bot.run --split 2024-12-31 --min-trades 80
    python -m backtest_bot.run --family ORB
"""
from __future__ import annotations

import argparse
import json
import time
from pathlib import Path

import numpy as np
import pandas as pd

from .model import (
    DELTA, LOT_SIZE, MAX_LOSS_RS, PREMIUM_PCT, SLIPPAGE_RS, START_MIN,
    SYNTHETIC_PREMIUM_WARNING,
    build_features, load_market_data, metrics, simulate,
)
from .strategies import build_suite
from .daily_strategies import build_daily_suite

ROOT = Path(__file__).resolve().parent.parent
DATA_CSV = ROOT / "data" / "nifty_1m_history.csv"
RESULTS_DIR = ROOT / "results" / "backtest_bot"


def _row(idx: int, setup, trades: list[dict], split: str) -> dict:
    m = metrics(trades)
    is_trades = [t for t in trades if t["date"] <= split]
    oos_trades = [t for t in trades if t["date"] > split]
    mi = metrics(is_trades)
    mo = metrics(oos_trades)
    row = {
        "id": idx,
        "family": setup.family,
        "name": setup.name,
        "params": json.dumps(setup.params, sort_keys=True),
        "rr": setup.rr,
        "cutoff": f"{setup.cutoff_min // 60:02d}:{setup.cutoff_min % 60:02d}",
        "trades": m["trades"],
        "win_pct": m["win_pct"],
        "gross_pnl": m["gross_pnl"],
        "costs": m["costs"],
        "net_pnl": m["net_pnl"],
        "avg_net": m["avg_net"],
        "pf": m["pf"],
        "max_dd": m["max_dd"],
        "long_trades": m["long_trades"],
        "short_trades": m["short_trades"],
        "trades_is": mi["trades"],
        "net_is": mi["net_pnl"],
        "avg_is": mi["avg_net"],
        "pf_is": mi["pf"],
        "trades_oos": mo["trades"],
        "net_oos": mo["net_pnl"],
        "avg_oos": mo["avg_net"],
        "pf_oos": mo["pf"],
        "max_dd_oos": mo["max_dd"],
    }
    for year in range(2022, 2027):
        row[f"net_{year}"] = round(sum(t["net"] for t in trades if t["year"] == year), 2)
    return row


def _rank(df: pd.DataFrame, min_trades: int) -> tuple[pd.DataFrame, pd.DataFrame, str]:
    min_is = max(25, int(round(min_trades * 0.35)))
    min_oos = max(25, int(round(min_trades * 0.30)))
    eligible = df[
        (df["trades"] >= min_trades)
        & (df["trades_is"] >= min_is)
        & (df["trades_oos"] >= min_oos)
        & (df["net_is"] > 0)
        & (df["net_oos"] > 0)
    ].copy()
    note = (
        f"Filters: total trades >= {min_trades}, IS trades >= {min_is}, OOS trades >= {min_oos}, "
        f"IS net > 0 and OOS net > 0."
    )
    if eligible.empty:
        eligible = df[df["trades"] >= min_trades].copy()
        note = (
            f"No strategy passed the strict filter (trades >= {min_trades}, IS/OOS both positive). "
            "Showing strategies with only the trade-count filter; treat these as weak evidence."
        )
    if eligible.empty:
        eligible = df.copy()
    eligible["robust_score"] = (
        np.minimum(eligible["avg_is"], eligible["avg_oos"])
        * np.sqrt(np.minimum(eligible["trades_is"], eligible["trades_oos"]))
        * np.minimum(eligible["pf_is"], eligible["pf_oos"])
    ).round(2)
    ranked = eligible.sort_values(["robust_score", "net_oos"], ascending=False).reset_index(drop=True)
    return ranked, eligible, note


def _write_report(path: Path, df: pd.DataFrame, ranked: pd.DataFrame, note: str, split: str, elapsed: float) -> None:
    lines: list[str] = []
    lines.append("# Option-buying backtest bot report")
    lines.append("")
    lines.append(f"> **{SYNTHETIC_PREMIUM_WARNING}**")
    lines.append("")
    lines.append(f"- Strategies tested: {len(df)}")
    lines.append(f"- Data: 1-minute NIFTY history (2022-06 to 2026-12)")
    lines.append(f"- In-sample: <= {split} | Out-of-sample: > {split}")
    lines.append(f"- Run time: {elapsed:.1f}s")
    lines.append("")
    lines.append("## Option-buying proxy model")
    lines.append(
        f"- Long only CE/PE (bullish -> CE, bearish -> PE). 1 trade per day, entry at signal-bar close, "
        f"close-based exit, EOD square-off 15:15."
    )
    lines.append(
        f"- ATM premium ~ {PREMIUM_PCT * 100:.1f}% of spot, delta {DELTA}, lot {LOT_SIZE}, "
        f"slippage Rs.{SLIPPAGE_RS:.0f}/trade, estimated statutory charges (TE), "
        f"per-trade max loss Rs.{MAX_LOSS_RS:.0f}."
    )
    lines.append("- Entry/exit uses bar close only; no intraday high/low fill assumption. No look-ahead data.")
    lines.append("")
    lines.append("## Selection rule")
    lines.append(note)
    lines.append(
        "Robust score = min(IS avg net, OOS avg net) * sqrt(min(IS trades, OOS trades)) * min(IS PF, OOS PF). "
        "Lower score is never trusted alone; check per-year nets and drawdown."
    )
    lines.append("")
    cols = [
        "name", "family", "trades", "win_pct", "net_pnl", "pf", "max_dd",
        "trades_is", "net_is", "pf_is", "trades_oos", "net_oos", "pf_oos",
        "robust_score",
    ]
    def _md(frame: pd.DataFrame) -> str:
        try:
            return frame.to_markdown(index=False)
        except ImportError:  # tabulate optional; plain table fallback
            return "```\n" + frame.to_string(index=False) + "\n```"

    lines.append("## Top 20 robust strategies (IS + OOS positive)")
    lines.append("")
    lines.append(_md(ranked[cols].head(20)))
    lines.append("")
    oos_sorted = ranked.sort_values(["net_oos", "pf_oos"], ascending=False).reset_index(drop=True)
    lines.append("## Top 10 by out-of-sample net PnL")
    lines.append("")
    lines.append(_md(oos_sorted[cols].head(10)))
    lines.append("")
    best = ranked.iloc[0]
    lines.append("## Best pick by robust score")
    lines.append("")
    lines.append(f"**{best['name']}** ({best['family']})")
    lines.append("")
    lines.append(
        f"- Full: trades={int(best['trades'])}, win%={best['win_pct']}, net=Rs.{best['net_pnl']:.2f}, "
        f"PF={best['pf']}, max DD=Rs.{best['max_dd']:.2f}"
    )
    lines.append(
        f"- In-sample: trades={int(best['trades_is'])}, net=Rs.{best['net_is']:.2f}, PF={best['pf_is']} | "
        f"Out-of-sample: trades={int(best['trades_oos'])}, net=Rs.{best['net_oos']:.2f}, PF={best['pf_oos']}"
    )
    lines.append("")
    lines.append("## Caveats")
    lines.append(
        "- Proxy PnL (spot move * delta), not real option prices. Expiry/weekly theta, IV crush and "
        "option slippage are not modelled. Forward paper test is required before any live use."
    )
    lines.append(
        "- Many parameter combinations were tested, so the top pick can be partly lucky (data mining). "
        "Prefer strategies that are positive in both IS and OOS and across multiple years."
    )
    lines.append("")
    path.write_text("\n".join(lines), encoding="utf-8")


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--split", default="2024-12-31", help="In-sample end date (YYYY-MM-DD)")
    parser.add_argument("--min-trades", type=int, default=80)
    parser.add_argument("--family", default="", help="Only run one strategy family, e.g. ORB")
    parser.add_argument("--max-combos", type=int, default=0, help="Limit combos (smoke test only)")
    parser.add_argument("--start", default="", help="Start date YYYY-MM-DD (inclusive)")
    parser.add_argument("--end", default="", help="End date YYYY-MM-DD (inclusive)")
    parser.add_argument("--days", type=int, default=0, help="Last N trading days (overrides --start)")
    args = parser.parse_args()

    print(f"WARNING: {SYNTHETIC_PREMIUM_WARNING}", flush=True)
    t0 = time.time()
    df = load_market_data(DATA_CSV)
    feat = build_features(df)
    print(
        f"Loaded {feat.n} bars | {len(feat.day_slices)} days | "
        f"{feat.dates[0]} -> {feat.dates[-1]} | features {time.time() - t0:.1f}s",
        flush=True,
    )
    setups = build_suite(feat, args.family or None)
    fam = (args.family or "").strip().upper()
    if fam in ("", "DAILY", "ALL"):
        setups = setups + build_daily_suite(feat)
    if args.max_combos > 0:
        setups = setups[: args.max_combos]
    print(f"Running {len(setups)} strategy combinations...", flush=True)

    rows: list[dict] = []
    for idx, setup in enumerate(setups, start=1):
        trades = simulate(
            feat,
            setup.long_sig, setup.short_sig,
            setup.stop_long, setup.stop_short,
            rr=setup.rr,
            exit_long=setup.exit_long, exit_short=setup.exit_short,
            cutoff_min=setup.cutoff_min,
            start_min=getattr(setup, "start_min", START_MIN),
            vol_filter=setup.vol_filter,
        )
        if args.days or args.start or args.end:
            all_days = sorted({str(d) for d in feat.dates})
            start_date = args.start
            if args.days and not start_date:
                start_date = all_days[-args.days] if args.days < len(all_days) else all_days[0]
            end_date = args.end or all_days[-1]
            trades = [t for t in trades if (not start_date or t["date"] >= start_date) and (not end_date or t["date"] <= end_date)]
        rows.append(_row(idx, setup, trades, args.split))
        if idx % 20 == 0 or idx == len(setups):
            print(f"  {idx}/{len(setups)} done ({time.time() - t0:.1f}s)", flush=True)

    out = pd.DataFrame(rows)
    RESULTS_DIR.mkdir(parents=True, exist_ok=True)
    out.to_csv(RESULTS_DIR / "all_combos.csv", index=False)

    ranked, eligible, note = _rank(out, args.min_trades)
    ranked.to_csv(RESULTS_DIR / "ranked_candidates.csv", index=False)
    _write_report(RESULTS_DIR / "ranking_report.md", out, ranked, note, args.split, time.time() - t0)

    print("\n" + note)
    show = [
        "name", "trades", "win_pct", "net_pnl", "pf", "max_dd",
        "trades_is", "net_is", "trades_oos", "net_oos", "pf_oos", "robust_score",
    ]
    print(ranked[show].head(15).to_string(index=False))
    print(f"\nSaved: {RESULTS_DIR / 'all_combos.csv'}")
    print(f"Saved: {RESULTS_DIR / 'ranked_candidates.csv'}")
    print(f"Saved: {RESULTS_DIR / 'ranking_report.md'}")
    print(f"Total time: {time.time() - t0:.1f}s")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
