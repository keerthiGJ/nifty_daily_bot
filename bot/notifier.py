from __future__ import annotations

import logging
import os
import smtplib
import urllib.parse
import urllib.request
from email.message import EmailMessage

log = logging.getLogger("nifty_bot.notify")


def _env(key: str) -> str:
    return (os.getenv(key) or "").strip()


def send_telegram(text: str, token: str | None = None, chat_id: str | None = None, timeout: float = 8.0) -> bool:
    """Send one Telegram message. Returns True on success, never raises."""
    token = _env("TELEGRAM_BOT_TOKEN") if token is None else token.strip()
    chat_id = _env("TELEGRAM_CHAT_ID") if chat_id is None else chat_id.strip()
    if not token or not chat_id:
        return False
    try:
        body = urllib.parse.urlencode({"chat_id": chat_id, "text": text}).encode("utf-8")
        req = urllib.request.Request(f"https://api.telegram.org/bot{token}/sendMessage", data=body)
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return 200 <= int(getattr(resp, "status", 0)) < 300
    except Exception as exc:
        log.warning("Telegram alert failed: %s", exc)
        return False


def send_email(subject: str, text: str, timeout: float = 10.0) -> bool:
    """Send one alert email through SMTP. Returns True on success, never raises."""
    host = _env("SMTP_HOST")
    to_addr = _env("ALERT_EMAIL_TO")
    if not host or not to_addr:
        return False
    try:
        port = int(_env("SMTP_PORT") or "587")
    except ValueError:
        port = 587
    user = _env("SMTP_USER")
    password = _env("SMTP_PASS")
    try:
        msg = EmailMessage()
        msg["Subject"] = subject
        msg["From"] = _env("SMTP_FROM") or user or to_addr
        msg["To"] = to_addr
        msg.set_content(text)
        with smtplib.SMTP(host, port, timeout=timeout) as smtp:
            if port == 587:
                try:
                    smtp.starttls()
                except Exception:
                    pass
            if user and password:
                smtp.login(user, password)
            smtp.send_message(msg)
        return True
    except Exception as exc:
        log.warning("Email alert failed: %s", exc)
        return False


def send_alert(title: str, message: str = "") -> bool:
    """Send an alert to every configured channel. Never raises.

    Channels are enabled by env vars:
      Telegram: TELEGRAM_BOT_TOKEN + TELEGRAM_CHAT_ID
      Email:    SMTP_HOST + ALERT_EMAIL_TO (+ SMTP_PORT, SMTP_USER, SMTP_PASS)
    Returns True if at least one channel accepted the message.
    """
    text = f"[NIFTY Bot] {title}" + (f"\n{message}" if message else "")
    sent = False
    try:
        if _env("TELEGRAM_BOT_TOKEN") and _env("TELEGRAM_CHAT_ID"):
            sent = send_telegram(text) or sent
        if _env("SMTP_HOST") and _env("ALERT_EMAIL_TO"):
            sent = send_email(text, text) or sent
    except Exception as exc:
        log.warning("Alert dispatch failed: %s", exc)
    return sent
