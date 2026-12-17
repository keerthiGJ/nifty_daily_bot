from __future__ import annotations

from dataclasses import asdict, dataclass, field
from datetime import datetime
from enum import Enum
from typing import Any


class OrderState(str, Enum):
    CREATED = "CREATED"
    SUBMITTED = "SUBMITTED"
    OPEN = "OPEN"
    PARTIALLY_FILLED = "PARTIALLY_FILLED"
    FILLED = "FILLED"
    CANCEL_PENDING = "CANCEL_PENDING"
    CANCELLED = "CANCELLED"
    REJECTED = "REJECTED"
    UNKNOWN = "UNKNOWN"


VALID_TRANSITIONS: dict[OrderState, set[OrderState]] = {
    OrderState.CREATED: {OrderState.SUBMITTED, OrderState.REJECTED, OrderState.CANCELLED},
    OrderState.SUBMITTED: {OrderState.OPEN, OrderState.PARTIALLY_FILLED, OrderState.FILLED,
                          OrderState.REJECTED, OrderState.CANCELLED, OrderState.UNKNOWN},
    OrderState.OPEN: {OrderState.PARTIALLY_FILLED, OrderState.FILLED, OrderState.CANCEL_PENDING,
                      OrderState.CANCELLED, OrderState.REJECTED, OrderState.UNKNOWN},
    OrderState.PARTIALLY_FILLED: {OrderState.PARTIALLY_FILLED, OrderState.FILLED,
                                  OrderState.CANCEL_PENDING, OrderState.CANCELLED,
                                  OrderState.REJECTED, OrderState.UNKNOWN},
    OrderState.CANCEL_PENDING: {OrderState.CANCELLED, OrderState.PARTIALLY_FILLED,
                               OrderState.FILLED, OrderState.UNKNOWN},
    OrderState.FILLED: set(),
    OrderState.CANCELLED: set(),
    OrderState.REJECTED: set(),
    OrderState.UNKNOWN: {OrderState.OPEN, OrderState.PARTIALLY_FILLED, OrderState.FILLED,
                        OrderState.CANCELLED, OrderState.REJECTED, OrderState.UNKNOWN},
}


@dataclass
class OrderRecord:
    order_id: str
    side: str                      # BUY / SELL
    trading_symbol: str
    security_id: int
    requested_qty: int
    filled_qty: int = 0
    remaining_qty: int = 0
    avg_fill_price: float = 0.0
    state: OrderState = OrderState.CREATED
    tag: str = ""
    last_update: str = ""

    def __post_init__(self) -> None:
        if self.remaining_qty <= 0 and self.requested_qty > 0:
            self.remaining_qty = self.requested_qty - self.filled_qty
        if not self.last_update:
            self.last_update = datetime.now().strftime("%Y-%m-%d %H:%M:%S")

    @property
    def is_terminal(self) -> bool:
        return self.state in (OrderState.FILLED, OrderState.CANCELLED, OrderState.REJECTED)

    def apply_fill(self, filled: int, price: float) -> None:
        self.filled_qty = int(filled)
        self.remaining_qty = max(0, self.requested_qty - self.filled_qty)
        if price and price > 0:
            self.avg_fill_price = float(price)
        self.last_update = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        if self.remaining_qty <= 0:
            self.state = OrderState.FILLED
        elif self.filled_qty > 0:
            self.state = OrderState.PARTIALLY_FILLED
        else:
            self.state = OrderState.OPEN

    def transition(self, new_state: OrderState) -> bool:
        if new_state == self.state:
            return True
        if new_state in VALID_TRANSITIONS.get(self.state, set()):
            self.state = new_state
            self.last_update = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
            return True
        return False

    def to_dict(self) -> dict[str, Any]:
        d = asdict(self)
        d["state"] = self.state.value
        return d

    @classmethod
    def from_dict(cls, raw: dict[str, Any]) -> "OrderRecord":
        state = raw.get("state", "CREATED")
        try:
            state = OrderState(state)
        except ValueError:
            state = OrderState.UNKNOWN
        return cls(
            order_id=str(raw.get("order_id", "")),
            side=str(raw.get("side", "")).upper(),
            trading_symbol=str(raw.get("trading_symbol", "")),
            security_id=int(raw.get("security_id", 0) or 0),
            requested_qty=int(raw.get("requested_qty", 0) or 0),
            filled_qty=int(raw.get("filled_qty", 0) or 0),
            remaining_qty=int(raw.get("remaining_qty", 0) or 0),
            avg_fill_price=float(raw.get("avg_fill_price", 0.0) or 0.0),
            state=state,
            tag=str(raw.get("tag", "")),
            last_update=str(raw.get("last_update", "")),
        )


def parse_partial_info(info: str) -> tuple[str, int] | None:
    """Parse 'PARTIAL|order_id|filled_qty' info string. Returns (order_id, filled_qty) or None."""
    if not isinstance(info, str) or not info.startswith("PARTIAL|"):
        return None
    parts = info.split("|")
    if len(parts) < 3:
        return None
    try:
        return parts[1], int(float(parts[2]))
    except (TypeError, ValueError):
        return None
