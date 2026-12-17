"""Summarize completed paper-trading sessions.

Usage:
    python scripts/paper_session_summary.py
"""
import csv
import os
import re
from collections import defaultdict
from pathlib import Path

BASE = Path(__file__).resolve().parent.parent
FILE = Path(os.getenv("PAPER_SESSIONS_FILE", str(BASE / "paper_sessions.csv")))

REQUIRED_FIELDS = ["session_date", "strategy", "mode", "session_status", "trades", "gross_pnl", "charges", "net_pnl"]
DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")


def _is_number(v) -> bool:
    try:
        float(v)
        return True
    except (TypeError, ValueError):
        return False


def load_sessions():
    warnings = []
    valid = []
    invalid = []
    if not FILE.is_file():
        return valid, invalid, warnings
    with FILE.open(newline="", encoding="utf-8") as fh:
        reader = csv.DictReader(fh)
        for idx, row in enumerate(reader, start=2):
            # validate required fields
            ok = True
            for f in REQUIRED_FIELDS:
                if row.get(f) in (None, ""):
                    ok = False
                    break
            if ok and not DATE_RE.match(str(row.get("session_date"))):
                ok = False
            if ok and str(row.get("mode")) != "PAPER":
                ok = False
            if ok and str(row.get("session_status")) != "completed":
                ok = False
            for f in ("trades", "gross_pnl", "charges", "net_pnl"):
                if not _is_number(row.get(f)):
                    ok = False
                    break
            if not ok:
                invalid.append((idx, row))
                warnings.append(f"Row {idx}: invalid/incomplete record skipped.")
                continue
            valid.append(row)

    # distinct by (date, strategy, mode); detect duplicates/conflicts
    groups = defaultdict(list)
    for r in valid:
        groups[(r["session_date"], r["strategy"], r["mode"])].append(r)

    distinct = []
    for key, rows in groups.items():
        if len(rows) == 1:
            distinct.append(rows[0])
            continue
        # check if all identical core values
        sigs = set((r.get("trades"), r.get("gross_pnl"), r.get("charges"), r.get("net_pnl"), r.get("halted_reason")) for r in rows)
        if len(sigs) == 1:
            distinct.append(rows[0])
            warnings.append(f"Duplicate identical record for {key}; counted once.")
        else:
            warnings.append(f"Conflicting records for {key}; excluded from performance.")
            # exclude all conflicting

    distinct.sort(key=lambda r: r["session_date"])
    return distinct, invalid, warnings


def main() -> None:
    distinct, invalid, warnings = load_sessions()
    print(f"Valid completed sessions: {len(distinct)}")
    nets = [float(r["net_pnl"]) for r in distinct]
    print(f"Cumulative net P&L: Rs.{sum(nets):.2f}")
    if nets:
        wins = sum(1 for n in nets if n > 0)
        print(f"Winning sessions: {wins}/{len(nets)} ({100*wins/len(nets):.1f}%)")
        cum = 0.0
        peak = 0.0
        max_dd = 0.0
        for n in nets:
            cum += n
            peak = max(peak, cum)
            max_dd = max(max_dd, peak - cum)
        print(f"Max drawdown: Rs.{max_dd:.2f}")
    print(f"Progress to 20 sessions: {len(distinct)}/20")
    if warnings:
        print("\nData-integrity warnings:")
        for w in warnings:
            print(" -", w)
    if invalid:
        print(f"\nInvalid rows excluded: {len(invalid)}")


if __name__ == "__main__":
    main()