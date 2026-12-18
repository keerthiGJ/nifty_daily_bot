"""Pre-open Dhan token check. Runs at 09:00 on trading days.

1. Validate the current token by calling Dhan fund limits.
2. If invalid, report it so the owner renews manually. TOTP auto-renew is
   DISABLED by default (storing PIN + TOTP secret defeats 2FA); it only
   runs with ALLOW_TOTP_AUTO_LOGIN=I_UNDERSTAND_THE_RISK plus
   DHAN_PIN + DHAN_TOTP_SECRET in .env.
3. Send an alert with the result (Telegram/email if configured).

Usage (from project root):
    python scripts/preopen_check.py
Exit code 0 = token OK, 1 = token bad and not renewed.
"""
from __future__ import annotations

import sys
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

_ROOT = Path(__file__).resolve().parent.parent
if str(_ROOT) not in sys.path:
    sys.path.insert(0, str(_ROOT))

import os  # noqa: E402

from bot.broker_dhan import DhanClient  # noqa: E402
from bot.config import BotConfig  # noqa: E402
from bot.notifier import send_alert  # noqa: E402
from bot.token_manager import renew_access_token, totp_auto_login_enabled, write_env_value  # noqa: E402

IST = ZoneInfo("Asia/Kolkata")


def check_token(env_path: Path | None = None) -> tuple[bool, str]:
    env_path = env_path or (_ROOT / ".env")
    try:
        cfg = BotConfig.from_env()
    except Exception as exc:
        return False, f"Config error: {exc}"

    def validate(token: str) -> None:
        client = DhanClient(cfg.dhan_client_code, token, cfg.instrument_master_csv, cfg.live_trading)
        client.validate_session()

    try:
        validate(cfg.dhan_access_token)
        return True, "Token valid."
    except Exception as first_exc:
        first_err = str(first_exc)

    pin = (os.getenv("DHAN_PIN") or "").strip()
    totp_secret = (os.getenv("DHAN_TOTP_SECRET") or "").strip()
    if not totp_auto_login_enabled():
        warn = " DHAN_PIN/DHAN_TOTP_SECRET are set but auto-login is disabled; delete them from .env." if (pin or totp_secret) else ""
        return False, f"Token invalid: {first_err}. Renew manually with scripts/update_env.py.{warn}"
    if not pin or not totp_secret:
        return False, f"Token invalid: {first_err}. DHAN_PIN/DHAN_TOTP_SECRET not set; renew manually with scripts/update_env.py."

    try:
        new_token = renew_access_token(cfg.dhan_client_code, pin, totp_secret)
        write_env_value(env_path, "DHAN_ACCESS_TOKEN", new_token)
        os.environ["DHAN_ACCESS_TOKEN"] = new_token
    except Exception as exc:
        return False, f"Token invalid and auto-renew failed: {exc}"

    try:
        validate(new_token)
    except Exception as exc:
        return False, f"New token saved but validation failed: {exc}"
    return True, "Token was invalid; auto-renewed and saved to .env."


def main() -> int:
    now = datetime.now(IST)
    if now.weekday() >= 5:
        print(f"{now:%Y-%m-%d %A}: weekend, skipping token check.")
        return 0
    ok, message = check_token()
    stamp = now.strftime("%Y-%m-%d %H:%M")
    print(f"{stamp} | {'OK' if ok else 'FAIL'} | {message}")
    send_alert("Pre-open token check OK" if ok else "Pre-open token check FAILED", message)
    return 0 if ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
