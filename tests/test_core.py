"""Unit tests for state backup, log rotation, loss breaker, Renko anchor, journal report, token manager, watchdog helpers."""
from __future__ import annotations

import base64
import csv
import io
import json
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from bot import log_utils  # noqa: E402
from bot import renko  # noqa: E402
from bot import state_manager  # noqa: E402
from bot import token_manager  # noqa: E402
from scripts import journal_report, preopen_check, run_bot_watchdog  # noqa: E402
from bot.state_manager import OpenPosition, StateManager, daily_loss_breached  # noqa: E402
from bot.strategies import ORBEngine, RenkoEngine  # noqa: E402
from bot import ui  # noqa: E402
from bot import main  # noqa: E402
from bot.log_utils import file_lock  # noqa: E402
from pathlib import Path  # noqa: E402


def sample_pos(**over):
    data = dict(
        strategy="Renko", direction="LONG", option_type="CE",
        trading_symbol="NIFTY-Dec2026-25700-CE", security_id=64062,
        strike=25700.0, expiry="2026-12-29", lots=1, lot_size=65,
        quantity=65, entry_option_price=317.0, entry_underlying=25719.5,
        stop_underlying=25705.0, target_underlying=25866.0,
        entry_time="09:55:01", order_id="PAPER-1",
    )
    data.update(over)
    return OpenPosition(**data)


class StateBackupTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.path = Path(self.tmp.name) / "bot_state.json"

    def test_backup_restores_after_corrupt_main_file(self):
        sm = StateManager(self.path, "2026-12-16")
        sm.set_open_position(sample_pos())
        sm.set_open_position(sample_pos(entry_option_price=318.0))  # second save puts first pos in backup
        self.assertTrue(sm.backup_path.is_file())
        self.path.write_text("{corrupt", encoding="utf-8")
        sm2 = StateManager(self.path, "2026-12-16")
        pos = sm2.get_open_position()
        self.assertIsNotNone(pos)
        self.assertEqual(pos.trading_symbol, "NIFTY-Dec2026-25700-CE")
        # Main file is restored and valid again.
        self.assertIsInstance(json.loads(self.path.read_text(encoding="utf-8")), dict)

    def test_both_files_missing_or_bad_gives_fresh_state(self):
        sm = StateManager(self.path, "2026-12-16")
        self.path.write_text("garbage", encoding="utf-8")
        sm.backup_path.write_text("garbage too", encoding="utf-8")
        sm2 = StateManager(self.path, "2026-12-16")
        self.assertIsNone(sm2.get_open_position())
        self.assertEqual(sm2.state.trades_completed, 0)

    def test_old_position_dict_without_sl_order_id_loads(self):
        old = sample_pos()
        data = state_manager.asdict(old)
        data.pop("sl_order_id", None)
        sm = StateManager(self.path, "2026-12-16")
        sm.state.open_position = data
        sm._save(sm.state)
        loaded = StateManager(self.path, "2026-12-16").get_open_position()
        self.assertEqual(loaded.sl_order_id, "")

    def test_sl_order_id_round_trip(self):
        sm = StateManager(self.path, "2026-12-16")
        sm.set_open_position(sample_pos(sl_order_id="SL123"))
        self.assertEqual(StateManager(self.path, "2026-12-16").get_open_position().sl_order_id, "SL123")

    def test_different_session_date_starts_fresh(self):
        sm = StateManager(self.path, "2026-12-16")
        sm.set_open_position(sample_pos())
        sm2 = StateManager(self.path, "2026-12-17")
        self.assertIsNone(sm2.get_open_position())


class DailyLossBreakerTests(unittest.TestCase):
    def test_disabled_when_limit_zero_or_negative(self):
        self.assertFalse(daily_loss_breached(-99999, -99999, 0))
        self.assertFalse(daily_loss_breached(-99999, -99999, -5))

    def test_realized_plus_unrealized_breach(self):
        self.assertTrue(daily_loss_breached(-2000, -1000, 3000))
        self.assertTrue(daily_loss_breached(-3500, 0, 3000))

    def test_below_limit_or_profit_no_breach(self):
        self.assertFalse(daily_loss_breached(-2000, -999, 3000))
        self.assertFalse(daily_loss_breached(500, -100, 3000))

    def test_bad_numbers_do_not_raise(self):
        self.assertFalse(daily_loss_breached("x", None, 3000))
        self.assertFalse(daily_loss_breached(0, 0, "bad"))


class RotateLogTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.log = Path(self.tmp.name) / "bot.log"

    def test_small_log_not_rotated(self):
        self.log.write_text("small", encoding="utf-8")
        self.assertFalse(log_utils.rotate_log(self.log, 1000))
        self.assertTrue(self.log.is_file())
        self.assertFalse((Path(self.tmp.name) / "bot.log.1").exists())

    def test_large_log_rotated_and_old_kept(self):
        (Path(self.tmp.name) / "bot.log.1").write_text("old1", encoding="utf-8")
        (Path(self.tmp.name) / "bot.log.2").write_text("old2", encoding="utf-8")
        self.log.write_text("x" * 2000, encoding="utf-8")
        self.assertTrue(log_utils.rotate_log(self.log, 1000, backups=2))
        self.assertFalse(self.log.exists())
        self.assertEqual((Path(self.tmp.name) / "bot.log.1").read_text(encoding="utf-8"), "x" * 2000)
        self.assertEqual((Path(self.tmp.name) / "bot.log.2").read_text(encoding="utf-8"), "old1")
        self.assertFalse((Path(self.tmp.name) / "bot.log.3").exists())

    def test_missing_file_returns_false(self):
        self.assertFalse(log_utils.rotate_log(self.log, 1000))


class RenkoAnchorTests(unittest.TestCase):
    def test_default_anchor_uses_first_close(self):
        closes = [1003.0 + 10.0 * i for i in range(30)]
        st = renko.build_renko_bricks(closes, renko.RenkoConfig(box_size=10, min_bricks_for_signal=1))
        self.assertEqual(st.close, 1293.0)

    def test_grid_anchor_snaps_base_to_box_multiple(self):
        closes = [1003.0 + 10.0 * i for i in range(30)]
        st = renko.build_renko_bricks(closes, renko.RenkoConfig(box_size=10, min_bricks_for_signal=1, anchor="grid"))
        self.assertEqual(st.close, 1290.0)

    def test_engine_passes_anchor_to_config(self):
        eng = RenkoEngine(anchor="grid")
        self.assertEqual(eng.config.anchor, "grid")
        self.assertEqual(RenkoEngine().config.anchor, "first_close")


