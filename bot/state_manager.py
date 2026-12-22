from __future__ import annotations

import json
import math
import os
import shutil
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any


@dataclass
class OpenPosition:
    strategy: str
    direction: str          # "LONG" (CE) or "SHORT" (PE)
    option_type: str        # "CE" or "PE"
    trading_symbol: str
    security_id: int
    strike: float
    expiry: str             # YYYY-MM-DD
    lots: int
    lot_size: int
    quantity: int
    entry_option_price: float
    entry_underlying: float
    stop_underlying: float
    target_underlying: float
    rr_armed: bool = False
    entry_time: str = ""
    order_id: str = ""
    sl_order_id: str = ""


@dataclass
class DailyState:
    session_date: str       # YYYY-MM-DD
    trades_completed: int = 0
    realized_pnl: float = 0.0
    halted_reason: str = ""
    open_position: dict[str, Any] | None = None
    engine_state: dict[str, Any] | None = None
    pending_orders: list[Any] | None = None


class StateManager:
    def __init__(self, path: Path, session_date: str, live_trading: bool | None = None) -> None:
        self.path = path
        self.session_date = session_date
        # Never infer live mode from a single env var here (2026-12-22):
        # live is decided once by bot.config.resolve_live_trading()'s
        # multi-factor gate and passed in explicitly. Unspecified = paper.
        self.live_trading = bool(live_trading) if live_trading is not None else False
        self.state = self._load_or_init()

    @property
    def backup_path(self) -> Path:
        return self.path.with_name(self.path.name + ".bak")

    def _parse_state_file(self, path: Path) -> DailyState | None:
        if not path.is_file():
            return None
        try:
            raw = json.loads(path.read_text(encoding="utf-8"))
            if isinstance(raw, dict) and raw.get("session_date") == self.session_date:
                # Validate before trusting: json.loads accepts NaN/Infinity,
                # and a nan realized_pnl silently disabled the daily-loss
                # cap; a malformed open_position crashed get_open_position()
                # in the main loop (audit 2026-12-19). Invalid -> None, so
                # the caller falls back to backup / corrupt-halt.
                realized = float(raw.get("realized_pnl", 0.0))
                trades = int(raw.get("trades_completed", 0))
                if not math.isfinite(realized) or trades < 0:
                    return None
                open_pos = raw.get("open_position")
                if open_pos is not None:
                    if not isinstance(open_pos, dict):
                        return None
                    required = {
                        "strategy", "direction", "option_type", "trading_symbol",
                        "security_id", "strike", "expiry", "lots", "lot_size",
                        "quantity", "entry_option_price", "entry_underlying",
                        "stop_underlying", "target_underlying",
                    }
                    allowed = required | {"rr_armed", "entry_time", "order_id", "sl_order_id"}
                    if not required.issubset(open_pos) or not set(open_pos).issubset(allowed):
                        return None
                    for num_key in ("strike", "entry_option_price", "entry_underlying",
                                    "stop_underlying", "target_underlying"):
                        if not math.isfinite(float(open_pos[num_key])):
                            return None
                    if int(open_pos["quantity"]) <= 0 or int(open_pos["lot_size"]) <= 0:
                        return None
                return DailyState(
                    session_date=self.session_date,
                    trades_completed=int(raw.get("trades_completed", 0)),
                    realized_pnl=float(raw.get("realized_pnl", 0.0)),
                    halted_reason=str(raw.get("halted_reason", "")),
                    open_position=raw.get("open_position"),
                    engine_state=raw.get("engine_state") if isinstance(raw.get("engine_state"), dict) else None,
                    pending_orders=raw.get("pending_orders") if isinstance(raw.get("pending_orders"), list) else None,
                )
        except Exception:
            return None
        return None

    def _load_or_init(self) -> DailyState:
        loaded = self._parse_state_file(self.path)
        if loaded is not None:
            return loaded
        backup = self._parse_state_file(self.backup_path)
        if backup is not None:
            self.state = backup
            self._save(backup)  # restore main file from the good backup
            return backup
        # Fail closed (Bug Hunter, 2026-12-18): if a state file exists but
        # neither it nor the backup parses for today, starting fresh would
        # silently forget realized PnL / an open position / a halt. Only a
        # valid file for a DIFFERENT date is a legitimate fresh start.
        corrupt = False
        for candidate in (self.path, self.backup_path):
            if not candidate.is_file():
                continue
            try:
                raw = json.loads(candidate.read_text(encoding="utf-8"))
                if isinstance(raw, dict) and raw.get("session_date") not in (None, self.session_date):
                    continue  # yesterday's state: fresh start is correct
            except Exception:
                pass
            corrupt = True
            try:  # preserve evidence before overwriting
                shutil.copy2(candidate, candidate.with_name(candidate.name + ".corrupt"))
            except Exception:
                pass
        fresh = DailyState(
            session_date=self.session_date,
            halted_reason="STATE_CORRUPT_MAX_LOSS" if corrupt else "",
        )
        self._save(fresh)
        return fresh

    def _save(self, st: DailyState) -> None:
        # Keep a backup copy of the last valid state before replacing it.
        if self._parse_state_file(self.path) is not None:
            try:
                shutil.copy2(self.path, self.backup_path)
            except Exception:
                pass
        tmp = self.path.with_suffix(".json.tmp")
        # allow_nan=False: NaN/Infinity must never be persisted as state
        # (json would write invalid JSON that reloads as corrupt-halt).
        payload = json.dumps(asdict(st), indent=2, allow_nan=False)
        with open(tmp, "w", encoding="utf-8") as f:
            f.write(payload)
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp, self.path)

    def get_open_position(self) -> OpenPosition | None:
        if not self.state.open_position:
            return None
        return OpenPosition(**self.state.open_position)

    def set_open_position(self, pos: OpenPosition | None) -> None:
        self.state.open_position = asdict(pos) if pos is not None else None
        self._save(self.state)

    def record_closed_trade(self, pnl: float, halt_reason: str = "") -> None:
        if not math.isfinite(float(pnl)):
            # A nan/inf PnL would poison realized_pnl and disable the
            # daily-loss cap on every later comparison. Halt instead.
            self.state.open_position = None
            self.state.trades_completed += 1
            self.state.halted_reason = halt_reason or "NON_FINITE_PNL"
            self._save(self.state)
            return
        self.state.open_position = None
        self.state.trades_completed += 1
        self.state.realized_pnl = round(self.state.realized_pnl + float(pnl), 2)
        if halt_reason:
            self.state.halted_reason = halt_reason
        self._save(self.state)

    def set_halt(self, reason: str) -> None:
        self.state.halted_reason = reason
        self._save(self.state)

    def get_engine_state(self) -> dict:
        return dict(self.state.engine_state or {})

    def set_engine_state(self, engine_state: dict) -> None:
        self.state.engine_state = dict(engine_state)
        self._save(self.state)

    def get_pending_orders(self) -> list:
        return list(self.state.pending_orders or [])

    def set_pending_orders(self, orders: list) -> None:
        self.state.pending_orders = list(orders)
        self._save(self.state)

    @property
    def current_state(self) -> DailyState:
        return self.state

    def can_open_new_trade(self) -> tuple[bool, str]:
        # Paper mirrors live exactly (audit P1/P2, 2026-12-19): max 1
        # completed trade/day/process and ANY halt blocks a fresh entry.
        # Paper evidence gathered under looser limits would not describe
        # the live behaviour it is meant to validate.
        if self.state.open_position is not None:
            return False, "Position already open"
        if self.state.halted_reason:
            return False, f"Halted: {self.state.halted_reason}"
        if self.state.trades_completed >= 1:
            return False, "Daily max 1 trade already completed"
        return True, "OK"


def daily_loss_breached(realized_pnl: float, unrealized_pnl: float, limit: float) -> bool:
    """True when total day PnL (realized + unrealized) reaches -limit. limit <= 0 disables."""
    try:
        cap = float(limit)
    except (TypeError, ValueError):
        return False
    if not math.isfinite(cap):  # nan/inf cap must not disable the breaker
        return True
    if cap <= 0:
        return False
    try:
        total = float(realized_pnl) + float(unrealized_pnl)
    except (TypeError, ValueError):
        return False
    if not math.isfinite(total):
        return True
    return total <= -abs(cap)