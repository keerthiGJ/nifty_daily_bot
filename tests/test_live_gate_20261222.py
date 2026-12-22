"""Live-trading multi-factor gate + tracked-data hygiene (2026-12-22).

A single env flip (LIVE_TRADING=true) must never enable real orders.
Live requires env + exact confirm phrase + today's confirmation file;
anything missing/wrong/stale refuses to start (fail closed), and paper
is the default. Also guards that large data/journal/env files stay
untracked in this (public) repo.
"""
from __future__ import annotations

import subprocess
from datetime import date, timedelta
from pathlib import Path

import pytest

from bot.config import (
    LIVE_CONFIRM_PHRASE,
    BotConfig,
    resolve_live_trading,
)
from bot.state_manager import StateManager

ROOT = Path(__file__).resolve().parent.parent
TODAY = date(2026, 12, 22)


@pytest.fixture()
def gate_env(monkeypatch, tmp_path):
    """Clean gate env pointing the confirmation file into tmp_path."""
    for key in ("LIVE_TRADING", "LIVE_TRADING_CONFIRM", "LIVE_CONFIRMATION_FILE"):
        monkeypatch.delenv(key, raising=False)
    flag = tmp_path / "live_trading_enabled.flag"
    monkeypatch.setenv("LIVE_CONFIRMATION_FILE", str(flag))
    return monkeypatch, flag


def _arm(monkeypatch, flag, *, when=TODAY, phrase=LIVE_CONFIRM_PHRASE):
    monkeypatch.setenv("LIVE_TRADING", "true")
    monkeypatch.setenv("LIVE_TRADING_CONFIRM", phrase)
    flag.write_text(f"ENABLE_LIVE_TRADING {when.isoformat()}\n", encoding="utf-8")


# --- paper is the default -------------------------------------------------

def test_unset_is_paper(gate_env):
    monkeypatch, _ = gate_env
    assert resolve_live_trading(ROOT, today=TODAY) is False


@pytest.mark.parametrize("raw", ["false", "0", "no", "off", "", "  "])
def test_false_variants_are_paper_even_with_other_factors(gate_env, raw):
    monkeypatch, flag = gate_env
    _arm(monkeypatch, flag)
    monkeypatch.setenv("LIVE_TRADING", raw)
    assert resolve_live_trading(ROOT, today=TODAY) is False


def test_confirm_and_flag_without_env_stay_paper(gate_env):
    monkeypatch, flag = gate_env
    monkeypatch.setenv("LIVE_TRADING_CONFIRM", LIVE_CONFIRM_PHRASE)
    flag.write_text(f"ENABLE_LIVE_TRADING {TODAY.isoformat()}\n", encoding="utf-8")
    assert resolve_live_trading(ROOT, today=TODAY) is False


# --- single-factor flips refuse to start (fail closed) --------------------

def test_env_flip_alone_refuses(gate_env):
    monkeypatch, _ = gate_env
    monkeypatch.setenv("LIVE_TRADING", "true")
    with pytest.raises(ValueError, match="live-trading gate is incomplete"):
        resolve_live_trading(ROOT, today=TODAY)


def test_env_plus_confirm_without_file_refuses(gate_env):
    monkeypatch, _ = gate_env
    monkeypatch.setenv("LIVE_TRADING", "true")
    monkeypatch.setenv("LIVE_TRADING_CONFIRM", LIVE_CONFIRM_PHRASE)
    with pytest.raises(ValueError, match="confirmation file"):
        resolve_live_trading(ROOT, today=TODAY)


def test_env_plus_file_without_confirm_refuses(gate_env):
    monkeypatch, flag = gate_env
    monkeypatch.setenv("LIVE_TRADING", "true")
    flag.write_text(f"ENABLE_LIVE_TRADING {TODAY.isoformat()}\n", encoding="utf-8")
    with pytest.raises(ValueError, match="LIVE_TRADING_CONFIRM"):
        resolve_live_trading(ROOT, today=TODAY)


@pytest.mark.parametrize(
    "phrase", ["yes", "true", "i_understand_real_money", "I_UNDERSTAND_REAL_MONEY!", " I_UNDERSTAND_REAL_MONEYY"]
)
def test_wrong_confirm_phrase_refuses(gate_env, phrase):
    monkeypatch, flag = gate_env
    _arm(monkeypatch, flag, phrase=phrase)
    with pytest.raises(ValueError, match="LIVE_TRADING_CONFIRM"):
        resolve_live_trading(ROOT, today=TODAY)


@pytest.mark.parametrize("when", [TODAY - timedelta(days=1), TODAY + timedelta(days=1)])
def test_stale_or_future_flag_refuses(gate_env, when):
    monkeypatch, flag = gate_env
    _arm(monkeypatch, flag, when=when)
    with pytest.raises(ValueError, match="confirmation file"):
        resolve_live_trading(ROOT, today=TODAY)


