"""Summarize completed paper-trading sessions.

Usage:
    python scripts/paper_session_summary.py
"""
import csv
from pathlib import Path

BASE = Path(__file__).resolve().parent.parent
FILE = BASE / "paper_sessions.csv"


def main() -> None:
    if not FILE.is_file():
        print("No paper_sessions.csv found yet.")
        return
    rows = list(csv.DictReader(FILE.open(encoding="utf-8")))
    print(f"Completed paper sessions: {len(rows)}")
    nets = [float(r.get("net_pnl") or 0) for r in rows]
    print(f"Cumulative net P&L: Rs.{sum(nets):.2f}")
    if nets:
        wins = sum(1 for n in nets if n > 0)
        print(f"Winning sessions: {wins}/{len(nets)} ({100*wins/len(nets):.1f}%)")
        # max drawdown on cumulative
        cum = 0.0
        peak = 0.0
        max_dd = 0.0
        for n in nets:
            cum += n
            peak = max(peak, cum)
            max_dd = max(max_dd, peak - cum)
        print(f"Max drawdown: Rs.{max_dd:.2f}")
    for r in rows[-5:]:
        print(r)


if __name__ == "__main__":
    main()