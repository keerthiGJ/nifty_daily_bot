"""bot.main helper functions: strategy schedule, bar hygiene, journal, instance lock, signal handler.

Test IDs: MH-*.
"""
from __future__ import annotations

import csv
import os
from datetime import date, datetime
from zoneinfo import ZoneInfo

import pandas as pd
import pytest

from bot import main
from bot.state_manager import OpenPosition

IST = ZoneInfo("Asia/Kolkata")


def dt(y, m, d, hh=10, mm=0, ss=0):
    return datetime(y, m, d, hh, mm, ss, tzinfo=IST)


class TestSchedule:
    @pytest.mark.parametrize(
        "day,mode,expected",
        [
            (dt(2026, 12, 14), "RENKO_BB", ("Renko", True)),            # Mon
            (dt(2026, 12, 15), "RENKO_BB", ("Renko", True)),            # Tue
            (dt(2026, 12, 16), "RENKO_BB", ("BollingerBands", True)),   # Wed
            (dt(2026, 12, 17), "RENKO_BB", ("Renko", True)),            # Thu
            (dt(2026, 12, 18), "RENKO_BB", ("Renko", True)),            # Fri
            (dt(2026, 12, 19), "RENKO_BB", ("WEEKEND", False)),         # Sat
            (dt(2026, 12, 20), "RENKO_BB", ("WEEKEND", False)),         # Sun
            (dt(2026, 12, 14), "ORB_SCHED", ("ORB", True)),
            (dt(2026, 12, 16), "ORB_SCHED", ("NO_TRADE_DAY", False)),
            (dt(2026, 12, 19), "ORB_SCHED", ("WEEKEND", False)),
        ],
    )
    def test_MH01_active_strategy(self, monkeypatch, day, mode, expected):
        monkeypatch.setattr(main, "STRATEGY_MODE", mode)
        assert main._active_strategy_for_today(day) == expected


class TestBars:
    def _bars(self, last="2026-12-17 10:05:00", n=5):
        end = pd.Timestamp(last)
        ts = [end - pd.Timedelta(minutes=i) for i in range(n - 1, -1, -1)]
        return pd.DataFrame({"timestamp": ts, "open": 1.0, "high": 1.0, "low": 1.0, "close": 1.0})

    def test_MH10_drop_forming_bar_keeps_only_closed(self):
        df = self._bars(last="2026-12-17 10:05:00")
        out = main._drop_forming_bar(df, dt(2026, 12, 17, 10, 5, 30))  # 10:05 bar still forming
        assert out["timestamp"].max() == pd.Timestamp("2026-12-17 10:04:00")

    def test_MH11_drop_forming_bar_at_minute_boundary(self):
        df = self._bars(last="2026-12-17 10:05:00")
        out = main._drop_forming_bar(df, dt(2026, 12, 17, 10, 6, 0))
        assert out["timestamp"].max() == pd.Timestamp("2026-12-17 10:05:00")

    def test_MH12_drop_forming_bar_empty_and_none(self):
        assert main._drop_forming_bar(None, dt(2026, 12, 17)) is None
        empty = pd.DataFrame(columns=["timestamp"])
        assert main._drop_forming_bar(empty, dt(2026, 12, 17)).empty

    def test_MH13_data_age(self):
        df = self._bars(last="2026-12-17 10:04:00")
        assert main._data_age_seconds(df, dt(2026, 12, 17, 10, 5, 30)) == 90.0

    def test_MH14_data_age_empty_is_infinite(self):
        assert main._data_age_seconds(None, dt(2026, 12, 17)) == float("inf")
        assert main._data_age_seconds(pd.DataFrame(columns=["timestamp"]), dt(2026, 12, 17)) == float("inf")

    def test_MH15_stale_threshold_constant(self):
        assert main.STALE_DATA_MAX_AGE_SECONDS == 150.0

    def test_MH16_contract_from_pos(self):
        pos = OpenPosition(strategy="Renko", direction="LONG", option_type="CE", trading_symbol="S", security_id=7,
                           strike=100.0, expiry="2026-12-29", lots=1, lot_size=65, quantity=65,
                           entry_option_price=1.0, entry_underlying=1.0, stop_underlying=1.0, target_underlying=1.0)
        c = main._contract_from_pos(pos)
        assert c.expiry == date(2026, 12, 29) and c.security_id == 7 and c.lot_size == 65 and c.option_type == "CE"