@pytest.mark.parametrize("content", ["", "ENABLE_LIVE_TRADING\n", "live please\n",
                                     f"ENABLE_LIVE_TRADING {TODAY.isoformat()} extra\n"])
def test_malformed_flag_content_refuses(gate_env, content):
    monkeypatch, flag = gate_env
    _arm(monkeypatch, flag)
    flag.write_text(content, encoding="utf-8")
    with pytest.raises(ValueError, match="confirmation file"):
        resolve_live_trading(ROOT, today=TODAY)


def test_flag_path_is_directory_refuses(gate_env, tmp_path):
    monkeypatch, flag = gate_env
    _arm(monkeypatch, flag)
    flag.unlink()
    flag.mkdir()
    with pytest.raises(ValueError, match="confirmation file"):
        resolve_live_trading(ROOT, today=TODAY)


def test_live_trading_typo_refuses(gate_env):
    monkeypatch, _ = gate_env
    monkeypatch.setenv("LIVE_TRADING", "ture")
    with pytest.raises(ValueError, match="LIVE_TRADING"):
        resolve_live_trading(ROOT, today=TODAY)


# --- all three factors: live (and only then) ------------------------------

def test_all_three_factors_enable_live(gate_env):
    monkeypatch, flag = gate_env
    _arm(monkeypatch, flag)
    assert resolve_live_trading(ROOT, today=TODAY) is True


def test_flag_with_surrounding_lines_and_whitespace_ok(gate_env):
    monkeypatch, flag = gate_env
    _arm(monkeypatch, flag)
    flag.write_text(
        f"# armed by owner\n  ENABLE_LIVE_TRADING {TODAY.isoformat()}  \n",
        encoding="utf-8",
    )
    assert resolve_live_trading(ROOT, today=TODAY) is True


def test_from_env_single_flip_refuses_to_build_config(gate_env):
    monkeypatch, _ = gate_env
    monkeypatch.setenv("LIVE_TRADING", "true")
    with pytest.raises(ValueError, match="live-trading gate"):
        BotConfig.from_env()


def test_from_env_paper_by_default(gate_env):
    monkeypatch, _ = gate_env
    monkeypatch.setenv("LIVE_TRADING", "false")
    assert BotConfig.from_env().live_trading is False


# --- StateManager must not infer live from env ----------------------------

def test_state_manager_env_flip_alone_stays_paper(tmp_path, monkeypatch):
    monkeypatch.setenv("LIVE_TRADING", "true")
    sm = StateManager(tmp_path / "s.json", "2026-12-22")
    assert sm.live_trading is False


def test_state_manager_explicit_live_still_works(tmp_path):
    sm = StateManager(tmp_path / "s.json", "2026-12-22", live_trading=True)
    assert sm.live_trading is True


# --- UI live start stays locked unless the gate is armed ------------------

def test_ui_live_start_refused_when_gate_incomplete(monkeypatch):
    from unittest import mock

    from bot import ui

    monkeypatch.setenv("LIVE_TRADING", "true")
    monkeypatch.delenv("LIVE_TRADING_CONFIRM", raising=False)
    monkeypatch.setenv("LIVE_CONFIRMATION_FILE", "/nonexistent/live.flag")
    with mock.patch.object(ui, "_find_bot_process", return_value=None):
        with mock.patch.object(ui.subprocess, "Popen") as popen:
            ok, msg = ui._start_bot("live")
    assert ok is False
    assert "LIVE start refused" in msg
    popen.assert_not_called()


# --- repo hygiene: data / journal / env files stay untracked --------------

def test_gitignore_covers_flag_data_journals_env():
    text = (ROOT / ".gitignore").read_text(encoding="utf-8")
    for needle in ("live_trading_enabled.flag", "data/*.csv", ".env",
                   "*trades_journal*", "*paper_sessions*", "*.pem", "*.key"):
        assert needle in text, needle


def test_env_example_ships_paper_with_blank_confirm():
    text = (ROOT / ".env.example").read_text(encoding="utf-8")
    assert "\nLIVE_TRADING=false\n" in "\n" + text
    assert "\nLIVE_TRADING_CONFIRM=\n" in "\n" + text
    assert "LIVE_TRADING=true" not in text.replace(
        "#   1. LIVE_TRADING=true", ""
    )


def test_large_data_and_journal_files_not_tracked():
    if not (ROOT / ".git").exists():
        pytest.skip("not a git checkout")
    tracked = subprocess.check_output(
        ["git", "ls-files"], cwd=ROOT, text=True
    ).splitlines()
    banned = {
        "data/api-scrip-master.csv",
        "data/nifty_1m_history.csv",
        ".env",
        "trades_journal.csv",
        "paper_sessions.csv",
        "bot_state.json",
        "live_trading_enabled.flag",
    }
    assert not (banned & set(tracked)), banned & set(tracked)
