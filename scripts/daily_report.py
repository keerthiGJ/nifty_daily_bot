"""Daily analytics report for the Nifty bot trade journal.

Usage:
    python scripts/daily_report.py            # all history
    python scripts/daily_report.py 2026-12-17 # single session date
"""
from __future__ import annotations

import csv
import sys
from collections import defaultdict
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from bot import main as _main  # noqa: E402  (for JOURNAL_FIELDS only)


def load_rows(path: Path) -> list[dict]:
    if not path.is_file():
        return []
    with path.open(newline="", encoding="utf-8") as fh:
        return [r for r in csv.DictReader(fh)]


def _f(v, default=0.0):
    try:
        return float(v)
    except (TypeError, ValueError):
        return default


def summarize(rows: list[dict]) -> None:
    if not rows:
        print("No trades found.")
        return
    pnls = [_f(r.get("pnl")) for r in rows]
    wins = [p for p in pnls if p > 0]
    losses = [p for p in pnls if p <= 0]
    gross_profit = sum(wins)
    gross_loss = abs(sum(losses))
    pf = (gross_profit / gross_loss) if gross_loss > 0 else float("inf")
    print(f"Trades: {len(rows)}  Wins: {len(wins)}  Losses: {len(losses)}")
    print(f"Win rate: {len(wins)/len(rows)*100:.1f}%")
    print(f"Net PnL: Rs.{sum(pnls):.2f}  Gross profit: Rs.{gross_profit:.2f}  Gross loss: Rs.{gross_loss:.2f}")
    print(f"Profit factor: {pf:.3f}  Avg win: Rs.{(sum(wins)/len(wins) if wins else 0):.2f}  Avg loss: Rs.{(sum(losses)/len(losses) if losses else 0):.2f}")

    by_strat = defaultdict(list)
    by_dow = defaultdict(list)
    by_hour = defaultdict(list)
    for r in rows:
        by_strat[r.get("strategy", "?")].append(_f(r.get("pnl")))
        sd = r.get("session_date", "")
        try:
            from datetime import datetime
            dow = datetime.strptime(sd, "%Y-%m-%d").strftime("%a")
        except ValueError:
            dow = "?"
        by_dow[dow].append(_f(r.get("pnl")))
        et = r.get("entry_time", "")
        hour = et.split(":")[0] if et else "?"
        by_hour[hour].append(_f(r.get("pnl")))

    print("\nBy strategy:")
    for k, v in sorted(by_strat.items()):
        w = sum(1 for p in v if p > 0)
        print(f"  {k}: n={len(v)} win={w} net=Rs.{sum(v):.2f}")

    print("\nBy day of week:")
    for k, v in sorted(by_dow.items()):
        w = sum(1 for p in v if p > 0)
        print(f"  {k}: n={len(v)} win={w} net=Rs.{sum(v):.2f}")

    print("\nBy entry hour:")
    for k in sorted(by_hour):
        v = by_hour[k]
        w = sum(1 for p in v if p > 0)
        print(f"  {k}: n={len(v)} win={w} net=Rs.{sum(v):.2f}")


def main() -> int:
    journal = ROOT / "trades_journal.csv"
    rows = load_rows(journal)
    if len(sys.argv) > 1:
        target = sys.argv[1]
        rows = [r for r in rows if r.get("session_date") == target]
    summarize(rows)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())