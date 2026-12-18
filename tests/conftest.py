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
os.environ["ENTRY_DELAY_MINUTES"] = "0"
os.environ["SKIP_EXPIRY_DAY"] = "false"
os.environ["SKIP_TRADING_DAYS"] = ""
os.environ["VIX_FILTER_ENABLED"] = "false"
os.environ["VIX_MAX"] = "0"
os.environ["ENTRY_WICK_MAX_PCT"] = "0"
os.environ["TRAILING_SL_ENABLED"] = "false"
os.environ["TRAILING_SL_POINTS"] = "0"
os.environ["GAP_FILTER_ENABLED"] = "false"
os.environ["GAP_MAX_PCT"] = "0"
os.environ["CONSOLIDATION_FILTER_ENABLED"] = "false"
os.environ["CONSOLIDATION_MIN_RANGE_PCT"] = "0"
os.environ["PIVOT_FILTER_ENABLED"] = "false"
os.environ["PIVOT_PROXIMITY_PCT"] = "0"
os.environ["MTF_FILTER_ENABLED"] = "false"
os.environ["CONSECUTIVE_LOSS_LIMIT"] = "0"
os.environ["CONSECUTIVE_LOSS_COOLDOWN"] = "true"
os.environ["VIX_LOT_SCALING_ENABLED"] = "false"
os.environ["VIX_HIGH_LEVEL"] = "18"
os.environ["VIX_HIGH_LOTS"] = "1"
os.environ["LOG_FILE"] = str(_TMP / "test_bot.log")
os.environ["STATE_FILE"] = str(_TMP / "test_state.json")
os.environ["PAPER_SESSIONS_FILE"] = str(_TMP / "test_paper_sessions.csv")
os.environ["RENKO_SHADOW_LOG_FILE"] = str(_TMP / "test_renko_shadow_log.csv")
os.environ["STRATEGY_MODE"] = "RENKO_BB"
os.environ["DASHBOARD_TOKEN"] = "testtoken"
