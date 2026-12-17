# Defects found while writing the new suite

Each one is captured as an `xfail(strict=True)` test, so it turns RED (XPASS) the moment you fix it and the marker must be removed.

| ID | Sev | Where | What happens | Test |
|---|---|---|---|---|
| D-01 | S1/S2 | `bot/main.py` step 3b (daily total loss breaker) | If no position is open and `realized_pnl <= -DAILY_TOTAL_MAX_LOSS`, the loop does `continue` without sleeping. It spins, re-saves state (fsync) and re-sends the Telegram alert every iteration. With default config (`RENKO_MAX_LOSS=5500` > `DAILY_TOTAL_MAX_LOSS=3000`) every max-loss exit triggers it. Your own `bot_*.log` shows the same warning 5x in 3 seconds. Fix: skip when already halted, or `time.sleep(...)` before `continue`. | E2E35, E2E35b |
| D-02 | S1 (needs your decision) | `bot/main.py` MTM + `bot/costs.py` | Entry is always `BUY` (CE for LONG, PE for SHORT) but SHORT pnl is booked as `entry - exit`. A bought put whose premium falls is a loss, yet it is booked as a profit and the MTM max-loss kill switch never fires for it. Log 2026-12-17: PE 247.05 -> 227.45 logged `gross=-1274`, journal later shows `+1274`; a `DAILY_TOTAL_MAX_LOSS` exit shows `+2985`. Existing tests UT-CST-02 / UT-MAIN-03 assert the flipped sign, so they would need to change too. | E2E100, E2E101 |
| D-03 | S3 | `bot/broker_dhan.py::_parse_ohlc_response` | One-row response with string timestamps raises IndexError (`len(df)//2 == 0`). Use `max(1, len(df)//2)`. | BRK22b |

Other observations (no test, your call):
- Failed entry orders retry every loop with an alert each time (no cool-down). In LIVE with "insufficient margin" this hammers the API every ~2s and spams Telegram.
- `trades_journal.csv` shows 4 Renko entries within one minute at 09:20 on the same contract, so check that only one bot process per state file runs (the instance lock is per `STATE_FILE`).
- `tests/test_ui.py::test_stop_falls_back_to_ctrl_break_then_terminate` only works on Windows; now skipped elsewhere.
