"""Shared pytest setup: isolate tests from the real .env, logs and state files.

bot.config loads .env with os.environ.setdefault, so values set here win and the
suite never needs real Dhan credentials or touches live log/state files.
"""
from __future__ import annotations

import os
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

_TMP = Path(tempfile.mkdtemp(prefix="nifty_bot_tests_"))

os.environ["DHAN_CLIENT_CODE"] = "TEST_CLIENT"
os.environ["DHAN_ACCESS_TOKEN"] = "TEST_TOKEN"
os.environ["LIVE_TRADING"] = "False"
os.environ["LOG_FILE"] = str(_TMP / "test_bot.log")
os.environ["STATE_FILE"] = str(_TMP / "test_state.json")
os.environ["STRATEGY_MODE"] = "RENKO_BB"
