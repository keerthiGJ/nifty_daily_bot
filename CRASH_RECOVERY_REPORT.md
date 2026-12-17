# Crash Recovery Report

## Verified
- State file corruption restores from backup when available.
- Missing/empty state starts fresh.
- Halt reason persists across process restart (StateManager reload).
- Startup reconciliation halts on broker/local mismatch (implemented in prior phase).

## Not simulated end-to-end
- Actual process crash injection during order submission (requires process-level harness; not added). Recovery logic relies on startup reconciliation + resolve_order.