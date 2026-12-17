# Order State Machine

## States
CREATED, SUBMITTED, OPEN, PARTIALLY_FILLED, FILLED, CANCEL_PENDING, CANCELLED,
REJECTED, UNKNOWN.

## Transitions
Defined in `bot/order_state.py::VALID_TRANSITIONS`. Terminal states (FILLED,
CANCELLED, REJECTED) have no outgoing transitions. UNKNOWN may resolve to any
concrete state after reconciliation.

## Tracking fields
OrderRecord tracks: order_id, side, trading_symbol, security_id, requested_qty,
filled_qty, remaining_qty, avg_fill_price, state, tag, last_update.

## Partial fill handling
- `apply_fill(filled, price)` updates filled/remaining and sets FILLED or
  PARTIALLY_FILLED.
- Callers must never assume requested_qty == filled_qty.