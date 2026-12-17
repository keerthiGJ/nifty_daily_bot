"""Run the bot in ORB paper/live mode without setting env vars manually."""
import os
import sys
from pathlib import Path

_ROOT = Path(__file__).resolve().parent.parent
if str(_ROOT) not in sys.path:
    sys.path.insert(0, str(_ROOT))

os.environ.setdefault("STRATEGY_MODE", "ORB_SCHED")
os.environ.setdefault("STATE_FILE", "bot_state_orb.json")
os.environ.setdefault("LOG_FILE", "bot_orb.log")

from bot import main as bot_main  # noqa: E402

if __name__ == "__main__":
    bot_main.main()