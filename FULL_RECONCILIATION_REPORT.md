# Full Broker Startup Reconciliation

## Summary
Replaced the coarse "broker has any position while local empty" check with a full
field-by-field comparison between broker positions and local state.

## Compared fields
- Trading symbol (exact match)
- Security ID (exact match)
- Net quantity (exact match)
- Product type (intraday aliases accepted)
- Pending orders (best-effort, when broker exposes order list)

## Handled cases
- Broker API unavailable -> HALT.
- Multiple broker positions -> HALT.
- Broker open, local empty -> HALT (`BROKER_POSITION_UNRECONCILED`).
- Local open, broker flat -> HALT (`BROKER_POSITION_UNRECONCILED`).
- Security ID / symbol / quantity / product mismatch -> HALT (`BROKER_RECONCILIATION_FAILED`).
- Pending orders with no local position -> HALT.
- Broker flat + local flat -> OK.
- Both present and matching -> OK.

## Safety properties
- Never overwrites local state to hide mismatches.
- Halts and alerts; requires manual recovery.
- Preserves existing state on failure.

## Changed files
- `bot/main.py` (startup reconciliation block)

## Tests
- Full E2E suite: 66 passed.
- Full suite: 497 passed, 1 skipped.