class TestJournal:
    @pytest.fixture(autouse=True)
    def journal(self, tmp_path, monkeypatch):
        self.path = tmp_path / "trades.csv"
        monkeypatch.setattr(main, "TRADE_JOURNAL_FILE", self.path)

    def _row(self, **kw):
        base = {k: "" for k in main.JOURNAL_FIELDS}
        base.update(session_date="2026-12-17", pnl="100", gross_pnl="120", charges="20", strategy="Renko")
        base.update(kw)
        return base

    def _read(self):
        with self.path.open(newline="", encoding="utf-8") as fh:
            return list(csv.DictReader(fh))

    def test_MH20_creates_file_with_header_and_appends(self):
        main._append_trade_journal(self._row())
        main._append_trade_journal(self._row(pnl="-5"))
        rows = self._read()
        assert len(rows) == 2 and rows[1]["pnl"] == "-5"
        assert list(rows[0].keys()) == main.JOURNAL_FIELDS

    def test_MH21_unknown_keys_ignored_missing_keys_blank(self):
        main._append_trade_journal({"pnl": 1, "junk": "x"})
        row = self._read()[0]
        assert row["pnl"] == "1" and row["strategy"] == "" and "junk" not in row

    def test_MH22_old_header_is_migrated_without_losing_rows(self):
        self.path.write_text("exit_time,session_date,pnl\n2026-12-16 15:00:00,2026-12-16,55\n", encoding="utf-8")
        main._append_trade_journal(self._row(pnl="7"))
        rows = self._read()
        assert [r["pnl"] for r in rows] == ["55", "7"]
        assert list(rows[0].keys()) == main.JOURNAL_FIELDS and rows[0]["gross_pnl"] == ""

    def test_MH23_unwritable_journal_never_raises(self, monkeypatch, tmp_path):
        d = tmp_path / "is_a_dir.csv"
        d.mkdir()
        monkeypatch.setattr(main, "TRADE_JOURNAL_FILE", d)
        main._append_trade_journal(self._row())  # must swallow the error

    def test_MH24_totals_for_date(self):
        main._append_trade_journal(self._row(pnl="100", gross_pnl="130", charges="30"))
        main._append_trade_journal(self._row(pnl="-50", gross_pnl="-20", charges="30"))
        main._append_trade_journal(self._row(session_date="2026-12-16", pnl="999", gross_pnl="999"))
        t = main._journal_totals_for_date("2026-12-17")
        assert t == {"gross": 110.0, "charges": 60.0, "net": 50.0}

    def test_MH25_totals_missing_file_and_bad_numbers(self):
        assert main._journal_totals_for_date("2026-12-17") == {"gross": 0.0, "charges": 0.0, "net": 0.0}
        self.path.write_text(
            "exit_time,session_date,pnl,gross_pnl,charges\n,2026-12-17,abc,1,1\n,2026-12-17,10,12,2\n", encoding="utf-8")
        assert main._journal_totals_for_date("2026-12-17")["net"] == 10.0

    def test_MH26_gross_falls_back_to_pnl_for_legacy_rows(self):
        self.path.write_text("exit_time,session_date,pnl\n,2026-12-17,40\n", encoding="utf-8")
        t = main._journal_totals_for_date("2026-12-17")
        assert t["gross"] == 40.0 and t["net"] == 40.0


