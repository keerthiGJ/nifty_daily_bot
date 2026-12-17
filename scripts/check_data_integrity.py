"""Check trade journal and paper session summary consistency.

Usage:
    python scripts/check_data_integrity.py
"""
import csv
from collections import Counter
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
JOURNAL = ROOT / "trades_journal.csv"
SESSIONS = ROOT / "paper_sessions.csv"


def main() -> None:
    # Journal checks
    journal_rows = []
    if JOURNAL.is_file():
        with JOURNAL.open(newline="", encoding="utf-8") as fh:
            journal_rows = list(csv.DictReader(fh))
    print(f"Trade journal rows: {len(journal_rows)}")
    ids = [r.get("order_id") for r in journal_rows]
    dup = [k for k, v in Counter(ids).items() if v > 1 and k]
    if dup:
        print("Duplicate order_id in journal:", dup)
    else:
        print("No duplicate order_id in journal.")

    # Session checks
    session_rows = []
    if SESSIONS.is_file():
        with SESSIONS.open(newline="", encoding="utf-8") as fh:
            session_rows = list(csv.DictReader(fh))
    print(f"Paper session rows: {len(session_rows)}")
    keys = [(r.get("session_date"), r.get("strategy"), r.get("mode")) for r in session_rows]
    dupk = [k for k, v in Counter(keys).items() if v > 1]
    if dupk:
        print("Duplicate session keys:", dupk)
    else:
        print("No duplicate session keys.")


if __name__ == "__main__":
    main()