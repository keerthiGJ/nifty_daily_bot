"""Account-level daily loss cap across Renko/ORB processes.

Regression: each process used only its own state realized_pnl, so two
processes could together lose up to ~2x DAILY_TOTAL_MAX_LOSS.
_combined_daily_realized must fold in the shared trade journal.
"""
from __future__ import annotations

import csv
from unittest import mock

from bot import main as bot_main


def _write_journal(path, rows):
    with path.open("w", newline="", encoding="utf-8") as fh:
        writer = csv.DictWriter(fh, fieldnames=bot_main.JOURNAL_FIELDS)
        writer.writeheader()
        for row in rows:
            writer.writerow({k: row.get(k, "") for k in bot_main.JOURNAL_FIELDS})


def test_other_process_loss_counts(tmp_path):
    journal = tmp_path / "trades_journal.csv"
    _write_journal(journal, [
        {"session_date": "2026-12-18", "strategy": "ORB", "pnl": "-3500", "gross_pnl": "-3400", "charges": "100"},
    ])
    with mock.patch.object(bot_main, "TRADE_JOURNAL_FILE", journal):
        # This process lost nothing itself; account is still -3500.
        assert bot_main._combined_daily_realized(0.0, "2026-12-18") == -3500.0


def test_own_loss_not_double_counted(tmp_path):
    journal = tmp_path / "trades_journal.csv"
    _write_journal(journal, [
        {"session_date": "2026-12-18", "strategy": "Renko", "pnl": "-3500", "gross_pnl": "-3400", "charges": "100"},
    ])
    with mock.patch.object(bot_main, "TRADE_JOURNAL_FILE", journal):
        assert bot_main._combined_daily_realized(-3500.0, "2026-12-18") == -3500.0


def test_both_processes_sum_via_journal(tmp_path):
    journal = tmp_path / "trades_journal.csv"
    _write_journal(journal, [
        {"session_date": "2026-12-18", "strategy": "Renko", "pnl": "-3000", "gross_pnl": "-2900", "charges": "100"},
        {"session_date": "2026-12-18", "strategy": "ORB", "pnl": "-2500", "gross_pnl": "-2400", "charges": "100"},
        {"session_date": "2026-12-17", "strategy": "ORB", "pnl": "-9999", "gross_pnl": "-9899", "charges": "100"},
    ])
    with mock.patch.object(bot_main, "TRADE_JOURNAL_FILE", journal):
        # -5500 today breaches the Rs.5,000 account cap even though this
        # process alone only lost -3000.
        assert bot_main._combined_daily_realized(-3000.0, "2026-12-18") == -5500.0


def test_missing_journal_falls_back_to_own(tmp_path):
    with mock.patch.object(bot_main, "TRADE_JOURNAL_FILE", tmp_path / "nope.csv"):
        assert bot_main._combined_daily_realized(-1234.0, "2026-12-18") == -1234.0
        assert bot_main._combined_daily_realized(500.0, "2026-12-18") == 0.0
