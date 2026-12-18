"""Renko shadow log: append-only, duplicate guard, stale flag, paper-only."""
from __future__ import annotations

import csv

from bot.shadow_log import SHADOW_FIELDS, append_renko_shadow


def _row(path, **over):
    kw = dict(
        session_date="2026-12-21", signal_time="10:15:00", direction="LONG",
        option_type="CE", strike=25750, trading_symbol="NIFTY25750CE",
        quantity=65, entry_premium=120.0, renko_box_size=15, renko_reversal_ratio=2, exit_time="2026-12-21 11:00:00",
        exit_premium=140.0, exit_reason="TARGET", path=path,
    )
    kw.update(over)
    return append_renko_shadow(**kw)


def _read(path):
    with path.open(newline="", encoding="utf-8") as fh:
        return list(csv.DictReader(fh))


def test_append_writes_row_with_charges(tmp_path):
    p = tmp_path / "renko_shadow_log.csv"
    assert _row(p) is True
    rows = _read(p)
    assert len(rows) == 1
    r = rows[0]
    assert list(r.keys()) == SHADOW_FIELDS
    assert r["strategy"] == "Renko" and r["mode"] == "PAPER"
    assert float(r["gross_pnl"]) == 1300.0
    assert float(r["charges"]) > 0
    assert float(r["pnl"]) == round(1300.0 - float(r["charges"]), 2)
    assert r["entry_premium_source"] == "paper_fill"
    assert r["renko_box_size"] == "15" and r["renko_reversal_ratio"] == "2"
    assert r["stale_quote_flag"] == "unknown"  # no age recorded, not invented


def test_duplicate_guard(tmp_path):
    p = tmp_path / "s.csv"
    assert _row(p) is True
    assert _row(p) is False
    assert len(_read(p)) == 1
    # different signal time is a new row (append-only)
    assert _row(p, signal_time="12:00:00") is True
    assert len(_read(p)) == 2


def test_stale_flag(tmp_path):
    p = tmp_path / "s.csv"
    assert _row(p, entry_quote_age_seconds=10, exit_quote_age_seconds=20) is True
    assert _read(p)[0]["stale_quote_flag"] == "N"
    assert _row(p, signal_time="13:00:00", exit_quote_age_seconds=600) is True
    assert _read(p)[1]["stale_quote_flag"] == "Y"


def test_live_mode_never_writes(tmp_path):
    p = tmp_path / "s.csv"
    assert _row(p, mode="LIVE") is False
    assert not p.exists()


def test_never_raises_on_bad_input(tmp_path):
    p = tmp_path / "s.csv"
    assert append_renko_shadow(session_date="x", signal_time="y", direction="LONG",
                               entry_premium="bad", path=p) is False