class JournalReportTests(unittest.TestCase):
    def test_summary_and_bad_rows_skipped(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "journal.csv"
            with path.open("w", encoding="utf-8", newline="") as fh:
                w = csv.DictWriter(fh, fieldnames=["session_date", "strategy", "quantity", "pnl", "exit_reason"])
                w.writeheader()
                w.writerow({"session_date": "2026-12-16", "strategy": "Renko", "quantity": "65", "pnl": "100", "exit_reason": "TARGET"})
                w.writerow({"session_date": "2026-12-16", "strategy": "Renko", "quantity": "65", "pnl": "-40", "exit_reason": "STOP"})
                w.writerow({"session_date": "2026-12-17", "strategy": "BollingerBands", "quantity": "65", "pnl": "abc", "exit_reason": "BAD"})
            rows = journal_report.load_trades(path)
            self.assertEqual(len(rows), 2)
            s = journal_report.summarize(rows)
            self.assertEqual(s["trades"], 2)
            self.assertEqual(s["wins"], 1)
            self.assertEqual(s["net_pnl"], 60.0)
            report = journal_report.build_report(rows)
            self.assertIn("OVERALL", report)
            self.assertIn("Renko", report)
            day_report = journal_report.build_report(rows, "2026-12-17")
            self.assertIn("No trades found", day_report)

    def test_missing_file_gives_empty_report(self):
        self.assertEqual(journal_report.load_trades(Path("no_such_journal_123.csv")), [])


class TokenManagerTests(unittest.TestCase):
    def test_totp_rfc_vector(self):
        secret = base64.b32encode(b"12345678901234567890").decode("ascii")
        self.assertEqual(token_manager.generate_totp(secret, timestamp=59, digits=8), "94287082")
        self.assertEqual(token_manager.generate_totp(secret, timestamp=59, digits=6), "287082")

    def test_empty_secret_raises(self):
        with self.assertRaises(ValueError):
            token_manager.generate_totp("")

    def test_write_env_value_replaces_and_preserves(self):
        with tempfile.TemporaryDirectory() as tmp:
            env = Path(tmp) / ".env"
            env.write_text("# comment\nDHAN_ACCESS_TOKEN=old\nRENKO_LOTS=1\n", encoding="utf-8")
            token_manager.write_env_value(env, "DHAN_ACCESS_TOKEN", "new")
            token_manager.write_env_value(env, "NEW_KEY", "v")
            text = env.read_text(encoding="utf-8")
            self.assertIn("DHAN_ACCESS_TOKEN=new", text)
            self.assertNotIn("old", text)
            self.assertIn("RENKO_LOTS=1", text)
            self.assertIn("# comment", text)
            self.assertTrue(text.endswith("NEW_KEY=v\n"))

    def test_renew_access_token_success(self):
        class Resp:
            def __enter__(self): return self
            def __exit__(self, *a): return False
            def read(self): return json.dumps({"accessToken": "TOK123"}).encode()
        with mock.patch.dict(os.environ, {"ALLOW_TOTP_AUTO_LOGIN": "I_UNDERSTAND_THE_RISK"}), \
             mock.patch.object(token_manager.urllib.request, "urlopen", return_value=Resp()) as urlopen:
            self.assertEqual(token_manager.renew_access_token("cid", "1234", base64.b32encode(b"secret").decode()), "TOK123")
        req = urlopen.call_args[0][0]
        self.assertEqual(req.full_url.split("?")[0], "https://auth.dhan.co/app/generateAccessToken")
        self.assertIn("dhanClientId=cid", req.full_url)
        self.assertIn("pin=1234", req.full_url)
        self.assertIn("totp=", req.full_url)
        self.assertEqual(req.get_method(), "POST")

    def test_renew_access_token_bad_response_raises(self):
        class Resp:
            def __enter__(self): return self
            def __exit__(self, *a): return False
            def read(self): return b'{"errorCode": "X"}'
        with mock.patch.dict(os.environ, {"ALLOW_TOTP_AUTO_LOGIN": "I_UNDERSTAND_THE_RISK"}), \
             mock.patch.object(token_manager.urllib.request, "urlopen", return_value=Resp()):
            with self.assertRaises(RuntimeError):
                token_manager.renew_access_token("cid", "1234", base64.b32encode(b"secret").decode())

    def test_renew_disabled_by_default(self):
        with mock.patch.dict(os.environ, {}, clear=False):
            os.environ.pop("ALLOW_TOTP_AUTO_LOGIN", None)
            self.assertFalse(token_manager.totp_auto_login_enabled())
            with self.assertRaises(RuntimeError):
                token_manager.renew_access_token("cid", "1234", base64.b32encode(b"secret").decode())


class PreopenCheckTests(unittest.TestCase):
    def test_check_token_ok(self):
        with mock.patch.object(preopen_check.BotConfig, "from_env") as from_env, \
             mock.patch.object(preopen_check, "DhanClient") as client_cls:
            from_env.return_value = mock.MagicMock(dhan_client_code="c", dhan_access_token="t",
                                                   instrument_master_csv=Path("x.csv"), live_trading=False)
            ok, msg = preopen_check.check_token(Path("unused.env"))
        self.assertTrue(ok)
        self.assertIn("valid", msg)
        client_cls.return_value.validate_session.assert_called_once()

    def test_check_token_fail_without_auto_renew(self):
        with mock.patch.object(preopen_check.BotConfig, "from_env") as from_env, \
             mock.patch.object(preopen_check, "DhanClient") as client_cls, \
             mock.patch.dict(os.environ, {"DHAN_PIN": "", "DHAN_TOTP_SECRET": ""}):
            from_env.return_value = mock.MagicMock(dhan_client_code="c", dhan_access_token="t",
                                                   instrument_master_csv=Path("x.csv"), live_trading=False)
            client_cls.return_value.validate_session.side_effect = RuntimeError("401")
            ok, msg = preopen_check.check_token(Path("unused.env"))
        self.assertFalse(ok)
        self.assertIn("Token invalid", msg)

    def test_check_token_renews_when_pin_set(self):
        with tempfile.TemporaryDirectory() as tmp:
            env = Path(tmp) / ".env"
            env.write_text("DHAN_ACCESS_TOKEN=old\n", encoding="utf-8")
            with mock.patch.object(preopen_check.BotConfig, "from_env") as from_env, \
                 mock.patch.object(preopen_check, "DhanClient") as client_cls, \
                 mock.patch.object(preopen_check, "renew_access_token", return_value="newtok") as renew, \
                 mock.patch.dict(os.environ, {"DHAN_PIN": "1234", "DHAN_TOTP_SECRET": "ABCD", "ALLOW_TOTP_AUTO_LOGIN": "I_UNDERSTAND_THE_RISK"}):
                from_env.return_value = mock.MagicMock(dhan_client_code="c", dhan_access_token="t",
                                                       instrument_master_csv=Path("x.csv"), live_trading=False)
                client_cls.return_value.validate_session.side_effect = [RuntimeError("401"), None]
                ok, msg = preopen_check.check_token(env)
            self.assertTrue(ok)
            self.assertIn("auto-renewed", msg)
            renew.assert_called_once()
            self.assertIn("DHAN_ACCESS_TOKEN=newtok", env.read_text(encoding="utf-8"))


class WatchdogHelperTests(unittest.TestCase):
    def test_holiday_check(self):
        with tempfile.TemporaryDirectory() as tmp:
            f = Path(tmp) / "holidays.txt"
            f.write_text("# list\n2026-12-25\n", encoding="utf-8")
            self.assertTrue(run_bot_watchdog.is_holiday("2026-12-25", f))
            self.assertFalse(run_bot_watchdog.is_holiday("2026-12-24", f))
            self.assertFalse(run_bot_watchdog.is_holiday("2026-12-24", Path(tmp) / "missing.txt"))

    def test_parse_hhmm_fallback(self):
        self.assertEqual(run_bot_watchdog._parse_hhmm("09:10", (1, 2)), (9, 10))
        self.assertEqual(run_bot_watchdog._parse_hhmm("bad", (1, 2)), (1, 2))


class MultiInstancePathTests(unittest.TestCase):
    def test_lock_and_stop_paths_follow_state_file(self):
        with mock.patch.dict(os.environ, {"STATE_FILE": "state_custom.json"}, clear=False):
            import importlib
            import bot.main
            importlib.reload(bot.main)
            self.assertEqual(bot.main.STOP_FLAG_FILE.name, "stop_state_custom.flag")
            self.assertEqual(bot.main.LOCK_FILE.name, "bot_state_custom.lock")

    def test_default_state_file_paths(self):
        env = os.environ.copy()
        env.pop("STATE_FILE", None)
        with mock.patch.dict(os.environ, env, clear=True):
            import importlib
            import bot.main
            importlib.reload(bot.main)
            self.assertEqual(bot.main.STOP_FLAG_FILE.name, "stop_bot_state.flag")
            self.assertEqual(bot.main.LOCK_FILE.name, "bot_bot_state.lock")


class UiPathTests(unittest.TestCase):
    def test_resolve_path_relative(self):
        with mock.patch.dict(os.environ, {}, clear=False):
            os.environ.pop("STATE_FILE", None)
            path = ui._resolve_path("STATE_FILE", "bot_state.json")
        self.assertTrue(str(path).endswith("bot_state.json"))

    def test_resolve_path_absolute(self):
        import tempfile
        abs_path = str(Path(tempfile.gettempdir()) / "custom_state.json")
        with mock.patch.dict(os.environ, {"STATE_FILE": abs_path}, clear=False):
            path = ui._resolve_path("STATE_FILE", "bot_state.json")
        self.assertEqual(str(path), abs_path)

    def test_strategy_mode_read_from_log(self):
        import tempfile
        from pathlib import Path
        with tempfile.TemporaryDirectory() as tmp:
            state_path = Path(tmp) / "bot_state.json"
            log_path = Path(tmp) / "bot.log"
            state_path.write_text("{}", encoding="utf-8")
            log_path.write_text(
                "2026-12-16 | INFO | Bot started | Strategy=ORB | Mode=PAPER\n",
                encoding="utf-8",
            )
            with mock.patch.object(ui, "STATE_PATH", state_path), \
                 mock.patch.object(ui, "LOG_PATH", log_path), \
                 mock.patch.object(ui, "_find_bot_process", return_value=None), \
                 mock.patch.object(ui, "_cached_ltp", return_value=0.0):
                status = ui._status()
            self.assertEqual(status["strategy_mode"], "ORB")


class JournalLockTests(unittest.TestCase):
    def test_file_lock_creates_sidecar(self):
        with tempfile.TemporaryDirectory() as tmp:
            p = Path(tmp) / "j.csv"
            p.write_text("x", encoding="utf-8")
            with file_lock(p):
                pass
            self.assertTrue(Path(str(p) + ".lock").exists() or (Path(tmp) / "j.csv.lock").exists())

    def test_append_trade_journal_migrates_old_header(self):
        with tempfile.TemporaryDirectory() as tmp:
            jp = Path(tmp) / "journal.csv"
            # old header
            with jp.open("w", newline="", encoding="utf-8") as fh:
                w = csv.DictWriter(fh, fieldnames=["session_date", "pnl"])
                w.writeheader()
                w.writerow({"session_date": "2026-12-16", "pnl": "100"})
            with mock.patch.object(main, "TRADE_JOURNAL_FILE", jp):
                main._append_trade_journal({"session_date": "2026-12-16", "pnl": "50", "exit_reason": "TARGET"})
            with jp.open(newline="", encoding="utf-8") as fh:
                reader = csv.DictReader(fh)
                self.assertEqual(reader.fieldnames, main.JOURNAL_FIELDS)
                rows = list(reader)
            self.assertEqual(len(rows), 2)


class UiJournalTests(unittest.TestCase):
    def test_load_trades_reads_under_lock(self):
        with tempfile.TemporaryDirectory() as tmp:
            jp = Path(tmp) / "journal.csv"
            with jp.open("w", newline="", encoding="utf-8") as fh:
                w = csv.DictWriter(fh, fieldnames=main.JOURNAL_FIELDS)
                w.writeheader()
                w.writerow({k: "" for k in main.JOURNAL_FIELDS})
                w.writerow({**{k: "" for k in main.JOURNAL_FIELDS}, "session_date": "2026-12-16", "pnl": "5"})
            with mock.patch.object(ui, "JOURNAL_PATH", jp):
                trades = ui._load_trades()
            self.assertEqual(len(trades), 2)

    def test_orb_short_journal_row_regression(self):
        # A bought PE that loses premium (entry 222.60 -> exit 175.60) must read as a loss.
        with tempfile.TemporaryDirectory() as tmp:
            jp = Path(tmp) / "journal.csv"
            with jp.open("w", newline="", encoding="utf-8") as fh:
                w = csv.DictWriter(fh, fieldnames=main.JOURNAL_FIELDS)
                w.writeheader()
                w.writerow({**{k: "" for k in main.JOURNAL_FIELDS},
                            "session_date": "2026-12-17", "strategy": "ORB",
                            "direction": "SHORT", "quantity": "65",
                            "entry_option_price": "222.6", "exit_option_price": "175.6",
                            "pnl": "-3124.78", "gross_pnl": "-3055.0", "charges": "69.78",
                            "exit_reason": "DAILY_TOTAL_MAX_LOSS"})
            with mock.patch.object(ui, "JOURNAL_PATH", jp):
                trades = ui._load_trades()
            self.assertEqual(len(trades), 1)
            self.assertEqual(trades[0]["strategy"], "ORB")
            self.assertEqual(trades[0]["direction"], "SHORT")
            self.assertEqual(float(trades[0]["pnl"]), -3124.78)
            self.assertEqual(float(trades[0]["gross_pnl"]), -3055.0)


class InstanceLockTests(unittest.TestCase):
    def test_acquire_creates_lock_with_pid(self):
        with tempfile.TemporaryDirectory() as tmp:
            lock = Path(tmp) / "bot_test.lock"
            with mock.patch.object(main, "LOCK_FILE", lock):
                main._LOCK_FD = None
                self.assertTrue(main._acquire_instance_lock())
                self.assertTrue(lock.is_file())
                self.assertEqual(lock.read_text(encoding="utf-8").strip(), str(os.getpid()))
                main._release_instance_lock()
                self.assertFalse(lock.exists())

    def test_second_instance_blocked_when_pid_alive(self):
        with tempfile.TemporaryDirectory() as tmp:
            lock = Path(tmp) / "bot_test.lock"
            lock.write_text("999999", encoding="utf-8")
            with mock.patch.object(main, "LOCK_FILE", lock), \
                 mock.patch.object(main, "_pid_alive", return_value=True):
                main._LOCK_FD = None
                self.assertFalse(main._acquire_instance_lock())

    def test_stale_lock_is_reclaimed(self):
        with tempfile.TemporaryDirectory() as tmp:
            lock = Path(tmp) / "bot_test.lock"
            lock.write_text("999999", encoding="utf-8")
            with mock.patch.object(main, "LOCK_FILE", lock), \
                 mock.patch.object(main, "_pid_alive", return_value=False):
                main._LOCK_FD = None
                self.assertTrue(main._acquire_instance_lock())
                main._release_instance_lock()


if __name__ == "__main__":
    unittest.main(verbosity=2)


class ORBEngineTests(unittest.TestCase):
    def _bars(self, closes):
        # Build 1m bars from 09:15 onward with a flat OHLC per minute.
        import pandas as pd
        rows = []
        base = pd.Timestamp("2026-12-16 09:15:00")
        for i, c in enumerate(closes):
            ts = base + pd.Timedelta(minutes=i)
            rows.append({"timestamp": ts, "open": c, "high": c, "low": c, "close": c})
        return pd.DataFrame(rows)

    def test_no_entry_before_range_completes(self):
        eng = ORBEngine(range_min=30, rr=3.0)
        closes = [100.0] * 20
        df = self._bars(closes)
        dec = eng.evaluate(df, is_open=False)
        self.assertEqual(dec.action, "HOLD")

    def test_long_entry_after_breakout(self):
        eng = ORBEngine(range_min=3, rr=2.0)
        # 3 range bars 100,101,99 -> OR high 101, low 99; then breakout close 102
        closes = [100.0, 101.0, 99.0, 102.0]
        df = self._bars(closes)
        dec = eng.evaluate(df, is_open=False)
        self.assertEqual(dec.action, "ENTER_LONG")
        self.assertEqual(dec.stop_underlying, 99.0)
        self.assertAlmostEqual(dec.target_underlying, 102.0 + 2.0 * (102.0 - 99.0))

    def test_exit_on_stop(self):
        eng = ORBEngine(range_min=3, rr=2.0)
        closes = [100.0, 101.0, 99.0, 102.0]
        df = self._bars(closes)
        eng.evaluate(df, is_open=False)  # enter
        # next bar drops to stop
        df2 = self._bars([100.0, 101.0, 99.0, 102.0, 98.0])
        dec = eng.evaluate(df2, is_open=True, direction="LONG",
                           stop_underlying=99.0, target_underlying=108.0)
        self.assertEqual(dec.action, "EXIT")
        self.assertEqual(dec.exit_reason, "STOP")

    def test_confirm_bars_holds_first_breakout(self):
        eng = ORBEngine(range_min=3, rr=2.0, confirm_bars=2)
        closes = [100.0, 101.0, 99.0, 102.0]
        df = self._bars(closes)
        dec = eng.evaluate(df, is_open=False)
        self.assertEqual(dec.action, "HOLD")

    def test_confirm_bars_enters_on_second_breakout(self):
        eng = ORBEngine(range_min=3, rr=2.0, confirm_bars=2)
        closes = [100.0, 101.0, 99.0, 102.0, 103.0]
        df = self._bars(closes)
        dec = eng.evaluate(df, is_open=False)
        self.assertEqual(dec.action, "ENTER_LONG")

    def test_confirm_bars_resets_on_return_to_range(self):
        eng = ORBEngine(range_min=3, rr=2.0, confirm_bars=2)
        closes = [100.0, 101.0, 99.0, 102.0, 100.5, 103.0]
        df = self._bars(closes)
        dec = eng.evaluate(df, is_open=False)
        # last bar 103 breaks, but previous bar returned to range -> count reset to 1
        self.assertEqual(dec.action, "HOLD")

    def test_range_max_pct_skips_wide_range(self):
        eng = ORBEngine(range_min=3, rr=2.0, range_max_pct=0.01)
        # range 99..101 = 2% of ~100 -> exceeds 1%
        closes = [100.0, 101.0, 99.0, 102.0]
        df = self._bars(closes)
        dec = eng.evaluate(df, is_open=False)
        self.assertEqual(dec.action, "HOLD")

    def test_range_min_pct_skips_tight_range(self):
        eng = ORBEngine(range_min=3, rr=2.0, range_min_pct=0.05)
        # range 100..100.1 = 0.1% -> below 5%
        closes = [100.0, 100.1, 100.0, 101.0]
        df = self._bars(closes)
        # range high 100.1 low 100.0 -> tight; expect HOLD due to min pct
        dec = eng.evaluate(df, is_open=False)
        self.assertEqual(dec.action, "HOLD")

    def test_default_behavior_unchanged(self):
        eng = ORBEngine(range_min=3, rr=2.0)
        closes = [100.0, 101.0, 99.0, 102.0]
        df = self._bars(closes)
        dec = eng.evaluate(df, is_open=False)
        self.assertEqual(dec.action, "ENTER_LONG")
