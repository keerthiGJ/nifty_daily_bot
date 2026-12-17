from __future__ import annotations

import json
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
        if live_trading is None:
            self.live_trading = str(os.getenv("LIVE_TRADING", "false")).strip().lower() in ("1", "true", "yes", "on")
        else:
            self.live_trading = bool(live_trading)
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
        fresh = DailyState(session_date=self.session_date)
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
        payload = json.dumps(asdict(st), indent=2)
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
        is_live = self.live_trading
        if self.state.open_position is not None:
            return False, "Position already open"
        if is_live:
            if self.state.halted_reason:
                return False, f"Halted: {self.state.halted_reason}"
            if self.state.trades_completed >= 1:
                return False, "Daily max 1 trade already completed"
        else:
            if str(self.state.halted_reason or "").upper().endswith("MAX_LOSS"):
                return False, f"Halted: {self.state.halted_reason}"
        return True, "OK"


def daily_loss_breached(realized_pnl: float, unrealized_pnl: float, limit: float) -> bool:
    """True when total day PnL (realized + unrealized) reaches -limit. limit <= 0 disables."""
    try:
        cap = float(limit)
    except (TypeError, ValueError):
        return False
    if cap <= 0:
        return False
    try:
        return (float(realized_pnl) + float(unrealized_pnl)) <= -abs(cap)
    except (TypeError, ValueError):
        return False