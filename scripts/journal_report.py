"""Trade journal summary report.

Usage (from project root):
    python scripts/journal_report.py
    python scripts/journal_report.py --date 2026-12-16
    python scripts/journal_report.py --file path/to/trades_journal.csv
"""
from __future__ import annotations

import argparse
import csv
from collections import defaultdict
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
DEFAULT_FILE = ROOT / "trades_journal.csv"


def load_trades(path: Path) -> list[dict]:
    """Read journal rows. Bad rows (bad numbers, missing fields) are skipped."""
    if not path.is_file():
        return []
    rows: list[dict] = []
    with path.open("r", encoding="utf-8", newline="") as fh:
        for raw in csv.DictReader(fh):
            try:
                pnl = float(raw.get("pnl", ""))
                qty = int(float(raw.get("quantity", 0) or 0))
            except (TypeError, ValueError):
                continue
            rows.append(
                {
                    "session_date": str(raw.get("session_date", "") or ""),
                    "strategy": str(raw.get("strategy", "") or ""),
                    "direction": str(raw.get("direction", "") or ""),
                    "trading_symbol": str(raw.get("trading_symbol", "") or ""),
                    "quantity": qty,
                    "entry_option_price": float(raw.get("entry_option_price") or 0),
                    "exit_option_price": float(raw.get("exit_option_price") or 0),
                    "pnl": pnl,
                    "exit_reason": str(raw.get("exit_reason", "") or ""),
                }
            )
    return rows


def summarize(rows: list[dict]) -> dict:
    n = len(rows)
    if n == 0:
        return {"trades": 0, "wins": 0, "win_rate": 0.0, "net_pnl": 0.0, "avg_pnl": 0.0, "best": 0.0, "worst": 0.0}
    pnls = [r["pnl"] for r in rows]
    wins = sum(1 for p in pnls if p > 0)
    return {
        "trades": n,
        "wins": wins,
        "win_rate": round(100.0 * wins / n, 1),
        "net_pnl": round(sum(pnls), 2),
        "avg_pnl": round(sum(pnls) / n, 2),
        "best": round(max(pnls), 2),
        "worst": round(min(pnls), 2),
    }


def format_summary(label: str, s: dict) -> str:
    return (
        f"{label:12s} | trades={s['trades']} | wins={s['wins']} | win%={s['win_rate']} | "
        f"net=Rs.{s['net_pnl']:.2f} | avg=Rs.{s['avg_pnl']:.2f} | best=Rs.{s['best']:.2f} | worst=Rs.{s['worst']:.2f}"
    )


def build_report(rows: list[dict], date_filter: str = "") -> str:
    if date_filter:
        rows = [r for r in rows if r["session_date"] == date_filter]
    lines = [f"Trade journal report | rows={len(rows)}" + (f" | date={date_filter}" if date_filter else "")]
    if not rows:
        lines.append("No trades found.")
        return "\n".join(lines)
    lines.append(format_summary("OVERALL", summarize(rows)))

    by_day: dict[str, list[dict]] = defaultdict(list)
    by_strat: dict[str, list[dict]] = defaultdict(list)
    for r in rows:
        by_day[r["session_date"]].append(r)
        by_strat[r["strategy"] or "?"].append(r)

    lines.append("")
    lines.append("By day:")
    for day in sorted(by_day):
        lines.append("  " + format_summary(day, summarize(by_day[day])))
    lines.append("")
    lines.append("By strategy:")
    for strat in sorted(by_strat):
        lines.append("  " + format_summary(strat, summarize(by_strat[strat])))
    return "\n".join(lines)


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--file", default=str(DEFAULT_FILE))
    parser.add_argument("--date", default="")
    args = parser.parse_args()
    rows = load_trades(Path(args.file))
    print(build_report(rows, args.date))


if __name__ == "__main__":
    main()
