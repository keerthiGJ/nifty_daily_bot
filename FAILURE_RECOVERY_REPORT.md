# Failure Recovery Report

## Scope
Mocked broker and simulated failures only. No real orders.

## Covered scenarios
- Broker API timeout, invalid/empty response -> order rejected, no duplicate.
- Auth failure -> spread guard fails closed in LIVE.
- Missing LTP -> 0.0, entries blocked.
- Duplicate BUY refused on existing activity.
- SELL on flat book reconciled.
- UNKNOWN status not claimed as fill.
- State corruption (invalid JSON, empty, missing) -> safe start or restore from backup.
- Halt reason persists across restart.
- Daily loss breaker.
- Order state machine invalid transitions rejected.
- Partial-fill record tracking.

## Unresolved risks
- Live broker field-name variations not exercised.
- Restart-during-partial-fill E2E not simulated (mocked at unit level).