class TestInstanceLock:
    @pytest.fixture(autouse=True)
    def lock(self, tmp_path, monkeypatch):
        self.lock = tmp_path / "bot_test.lock"
        monkeypatch.setattr(main, "LOCK_FILE", self.lock)
        monkeypatch.setattr(main, "_LOCK_FD", None)
        monkeypatch.setattr(main.atexit, "register", lambda *a, **k: None)
        yield
        main._release_instance_lock()

    def test_MH30_acquire_writes_pid_and_release_cleans_up(self):
        assert main._acquire_instance_lock() is True
        assert self.lock.read_text().strip() == str(os.getpid())
        main._release_instance_lock()
        assert not self.lock.exists() and not main._os_lock_path().exists()

    def test_MH31_stale_pid_file_is_replaced(self):
        self.lock.write_text("999999", encoding="utf-8")  # no such process
        assert main._acquire_instance_lock() is True
        assert self.lock.read_text().strip() == str(os.getpid())

    def test_MH32_live_foreign_pid_blocks_second_instance(self, monkeypatch):
        self.lock.write_text(str(os.getppid()), encoding="utf-8")
        monkeypatch.setattr(main, "_pid_alive", lambda pid: True)
        assert main._acquire_instance_lock() is False
        assert self.lock.read_text().strip() == str(os.getppid())  # untouched

    def test_MH33_garbage_pid_file_treated_as_stale(self):
        self.lock.write_text("not-a-number", encoding="utf-8")
        assert main._acquire_instance_lock() is True

    @pytest.mark.skipif(os.name == "nt", reason="uses fcntl semantics")
    def test_MH34_os_level_lock_blocks_second_holder(self):
        assert main._acquire_instance_lock() is True
        fd2 = os.open(str(main._os_lock_path()), os.O_RDWR | os.O_CREAT)
        try:
            assert main._os_lock_acquire(fd2) is False
        finally:
            os.close(fd2)

    @pytest.mark.parametrize("pid,expected", [(0, False), (-5, False), (999999, False)])
    def test_MH35_pid_alive_negative_cases(self, pid, expected):
        assert main._pid_alive(pid) is expected

    def test_MH36_own_pid_is_alive(self):
        assert main._pid_alive(os.getpid()) is True


class TestSignalAndFlags:
    def test_MH40_signal_handler_sets_stop_flag(self, monkeypatch):
        monkeypatch.setattr(main, "STOP_REQUESTED", False)
        main._on_signal(15, None)
        assert main.STOP_REQUESTED is True and main._stop_requested() is True

    def test_MH41_stop_flag_file_requests_stop(self, tmp_path, monkeypatch):
        flag = tmp_path / "stop.flag"
        monkeypatch.setattr(main, "STOP_FLAG_FILE", flag)
        monkeypatch.setattr(main, "STOP_REQUESTED", False)
        assert main._stop_requested() is False
        flag.write_text("1")
        assert main._stop_requested() is True


class TestPaperSessionSummary:
    def test_append_paper_session_summary_writes_row(self, tmp_path, monkeypatch):
        monkeypatch.setattr(main, "PAPER_SESSIONS_FILE", tmp_path / "paper_sessions.csv")
        from bot.state_manager import StateManager
        sm = StateManager(tmp_path / "s.json", "2026-12-17", live_trading=False)
        main._append_paper_session_summary("2026-12-17", "Renko", sm, {"gross": 100.0, "charges": 5.0})
        p = tmp_path / "paper_sessions.csv"
        assert p.is_file()
        rows = list(csv.DictReader(p.open(encoding="utf-8")))
        assert len(rows) == 1
        assert rows[0]["session_date"] == "2026-12-17"
        assert rows[0]["mode"] == "PAPER"

    def test_idempotent_session_write(self, tmp_path, monkeypatch):
        monkeypatch.setattr(main, "PAPER_SESSIONS_FILE", tmp_path / "paper_sessions.csv")
        from bot.state_manager import StateManager
        sm = StateManager(tmp_path / "s.json", "2026-12-17", live_trading=False)
        main._append_paper_session_summary("2026-12-17", "Renko", sm, {"gross": 100.0, "charges": 5.0})
        main._append_paper_session_summary("2026-12-17", "Renko", sm, {"gross": 100.0, "charges": 5.0})
        p = tmp_path / "paper_sessions.csv"
        rows = list(__import__("csv").DictReader(p.open(encoding="utf-8")))
        assert len(rows) == 1

    def test_conflicting_session_not_overwritten(self, tmp_path, monkeypatch):
        monkeypatch.setattr(main, "PAPER_SESSIONS_FILE", tmp_path / "paper_sessions.csv")
        from bot.state_manager import StateManager
        sm = StateManager(tmp_path / "s.json", "2026-12-17", live_trading=False)
        main._append_paper_session_summary("2026-12-17", "Renko", sm, {"gross": 100.0, "charges": 5.0})
        sm2 = StateManager(tmp_path / "s2.json", "2026-12-17", live_trading=False)
        # change realized pnl by setting state
        sm2.state.realized_pnl = 999.0
        main._append_paper_session_summary("2026-12-17", "Renko", sm2, {"gross": 200.0, "charges": 5.0})
        p = tmp_path / "paper_sessions.csv"
        rows = list(__import__("csv").DictReader(p.open(encoding="utf-8")))
        assert len(rows) == 1
