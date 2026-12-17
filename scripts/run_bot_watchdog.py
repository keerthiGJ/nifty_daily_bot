"""Watchdog that starts bot.main on trading days and restarts it after a crash.

- Runs Monday-Friday between WATCHDOG_START (default 09:10) and the bot's own
  square-off (bot exits itself at 15:15).
- If the bot exits before square-off without a stop request, restarts it
  (up to WATCHDOG_MAX_RESTARTS, default 5) and sends an alert.
- Skips dates listed in data/nse_holidays.txt (one YYYY-MM-DD per line).
- Does nothing if another bot process already holds bot.lock.

Run manually:
    python scripts/run_bot_watchdog.py
or register it with Windows Task Scheduler using scripts/install_scheduler.ps1.
"""
from __future__ import annotations

import logging
import os
import subprocess
import sys
import time
from datetime import datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

import psutil

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from bot.log_utils import rotate_log  # noqa: E402
from datetime import date as _date
from bot.notifier import send_alert  # noqa: E402

IST = ZoneInfo("Asia/Kolkata")
import re as _re
_STATE_TAG = _re.sub(r"[^A-Za-z0-9_-]", "_", Path(os.getenv("STATE_FILE", "bot_state.json")).stem or "bot_state")
LOCK_FILE = ROOT / f"bot_{_STATE_TAG}.lock"
STOP_FLAG = ROOT / f"stop_{_STATE_TAG}.flag"
HOLIDAY_FILE = ROOT / "data" / "nse_holidays.txt"
WATCHDOG_LOG = ROOT / "watchdog.log"
WATCHDOG_LOG_MAX_BYTES = 2 * 1024 * 1024
START_HHMM = os.getenv("WATCHDOG_START", "09:10")
SQUARE_OFF_HHMM = os.getenv("SQUARE_OFF_TIME", "15:15")
MAX_RESTARTS = int(os.getenv("WATCHDOG_MAX_RESTARTS", "5") or "5")
RESTART_DELAY = float(os.getenv("WATCHDOG_RESTART_DELAY", "10") or "10")

log = logging.getLogger("watchdog")


def _parse_hhmm(text: str, default: tuple[int, int]) -> tuple[int, int]:
    try:
        hh, mm = (text or "").strip().split(":")
        return int(hh), int(mm)
    except Exception:
        return default


def is_holiday(day: str, holiday_file: Path = HOLIDAY_FILE) -> bool:
    if not holiday_file.is_file():
        return False
    try:
        lines = holiday_file.read_text(encoding="utf-8").splitlines()
    except Exception:
        return False
    return any(line.strip() == day for line in lines if line.strip() and not line.strip().startswith("#"))


def _lock_holder_pid() -> int:
    try:
        raw = LOCK_FILE.read_text(encoding="utf-8").strip()
        pid = int(raw or "0")
    except Exception:
        return 0
    try:
        if pid > 0 and psutil.pid_exists(pid) and psutil.Process(pid).is_running():
            return pid
    except Exception:
        pass
    return 0


def _start_bot() -> subprocess.Popen:
    _log_dir = ROOT / "logs"
    _log_dir.mkdir(parents=True, exist_ok=True)
    log_handle = (_log_dir / f"bot_{_date.today().isoformat()}.log").open("a", encoding="utf-8")
    try:
        return subprocess.Popen(
            [sys.executable, "-m", "bot.main"],
            cwd=str(ROOT),
            stdin=subprocess.DEVNULL,
            stdout=log_handle,
            stderr=subprocess.STDOUT,
        )
    finally:
        # The child keeps its own handle; close the parent's copy.
        try:
            log_handle.close()
        except Exception:
            pass


def run(now_fn=datetime.now) -> int:
    """Blocking watchdog loop. Returns 0 when the trading window is done."""
    while True:
        now = now_fn(IST)
        if now.weekday() >= 5 or is_holiday(now.strftime("%Y-%m-%d")):
            log.info("Weekend/holiday (%s). Exiting.", now.strftime("%Y-%m-%d"))
            return 0
        start_h, start_m = _parse_hhmm(START_HHMM, (9, 10))
        end_h, end_m = _parse_hhmm(SQUARE_OFF_HHMM, (15, 15))
        start_t = now.replace(hour=start_h, minute=start_m, second=0, microsecond=0)
        end_t = now.replace(hour=end_h, minute=end_m, second=0, microsecond=0)
        if now < start_t:
            time.sleep(min(30.0, max(1.0, (start_t - now).total_seconds())))
            continue
        if now >= end_t:
            log.info("Past square-off time. Exiting.")
            return 0
        if STOP_FLAG.exists():
            log.info("stop.flag present. Exiting.")
            return 0
        if _lock_holder_pid():
            time.sleep(5.0)
            continue

        restarts = 0
        while True:
            now = now_fn(IST)
            if now >= end_t or STOP_FLAG.exists():
                log.info("Window done or stop requested. Exiting.")
                return 0
            log.info("Starting bot (PID follows).")
            proc = _start_bot()
            log.info("Bot started as PID %d.", proc.pid)
            while proc.poll() is None:
                if STOP_FLAG.exists():
                    # Bot itself handles stop.flag; wait for graceful exit.
                    pass
                time.sleep(2.0)
                if now_fn(IST) >= end_t:
                    try:
                        proc.wait(timeout=120)
                    except Exception:
                        pass
                    break
            now = now_fn(IST)
            if now >= end_t or STOP_FLAG.exists() or _lock_holder_pid() not in (0,):
                log.info("Bot exited (code %s). Done.", proc.returncode)
                return 0
            restarts += 1
            if restarts > MAX_RESTARTS:
                send_alert("Bot watchdog stopped", f"Bot exited early {restarts} times. Not restarting.")
                log.error("Bot exited early too many times. Stopping watchdog.")
                return 1
            send_alert(
                "Bot crashed - restarting",
                f"Bot exited with code {proc.returncode}. Restart {restarts}/{MAX_RESTARTS} in {RESTART_DELAY:.0f}s.",
            )
            log.warning("Bot exited early (code %s). Restarting in %.0fs (%d/%d).", proc.returncode, RESTART_DELAY, restarts, MAX_RESTARTS)
            time.sleep(RESTART_DELAY)


if __name__ == "__main__":
    rotate_log(WATCHDOG_LOG, WATCHDOG_LOG_MAX_BYTES)
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s | WATCHDOG | %(message)s",
        handlers=[logging.FileHandler(WATCHDOG_LOG, encoding="utf-8"), logging.StreamHandler()],
    )
    raise SystemExit(run())
