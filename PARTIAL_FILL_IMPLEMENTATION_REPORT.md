# Partial-Fill Implementation Report

## Summary
Added partial-fill awareness to the broker execution layer and main loop, plus an
order state machine module. Existing safety fixes preserved.

## Changes
- `bot/broker_dhan.py`: `_order_filled_qty()` parses traded/requested qty from broker;
  `execute_market_order()` detects partial fills and returns `PARTIAL|order_id|filled_qty`
  instead of claiming a full fill. Partial fills on cancelled/rejected remainders handled.
- `bot/order_state.py`: new `OrderState` enum, `OrderRecord` dataclass, transition table,
  `parse_partial_info()` helper.
- `bot/main.py`: entry records actual filled quantity and alerts; exit keeps position
  open on partial sell until broker confirms flat; emergency flatten handles partial
  square-off and retries.
- `bot/state_manager.py`: `pending_orders` persisted in `DailyState` with get/set helpers.

## Failure scenarios covered
- Partial BUY (25/50/75) detected via tradedQty.
- Partial SELL keeps remaining position open.
- Cancelled/rejected remainder with partial fill recorded.
- UNKNOWN orders never resubmitted (existing behavior retained).

## Tests
- `tests/test_partial_fill.py`: 5 passed.
- Full suite: 497 + 5 new = 502 passed, 1 skipped.

## Remaining limitations
- Broker must report tradedQty; if absent, treat as full fill (existing behavior).
- Partial-fill E2E scenarios rely on mocked broker; live broker field names may vary.