"""Unit tests for notifier.py."""
from __future__ import annotations

import os
import sys
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from bot import notifier  # noqa: E402

_ENV_KEYS = [
    "TELEGRAM_BOT_TOKEN", "TELEGRAM_CHAT_ID", "SMTP_HOST", "SMTP_PORT",
    "SMTP_USER", "SMTP_PASS", "SMTP_FROM", "ALERT_EMAIL_TO",
]


class NotifierTests(unittest.TestCase):
    def setUp(self):
        self.patches = [mock.patch.dict(os.environ, {}, clear=False)]
        for key in _ENV_KEYS:
            os.environ.pop(key, None)

    def test_no_channels_returns_false_and_does_not_raise(self):
        self.assertFalse(notifier.send_alert("Title", "Message"))

    def test_send_telegram_without_config_returns_false(self):
        self.assertFalse(notifier.send_telegram("hi"))

    def test_send_telegram_success(self):
        class Resp:
            status = 200
            def __enter__(self): return self
            def __exit__(self, *a): return False
        with mock.patch.object(notifier.urllib.request, "urlopen", return_value=Resp()) as urlopen:
            self.assertTrue(notifier.send_telegram("hello", token="T", chat_id="C"))
        self.assertIn("botT/sendMessage", urlopen.call_args.args[0].full_url)

    def test_send_telegram_http_error_returns_false(self):
        with mock.patch.object(notifier.urllib.request, "urlopen", side_effect=RuntimeError("net down")):
            self.assertFalse(notifier.send_telegram("hello", token="T", chat_id="C"))

    def test_send_email_without_config_returns_false(self):
        self.assertFalse(notifier.send_email("s", "b"))

    def test_send_email_success(self):
        os.environ["SMTP_HOST"] = "smtp.example.com"
        os.environ["ALERT_EMAIL_TO"] = "to@example.com"
        os.environ["SMTP_PORT"] = "587"
        os.environ["SMTP_USER"] = "u"
        os.environ["SMTP_PASS"] = "p"
        fake_smtp = mock.MagicMock()
        fake_smtp.__enter__.return_value = fake_smtp
        with mock.patch.object(notifier.smtplib, "SMTP", return_value=fake_smtp):
            self.assertTrue(notifier.send_email("s", "b"))
        fake_smtp.login.assert_called_once_with("u", "p")
        fake_smtp.send_message.assert_called_once()

    def test_send_email_failure_returns_false(self):
        os.environ["SMTP_HOST"] = "smtp.example.com"
        os.environ["ALERT_EMAIL_TO"] = "to@example.com"
        with mock.patch.object(notifier.smtplib, "SMTP", side_effect=OSError("no route")):
            self.assertFalse(notifier.send_email("s", "b"))

    def test_send_alert_uses_both_configured_channels(self):
        os.environ["TELEGRAM_BOT_TOKEN"] = "T"
        os.environ["TELEGRAM_CHAT_ID"] = "C"
        os.environ["SMTP_HOST"] = "smtp.example.com"
        os.environ["ALERT_EMAIL_TO"] = "to@example.com"
        with mock.patch.object(notifier, "send_telegram", return_value=True) as tg, \
             mock.patch.object(notifier, "send_email", return_value=True) as em:
            self.assertTrue(notifier.send_alert("T", "M"))
        tg.assert_called_once()
        em.assert_called_once()

    def test_send_alert_survives_channel_exception(self):
        os.environ["TELEGRAM_BOT_TOKEN"] = "T"
        os.environ["TELEGRAM_CHAT_ID"] = "C"
        with mock.patch.object(notifier, "send_telegram", side_effect=RuntimeError("boom")):
            self.assertFalse(notifier.send_alert("T", "M"))


if __name__ == "__main__":
    unittest.main(verbosity=2)
