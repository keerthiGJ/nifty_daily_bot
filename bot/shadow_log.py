"""Renko shadow log — measurement only, never gates or places trades.

Context (2026-12-18): Renko box15/rev2 real-premium validation gave
PF 1.105 / net +Rs.15,751 (both years positive) but +Rs.130/trade cost
stress PF 0.944 — shadow only, NOT proven (results/real_premium_validation.md).
This log accumulates paper-session evidence for that candidate so a future
verdict rests on forward paper data, not the selection-biased backtest.

Append-only CSV. One row per completed Renko paper trade, written at exit
(signal/entry fields captured then). Duplicate guard on shadow_id.
Never raises into the bot loop; a failed shadow write must not affect trading.
"""
from __future__ import annotations

import csv
import logging
import os
from pathlib import Path

from bot.costs import net_trade_pnl
from bot.log_utils import file_lock

log = logging.getLogger("nifty_bot")

BASE_DIR = Path(__file__).resolve().parent.parent
STALE_QUOTE_MAX_AGE_SECONDS = 150.0

SHADOW_FIELDS = [
    "shadow_id",
    "session_date",
    "signal_time",
    "strategy",
    "renko_box_size",
    "renko_reversal_ratio",
    "direction",
    "option_type",
    "strike",
    "trading_symbol",
    "quantity",
    "entry_premium",
    "entry_premium_source",
    "entry_quote_age_seconds",
    "exit_time",
    "exit_premium",
    "exit_premium_source",
    "exit_quote_age_seconds",
    "stale_quote_flag",
    "exit_reason",
    "gross_pnl",
    "charges",
    "pnl",
    "mode",
    "note",
]


def shadow_log_path() -> Path:
    raw = os.getenv("RENKO_SHADOW_LOG_FILE", "").strip()
    if raw:
        p = Path(raw)
        return p if p.is_absolute() else BASE_DIR / p
    return BASE_DIR / "renko_shadow_log.csv"


def make_shadow_id(session_date: str, signal_time: str, direction: str, strike) -> str:
    return f"{session_date}|{signal_time}|{direction}|{strike}"


def _stale_flag(entry_age, exit_age) -> str:
    """Y if any known quote age exceeds the stale threshold, N if all known
    ages are fresh, 'unknown' when no age was recorded (never invented)."""
    ages = []
    for a in (entry_age, exit_age):
        try:
            if a is not None and str(a) != "":
                ages.append(float(a))
        except (TypeError, ValueError):
            continue
    if not ages:
        return "unknown"
    return "Y" if any(a > STALE_QUOTE_MAX_AGE_SECONDS for a in ages) else "N"


def append_renko_shadow(
    *,
    session_date: str,
    signal_time: str,
    direction: str,
    option_type: str = "",
    strike="",
    trading_symbol: str = "",
    quantity: int = 0,
    entry_premium: float = 0.0,
    entry_premium_source: str = "paper_fill",
    entry_quote_age_seconds=None,
    exit_time: str = "",
    exit_premium: float = 0.0,
    exit_premium_source: str = "paper_fill",
    exit_quote_age_seconds=None,
    exit_reason: str = "",
    renko_box_size="",
    renko_reversal_ratio="",
    charges_enabled: bool = True,
    brokerage_per_order: float = 20.0,
    mode: str = "PAPER",
    note: str = "shadow only; Renko PF1.105 stress0.944 not proven",
    path: Path | None = None,
) -> bool:
    """Append one Renko shadow row. Returns True if written, False if
    duplicate/skipped/failed. Never raises, never gates a trade."""
    try:
        if str(mode).upper() != "PAPER":
            return False  # shadow evidence is paper-only by design
        target = Path(path) if path is not None else shadow_log_path()
        shadow_id = make_shadow_id(session_date, signal_time, direction, strike)
        gross, charges, pnl = net_trade_pnl(
            float(entry_premium), float(exit_premium), int(quantity),
            charges_enabled=charges_enabled,
            brokerage_per_order=brokerage_per_order,
        )
        row = {
            "shadow_id": shadow_id,
            "session_date": session_date,
            "signal_time": signal_time,
            "strategy": "Renko",
            "renko_box_size": renko_box_size,
            "renko_reversal_ratio": renko_reversal_ratio,
            "direction": direction,
            "option_type": option_type,
            "strike": strike,
            "trading_symbol": trading_symbol,
            "quantity": int(quantity),
            "entry_premium": round(float(entry_premium), 2),
            "entry_premium_source": entry_premium_source,
            "entry_quote_age_seconds": "" if entry_quote_age_seconds is None else entry_quote_age_seconds,
            "exit_time": exit_time,
            "exit_premium": round(float(exit_premium), 2),
            "exit_premium_source": exit_premium_source,
            "exit_quote_age_seconds": "" if exit_quote_age_seconds is None else exit_quote_age_seconds,
            "stale_quote_flag": _stale_flag(entry_quote_age_seconds, exit_quote_age_seconds),
            "exit_reason": exit_reason,
            "gross_pnl": gross,
            "charges": charges,
            "pnl": pnl,
            "mode": "PAPER",
            "note": note,
        }
        target.parent.mkdir(parents=True, exist_ok=True)
        with file_lock(target):
            new_file = not target.is_file()
            if not new_file:
                with target.open("r", newline="", encoding="utf-8") as fh:
                    for existing in csv.DictReader(fh):
                        if str(existing.get("shadow_id", "")) == shadow_id:
                            return False  # duplicate guard: append-only, no rewrite
            with target.open("a", newline="", encoding="utf-8") as fh:
                writer = csv.DictWriter(fh, fieldnames=SHADOW_FIELDS)
                if new_file:
                    writer.writeheader()
                writer.writerow(row)
        return True
    except Exception as exc:  # measurement must never break the bot loop
        log.warning("Renko shadow log write failed: %s", exc)
        return False
