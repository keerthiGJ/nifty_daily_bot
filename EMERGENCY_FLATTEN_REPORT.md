# Emergency Auto-Flatten on Protective SL Failure

## Summary
When protective SL placement fails in LIVE mode, the bot now halts new entries
and emergency-flattens the just-opened position instead of leaving it unprotected.

## Behavior
1. Protective SL placement fails.
2. `BROKER_SL_FAILED` halt activated (blocks new entries).
3. Urgent Telegram alert sent ("Protective SL failed").
4. Emergency flatten loop (max 3 attempts):
   - Fetch actual broker position (preferred over local quantity).
   - If broker shows no activity yet (lag), fall back to local quantity once.
   - Submit SELL for the actual open quantity.
   - Verify broker position is flat.
   - Reconcile unconfirmed orders via `resolve_order`; never blindly repeat.
5. Journal the trade with exit reason `BROKER_SL_FAILED`.
6. If flatten cannot be confirmed, send "Emergency flatten failed" alert and keep
   trading halted (manual intervention required).
7. Trading stays halted until manual reset.

## Safety properties
- Never assumes an order succeeded from API response alone.
- Never blindly repeats market orders; reconciles first.
- Prefers broker quantity; local quantity used only as fallback on first attempt.
- No duplicate square-off: position is re-checked before each attempt.
- Audit trail via trade journal and alerts.

## Changed files
- `bot/main.py` (SL failure branch + emergency flatten loop)

## Tests
- `test_E2E94_sl_place_failure_alerts_and_trade_continues` updated to expect
  flatten and still passes.
- Full suite: 497 passed, 1 skipped.