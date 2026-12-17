"""Unit tests for ui.py (happy paths + negative cases).

Run from the project root:
    python -m unittest discover -s tests -v
"""
from __future__ import annotations

import json
import os
import sys
import tempfile
import threading
import unittest
from http.server import ThreadingHTTPServer
from pathlib import Path
from unittest import mock
from urllib.error import HTTPError
from urllib.request import Request, urlopen

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from bot import ui  # noqa: E402


class FakeProc:
    def __init__(self, pid=1234, cmd=None, cwd=None, cwd_error=False, wait_effects=None, poll_result=None):
        self.pid = pid
        self.info = {"pid": pid, "cmdline": cmd if cmd is not None else []}
        self._cwd = cwd
        self._cwd_error = cwd_error
        self._wait_effects = list(wait_effects or [])
        self._poll_result = poll_result
        self.wait_calls = 0
        self.signals = []
        self.terminated = False

    def cwd(self):
        if self._cwd_error:
            raise OSError("access denied")
        return self._cwd

    def wait(self, timeout=None):
        self.wait_calls += 1
        if self._wait_effects:
            effect = self._wait_effects.pop(0)
            if isinstance(effect, Exception):
                raise effect
            return effect
        return 0

    def send_signal(self, sig):
        self.signals.append(sig)

    def terminate(self):
        self.terminated = True

    def poll(self):
        return self._poll_result


class FindBotProcessTests(unittest.TestCase):
    def run_find(self, procs):
        missing = Path(tempfile.gettempdir()) / "no_such_bot_lock_12345.lock"
        with mock.patch.object(ui, "LOCK_PATH", missing), \
             mock.patch.object(ui.psutil, "process_iter", return_value=procs):
            return ui._find_bot_process()

    def test_empty_process_list_returns_none(self):
        self.assertIsNone(self.run_find([]))

    def test_bash_wrapper_is_ignored(self):
        proc = FakeProc(cmd=["bash", "-c", "python main.py"], cwd=str(ui.BASE_DIR))
        self.assertIsNone(self.run_find([proc]))

    def test_python_dash_c_is_ignored(self):
        proc = FakeProc(cmd=["python.exe", "-c", "import main"], cwd=str(ui.BASE_DIR))
        self.assertIsNone(self.run_find([proc]))

    def test_python_main_py_in_other_directory_is_ignored(self):
        proc = FakeProc(cmd=["python.exe", "-m", "bot.main"], cwd="C:/some/other/dir")
        self.assertIsNone(self.run_find([proc]))

    def test_python_main_py_in_project_dir_matches(self):
        proc = FakeProc(cmd=["python.exe", "-m", "bot.main"], cwd=str(ui.BASE_DIR))
        self.assertIs(self.run_find([proc]), proc)

    def test_multiple_candidates_returns_first_real_bot(self):
        wrapper = FakeProc(pid=1, cmd=["bash", "-c", "python -m bot.main"], cwd=str(ui.BASE_DIR))
        bot = FakeProc(pid=2, cmd=["python.exe", "-m", "bot.main"], cwd=str(ui.BASE_DIR))
        other = FakeProc(pid=3, cmd=["python.exe", "-m", "bot.main"], cwd="C:/other")
        self.assertIs(self.run_find([wrapper, other, bot]), bot)

    def test_broken_process_entry_does_not_crash(self):
        bad = FakeProc(pid=9, cmd=["python.exe", "-m", "bot.main"], cwd_error=True)
        # cmd fallback path does not contain project main path -> ignored
        self.assertIsNone(self.run_find([bad]))

    def test_cwd_error_uses_full_path_fallback(self):
        full_main = str(ui.BASE_DIR / "bot" / "main.py")
        proc = FakeProc(pid=10, cmd=["python.exe", full_main], cwd_error=True)
        self.assertIs(self.run_find([proc]), proc)


class TailLogTests(unittest.TestCase):
    def test_missing_log_returns_empty_list(self):
        missing = Path(tempfile.gettempdir()) / "no_such_bot_log_12345.log"
        with mock.patch.object(ui, "LOG_PATH", missing):
            self.assertEqual(ui._tail_log(), [])

    def test_last_lines_are_returned_without_newline(self):
        with tempfile.TemporaryDirectory() as tmp:
            log = Path(tmp) / "bot.log"
            log.write_text("a\nb\nc\n", encoding="utf-8")
            with mock.patch.object(ui, "LOG_PATH", log):
                self.assertEqual(ui._tail_log(2), ["b", "c"])


class StatusTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.state_path = Path(self.tmp.name) / "bot_state.json"
        self.log_path = Path(self.tmp.name) / "bot.log"
        self.patches = [
            mock.patch.object(ui, "STATE_PATH", self.state_path),
            mock.patch.object(ui, "LOG_PATH", self.log_path),
            mock.patch.object(ui, "_find_bot_process", return_value=None),
        ]
        for p in self.patches:
            p.start()
            self.addCleanup(p.stop)

    def test_missing_state_file_does_not_crash(self):
        with mock.patch.object(ui, "_cached_ltp", return_value=0.0):
            status = ui._status()
        self.assertFalse(status["running"])
        self.assertIsNone(status["position"])
        self.assertEqual(status["ltp"], 0.0)
        self.assertIsNone(status["unrealized_pnl"])

    def test_corrupt_state_json_is_treated_as_empty(self):
        self.state_path.write_text("{not valid json", encoding="utf-8")
        with mock.patch.object(ui, "_cached_ltp", return_value=0.0):
            status = ui._status()
        self.assertEqual(status["state"], {})
        self.assertIsNone(status["position"])

    def test_non_dict_position_is_ignored(self):
        self.state_path.write_text(json.dumps({"open_position": "garbage"}), encoding="utf-8")
        with mock.patch.object(ui, "_cached_ltp", return_value=0.0):
            status = ui._status()
        self.assertIsNone(status["position"])
        self.assertIsNone(status["unrealized_pnl"])

    def test_position_with_bad_numbers_does_not_crash(self):
        self.state_path.write_text(
            json.dumps({"open_position": {"security_id": "abc", "entry_option_price": "x", "quantity": "y"}}),
            encoding="utf-8",
        )
        with mock.patch.object(ui, "_cached_ltp", return_value=0.0):
            status = ui._status()
        self.assertEqual(status["ltp"], 0.0)
        self.assertIsNone(status["unrealized_pnl"])
        self.assertIsNone(status["unrealized_pct"])

    def test_ltp_unavailable_gives_none_pnl(self):
        self.state_path.write_text(
            json.dumps({"open_position": {"security_id": 123, "entry_option_price": 100, "quantity": 65}}),
            encoding="utf-8",
        )
        with mock.patch.object(ui, "_cached_ltp", return_value=0.0):
            status = ui._status()
        self.assertEqual(status["ltp"], 0.0)
        self.assertIsNone(status["unrealized_pnl"])
        self.assertIsNone(status["unrealized_pct"])

    def test_zero_unrealized_edge_case(self):
        self.state_path.write_text(
            json.dumps({"open_position": {"security_id": 123, "entry_option_price": 100, "quantity": 65, "direction": "LONG"}}),
            encoding="utf-8",
        )
        with mock.patch.object(ui, "_cached_ltp", return_value=100.0):
            status = ui._status()
        self.assertEqual(status["ltp"], 100.0)
        self.assertEqual(status["unrealized_pnl"], 0.0)
        self.assertEqual(status["all_unrealized_pnl"], 0.0)
        self.assertIsNotNone(status["all_unrealized_pnl"])
        self.assertEqual(status["bots"][0]["unrealized_pnl"], 0.0)

    def test_fallback_position_from_other_bot(self):
        orb_path = Path(self.tmp.name) / "bot_state_orb.json"
        self.state_path.write_text(
            json.dumps({"session_date": "2026-12-17", "trades_completed": 2, "realized_pnl": 100.0, "open_position": None}),
            encoding="utf-8",
        )
        orb_path.write_text(
            json.dumps({"session_date": "2026-12-17", "trades_completed": 1, "realized_pnl": 50.0,
                        "open_position": {"security_id": 123, "entry_option_price": 100, "quantity": 65, "direction": "LONG",
                                          "trading_symbol": "ORB-CE"}}),
            encoding="utf-8",
        )

        def fake_ltp(sid):
            return 110.0 if sid == 123 else 0.0

        with mock.patch.object(ui, "_cached_ltp", side_effect=fake_ltp):
            status = ui._status()
        self.assertIsNotNone(status["position"])
        self.assertEqual(status["position"]["trading_symbol"], "ORB-CE")
        self.assertEqual(status["ltp"], 110.0)
        self.assertEqual(status["unrealized_pnl"], 650.0)
        self.assertEqual(status["all_unrealized_pnl"], 650.0)

    def test_no_positions_all_unrealized_none(self):
        self.state_path.write_text(
            json.dumps({"session_date": "2026-12-17", "trades_completed": 1, "realized_pnl": 10.0, "open_position": None}),
            encoding="utf-8",
        )
        with mock.patch.object(ui, "_cached_ltp", return_value=0.0):
            status = ui._status()
        self.assertIsNone(status["unrealized_pnl"])
        self.assertIsNone(status["all_unrealized_pnl"])
        self.assertIsNone(status["position"])

    def test_bot_running_status_from_lock_file(self):
        lock_path = ui._lock_path_for_state(self.state_path)
        lock_path.write_text(str(os.getpid()), encoding="utf-8")
        self.addCleanup(lambda: lock_path.unlink(missing_ok=True))
        self.state_path.write_text(
            json.dumps({"session_date": "2026-12-17", "trades_completed": 1, "realized_pnl": 10.0, "open_position": None}),
            encoding="utf-8",
        )
        with mock.patch.object(ui, "_cached_ltp", return_value=0.0):
            status = ui._status()
        self.assertEqual(len(status["bots"]), 1)
        self.assertTrue(status["bots"][0]["running"])

    def test_bot_running_false_without_lock_file(self):
        self.state_path.write_text(
            json.dumps({"session_date": "2026-12-17", "trades_completed": 1, "realized_pnl": 10.0, "open_position": None}),
            encoding="utf-8",
        )
        with mock.patch.object(ui, "_cached_ltp", return_value=0.0):
            status = ui._status()
        self.assertFalse(status["bots"][0]["running"])

    def test_valid_position_pnl_math(self):
        self.state_path.write_text(
            json.dumps({"open_position": {"security_id": 123, "entry_option_price": 317, "quantity": 65}}),
            encoding="utf-8",
        )
        with mock.patch.object(ui, "_cached_ltp", return_value=320.0):
            status = ui._status()
        self.assertEqual(status["ltp"], 320.0)
        self.assertEqual(status["unrealized_pnl"], 195.0)
        self.assertAlmostEqual(status["unrealized_pct"], 0.95, places=2)

    def test_mode_read_from_latest_bot_start_log(self):
        self.log_path.write_text(
            "2026-12-16 | INFO | Bot started | Mode=LIVE\n"
            "2026-12-16 | INFO | Bot started | Mode=PAPER\n",
            encoding="utf-8",
        )
        with mock.patch.object(ui, "_cached_ltp", return_value=0.0):
            status = ui._status()
        self.assertEqual(status["mode"], "PAPER")

    def test_cached_ltp_client_failure_returns_zero(self):
        ui._ltp_cache.update({"key": None, "ltp": 0.0, "ts": 0.0})
        with mock.patch.object(ui, "_get_client", side_effect=RuntimeError("no token")):
            self.assertEqual(ui._cached_ltp(999), 0.0)

    def test_cached_ltp_uses_cache(self):
        ui._ltp_cache.update({"key": 555, "ltp": 123.4, "ts": ui.time.time()})
        with mock.patch.object(ui, "_get_client", side_effect=AssertionError("should not fetch")):
            self.assertEqual(ui._cached_ltp(555), 123.4)


class StartStopTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.flag = Path(self.tmp.name) / "stop.flag"
        self.log_path = Path(self.tmp.name) / "bot.log"
        self.patches = [
            mock.patch.object(ui, "STOP_FLAG", self.flag),
            mock.patch.object(ui, "LOG_PATH", self.log_path),
        ]
        for p in self.patches:
            p.start()
            self.addCleanup(p.stop)

    def test_start_refused_when_bot_already_running(self):
        with mock.patch.object(ui, "_find_bot_process", return_value=FakeProc()):
            with mock.patch.object(ui.subprocess, "Popen") as popen:
                ok, msg = ui._start_bot("paper")
        self.assertFalse(ok)
        self.assertIn("already running", msg)
        popen.assert_not_called()

    def test_stop_flag_not_removed_when_start_refused(self):
        self.flag.write_text("x", encoding="utf-8")
        with mock.patch.object(ui, "_find_bot_process", return_value=FakeProc()):
            with mock.patch.object(ui.subprocess, "Popen"):
                ok, _ = ui._start_bot("paper")
        self.assertFalse(ok)
        self.assertTrue(self.flag.exists())

    def test_start_paper_sets_live_false_and_exits_ok(self):
        proc = FakeProc(poll_result=None)
        with mock.patch.object(ui, "_find_bot_process", return_value=None):
            with mock.patch.object(ui.subprocess, "Popen", return_value=proc) as popen:
                with mock.patch.object(ui.time, "sleep"):
                    ok, msg = ui._start_bot("paper")
        self.assertTrue(ok)
        self.assertIn("PAPER", msg)
        self.assertEqual(popen.call_args.kwargs["env"]["LIVE_TRADING"], "false")

    def test_start_live_allowed_sets_live_true(self):
        proc = FakeProc(poll_result=None)
        with mock.patch.object(ui, "_find_bot_process", return_value=None):
            with mock.patch.object(ui.BotConfig, "from_env", return_value=mock.Mock(live_trading=True)):
                with mock.patch.object(ui.subprocess, "Popen", return_value=proc) as popen:
                    with mock.patch.object(ui.time, "sleep"):
                        ok, msg = ui._start_bot("live")
        self.assertTrue(ok)
        self.assertIn("LIVE", msg)
        self.assertEqual(popen.call_args.kwargs["env"]["LIVE_TRADING"], "true")

    def test_start_live_refused_when_env_is_paper(self):
        with mock.patch.object(ui, "_find_bot_process", return_value=None):
            with mock.patch.object(ui.BotConfig, "from_env", return_value=mock.Mock(live_trading=False)):
                with mock.patch.object(ui.subprocess, "Popen") as popen:
                    ok, msg = ui._start_bot("live")
        self.assertFalse(ok)
        self.assertIn("LIVE start refused", msg)
        popen.assert_not_called()

    def test_start_live_refused_when_config_errors(self):
        with mock.patch.object(ui, "_find_bot_process", return_value=None):
            with mock.patch.object(ui.BotConfig, "from_env", side_effect=RuntimeError("bad config")):
                with mock.patch.object(ui.subprocess, "Popen") as popen:
                    ok, msg = ui._start_bot("live")
        self.assertFalse(ok)
        self.assertIn("LIVE start refused", msg)
        popen.assert_not_called()

    def test_start_live_refused_keeps_stop_flag(self):
        self.flag.write_text("x", encoding="utf-8")
        with mock.patch.object(ui, "_find_bot_process", return_value=None):
            with mock.patch.object(ui.BotConfig, "from_env", return_value=mock.Mock(live_trading=False)):
                with mock.patch.object(ui.subprocess, "Popen"):
                    ok, _ = ui._start_bot("live")
        self.assertFalse(ok)
        self.assertTrue(self.flag.exists())

    def test_unknown_mode_falls_back_to_paper(self):
        proc = FakeProc(poll_result=None)
        with mock.patch.object(ui, "_find_bot_process", return_value=None):
            with mock.patch.object(ui.subprocess, "Popen", return_value=proc) as popen:
                with mock.patch.object(ui.time, "sleep"):
                    ok, _ = ui._start_bot("EVIL")
        self.assertTrue(ok)
        self.assertEqual(popen.call_args.kwargs["env"]["LIVE_TRADING"], "false")

    def test_start_immediate_exit_is_failure(self):
        proc = FakeProc(poll_result=1)
        with mock.patch.object(ui, "_find_bot_process", return_value=None):
            with mock.patch.object(ui.subprocess, "Popen", return_value=proc):
                with mock.patch.object(ui.time, "sleep"):
                    ok, msg = ui._start_bot("paper")
        self.assertFalse(ok)
        self.assertIn("exited immediately", msg)

    def test_start_popen_exception_returns_failure(self):
        with mock.patch.object(ui, "_find_bot_process", return_value=None):
            with mock.patch.object(ui.subprocess, "Popen", side_effect=OSError("cannot spawn")):
                ok, msg = ui._start_bot("paper")
        self.assertFalse(ok)
        self.assertIn("cannot spawn", msg)

    def test_start_clears_old_stop_flag(self):
        self.flag.write_text("x", encoding="utf-8")
        proc = FakeProc(poll_result=None)
        with mock.patch.object(ui, "_find_bot_process", return_value=None):
            with mock.patch.object(ui.subprocess, "Popen", return_value=proc):
                with mock.patch.object(ui.time, "sleep"):
                    ok, _ = ui._start_bot("paper")
        self.assertTrue(ok)
        self.assertFalse(self.flag.exists())

    def test_stop_when_not_running_returns_failure(self):
        with mock.patch.object(ui, "_find_bot_process", return_value=None):
            ok, msg = ui._stop_bot()
        self.assertFalse(ok)
        self.assertIn("not running", msg)

    def test_stop_graceful_writes_flag_and_cleans_up(self):
        proc = FakeProc(wait_effects=[0])
        with mock.patch.object(ui, "_find_bot_process", return_value=proc):
            ok, msg = ui._stop_bot()
        self.assertTrue(ok)
        self.assertEqual(msg, "Bot stopped.")
        self.assertEqual(proc.wait_calls, 1)
        self.assertFalse(self.flag.exists())

    @unittest.skipUnless(sys.platform == "win32", "CTRL_BREAK_EVENT exists only on Windows")
    def test_stop_falls_back_to_ctrl_break_then_terminate(self):
        import subprocess as sp

        proc = FakeProc(wait_effects=[
            sp.TimeoutExpired(cmd="main.py", timeout=20),
            sp.TimeoutExpired(cmd="main.py", timeout=8),
            0,
        ])
        with mock.patch.object(ui, "_find_bot_process", return_value=proc):
            ok, msg = ui._stop_bot()
        self.assertTrue(ok)
        self.assertTrue(proc.terminated)
        self.assertTrue(proc.signals)
        self.assertFalse(self.flag.exists())

    def test_stop_all_fallbacks_fail_returns_failure(self):
        import subprocess as sp

        class StubbornProc(FakeProc):
            def wait(self, timeout=None):
                self.wait_calls += 1
                if self.wait_calls <= 2:
                    raise sp.TimeoutExpired(cmd="main.py", timeout=timeout)
                raise sp.TimeoutExpired(cmd="main.py", timeout=timeout)

            def terminate(self):
                self.terminated = True

        proc = StubbornProc()
        with mock.patch.object(ui, "_find_bot_process", return_value=proc):
            ok, msg = ui._stop_bot()
        self.assertFalse(ok)
        self.assertIn("Could not stop bot", msg)
        self.assertFalse(self.flag.exists())


class HttpApiTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.server = ThreadingHTTPServer(("127.0.0.1", 0), ui.Handler)
        cls.port = cls.server.server_address[1]
        cls.thread = threading.Thread(target=cls.server.serve_forever, daemon=True)
        cls.thread.start()

    @classmethod
    def tearDownClass(cls):
        cls.server.shutdown()
        cls.server.server_close()
        cls.thread.join(timeout=5)

    def request(self, path, method="GET", headers=None):
        h = {"X-Dashboard-Token": "testtoken"}
        if headers:
            h.update(headers)
        req = Request(f"http://127.0.0.1:{self.port}{path}", method=method, headers=h)
        try:
            with urlopen(req, timeout=5) as resp:
                return resp.status, resp.headers.get("Content-Type", ""), resp.read()
        except HTTPError as err:
            return err.code, err.headers.get("Content-Type", ""), err.read()

    def test_index_page_served(self):
        code, ctype, body = self.request("/")
        self.assertEqual(code, 200)
        self.assertIn("text/html", ctype)
        self.assertIn(b"NIFTY Daily Bot", body)

    def test_status_endpoint_returns_json(self):
        fake = {"running": False, "pid": None, "mode": "PAPER", "position": None,
                "ltp": 0.0, "unrealized_pnl": None, "state": {}, "log": []}
        with mock.patch.object(ui, "_status", return_value=fake):
            code, ctype, body = self.request("/api/status")
        self.assertEqual(code, 200)
        self.assertIn("application/json", ctype)
        self.assertEqual(json.loads(body)["mode"], "PAPER")

    def test_unknown_get_returns_404(self):
        code, _, _ = self.request("/api/nope")
        self.assertEqual(code, 404)

    def test_unknown_post_returns_404(self):
        code, _, _ = self.request("/api/nope", method="POST")
        self.assertEqual(code, 404)

    def test_start_success_returns_200(self):
        with mock.patch.object(ui, "_start_bot", return_value=(True, "Bot started in PAPER mode.")) as fn:
            code, _, body = self.request("/api/start?mode=paper", method="POST")
        self.assertEqual(code, 200)
        self.assertTrue(json.loads(body)["ok"])
        fn.assert_called_once_with("paper")

    def test_start_refused_returns_400(self):
        with mock.patch.object(ui, "_start_bot", return_value=(False, "Bot already running.")):
            code, _, body = self.request("/api/start?mode=live", method="POST")
        self.assertEqual(code, 400)
        self.assertFalse(json.loads(body)["ok"])

    def test_start_internal_error_returns_500_json(self):
        with mock.patch.object(ui, "_start_bot", side_effect=RuntimeError("boom")):
            code, ctype, body = self.request("/api/start", method="POST")
        self.assertEqual(code, 500)
        self.assertIn("application/json", ctype)
        self.assertIn("boom", json.loads(body)["message"])

    def test_stop_without_mode_query_defaults_paper_only_for_start(self):
        with mock.patch.object(ui, "_stop_bot", return_value=(True, "Bot stopped.")) as fn:
            code, _, body = self.request("/api/stop", method="POST")
        self.assertEqual(code, 200)
        self.assertTrue(json.loads(body)["ok"])
        fn.assert_called_once_with()

    def test_stop_not_running_returns_400(self):
        with mock.patch.object(ui, "_stop_bot", return_value=(False, "Bot is not running.")):
            code, _, body = self.request("/api/stop", method="POST")
        self.assertEqual(code, 400)
        self.assertIn("not running", json.loads(body)["message"])


class DashboardSecurityTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.server = ThreadingHTTPServer(("127.0.0.1", 0), ui.Handler)
        cls.port = cls.server.server_address[1]
        cls.thread = threading.Thread(target=cls.server.serve_forever, daemon=True)
        cls.thread.start()

    @classmethod
    def tearDownClass(cls):
        cls.server.shutdown()
        cls.server.server_close()
        cls.thread.join(timeout=5)

    def request(self, path, method="GET", headers=None):
        req = Request(f"http://127.0.0.1:{self.port}{path}", method=method, headers=headers or {})
        try:
            with urlopen(req, timeout=5) as resp:
                return resp.status, resp.read()
        except HTTPError as err:
            return err.code, err.read()

    def test_missing_token_rejected_when_configured(self):
        with mock.patch.object(ui, "DASHBOARD_TOKEN", "secret123"):
            code, body = self.request("/api/start?mode=paper", method="POST")
        self.assertEqual(code, 401)

    def test_invalid_token_rejected(self):
        with mock.patch.object(ui, "DASHBOARD_TOKEN", "secret123"):
            code, body = self.request("/api/start?mode=paper", method="POST",
                                      headers={"X-Dashboard-Token": "wrong"})
        self.assertEqual(code, 401)

    def test_valid_token_accepted(self):
        with mock.patch.object(ui, "DASHBOARD_TOKEN", "secret123"), \
             mock.patch.object(ui, "_start_bot", return_value=(True, "ok")):
            code, body = self.request("/api/start?mode=paper", method="POST",
                                      headers={"X-Dashboard-Token": "secret123"})
        self.assertEqual(code, 200)

    def test_previous_token_accepted_for_rotation(self):
        with mock.patch.object(ui, "DASHBOARD_TOKEN", "newtoken"), \
             mock.patch.object(ui, "DASHBOARD_TOKEN_PREVIOUS", "oldtoken"), \
             mock.patch.object(ui, "_start_bot", return_value=(True, "ok")):
            code, body = self.request("/api/start?mode=paper", method="POST",
                                      headers={"X-Dashboard-Token": "oldtoken"})
        self.assertEqual(code, 200)

    def test_bad_origin_rejected(self):
        with mock.patch.object(ui, "DASHBOARD_TOKEN", "secret123"):
            code, body = self.request("/api/start?mode=paper", method="POST",
                                      headers={"Origin": "http://evil.example.com",
                                               "X-Dashboard-Token": "secret123"})
        self.assertEqual(code, 403)

    def test_get_cannot_start(self):
        code, body = self.request("/api/start?mode=paper", method="GET")
        # GET on start endpoint is not a defined GET route -> 404/405-ish; ensure not 200
        self.assertNotEqual(code, 200)

    def test_missing_token_fails_closed(self):
        with mock.patch.object(ui, "DASHBOARD_TOKEN", ""):
            code, body = self.request("/api/status")
        self.assertEqual(code, 401)

    def test_status_requires_token_when_configured(self):
        with mock.patch.object(ui, "DASHBOARD_TOKEN", "secret123"):
            code, body = self.request("/api/status")
        self.assertEqual(code, 401)

    def test_status_token_query_not_accepted(self):
        with mock.patch.object(ui, "DASHBOARD_TOKEN", "secret123"):
            code, body = self.request("/api/status?token=secret123")
        self.assertEqual(code, 401)

    def test_status_valid_header_accepted(self):
        with mock.patch.object(ui, "DASHBOARD_TOKEN", "secret123"), \
             mock.patch.object(ui, "_status", return_value={"ok": True}):
            code, body = self.request("/api/status", headers={"X-Dashboard-Token": "secret123"})
        self.assertEqual(code, 200)


if __name__ == "__main__":
    unittest.main(verbosity=2)
