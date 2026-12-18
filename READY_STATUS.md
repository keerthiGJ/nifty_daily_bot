# Ready Status — 2026-12-18 (paper only)

Keerthi approved running/fixing this repo after the execution-risk warning.
Separate from the current bot (`nifty-options-bot`); strategy unchanged
(Renko Mon/Tue/Thu/Fri, Bollinger Wed, ORB separate process).

## Tests

- Before fixes: **541 passed, 1 skipped** (pytest, deps in a throwaway venv)
- After fixes: **546 passed, 1 skipped** (5 new tests)
- After Renko shadow-log (below): **551 passed, 1 skipped** (5 new tests)
- `python -m compileall bot backtest_bot scripts tests test_cases` — clean
- No broker network calls, no real credentials, no live orders during testing
  (conftest isolates env/state, `LIVE_TRADING=False`, broker mocked)

## Bugs / risks fixed

1. **TOTP auto-login disabled by default.** `renew_access_token` now raises
   unless `ALLOW_TOTP_AUTO_LOGIN=I_UNDERSTAND_THE_RISK` is set explicitly.
   `preopen_check.py` reports an invalid token for manual renewal and warns
   if PIN/TOTP secret are still present in `.env`. README/`.env.example`
   no longer instruct storing PIN/TOTP secret. (Storing them defeats 2FA.)
2. **Combined daily loss cap leak fixed.** Renko and ORB are separate
   processes with separate state; the account cap (`DAILY_TOTAL_MAX_LOSS`,
   default Rs.5,000) previously saw only the own process's realized PnL,
   so combined loss could reach ~2x the cap. It now folds in the shared
   `trades_journal.csv` via `_combined_daily_realized` (conservative
   min of own state vs journal net, no double count). Regression tests in
   `tests/test_combined_daily_cap.py`.
3. **Synthetic premium backtest labelled honestly.** `backtest_bot/model.py`
   carries `SYNTHETIC_PREMIUM_WARNING`; the runner prints it and every
   generated report carries it at the top; README states PF/PnL measure
   the assumption (premium = 1% of spot, delta 0.5, no theta/IV/expiry),
   not the market.
4. **Large data files gitignored going forward** (`data/*.csv`, `*.csv`
   except the paper summary). The 51 MB already in git history remains —
   remove from history and make the repo private before any public use.
5. README test command corrected to `python -m pytest -q`.

## Renko shadow log (2026-12-18 evening, Keerthi approved)

Real-premium validation (`results/real_premium_validation.md`): Renko
box15/rev2 PF 1.105, net +Rs.15,751, both years positive, but +Rs.130
cost-stress PF 0.944 — **shadow only, not proven**. Wired measurement:

- `bot/shadow_log.py`: append-only `renko_shadow_log.csv` (override
  `RENKO_SHADOW_LOG_FILE`), one row per completed Renko **paper** trade at
  exit: signal time, direction, strike, entry/exit premium + source
  (`paper_fill`), quote ages, stale-quote flag (`Y`/`N`/`unknown` — age
  never invented), exit reason, gross/charges/net P&L.
- Duplicate guard on `session_date|signal_time|direction|strike`;
  live mode never writes; never raises into the bot loop; **never gates
  or places trades**. Wired in `finalize_exit` (Renko + paper only).
- Tests `tests/test_renko_shadow_log.py` (5): charges, duplicate guard,
  stale flag, live-mode refusal, bad-input safety. E2E suite exercises
  the wiring; conftest isolates the file to a tmp dir.
- Defaults aligned 2026-12-18 evening to the validated candidate:
  `RENKO_BOX_SIZE=15`, `RENKO_REVERSAL_RATIO=2` (were 12.5 / 4, which
  would have measured a different strategy). Every shadow row now also
  records `renko_box_size` + `renko_reversal_ratio` so evidence from
  different configs can never mix silently.

## Security scan

- No hardcoded secret values found (pattern scan, values never printed).
- `.env` absent in this clone and gitignored. Paper default fail-closed
  (`LIVE_TRADING=False`).

## Honest limitations — bug-free code is not a profitable bot

- **Edge unproven:** paper **0/20** sessions. Real-premium validation
  2026-12-18: Renko PF 1.105 (stress 0.944, shadow-logged), ORB-SCHED
  unproven (stale quotes), PrevRange rejected. Bollinger unvalidated.
- Weekday strategy rotation has no stated evidence; ~70 env knobs, most
  filters default off and untested in combination.
- Live order code exists in this repo; it stays off. Any live use needs
  Keerthi's explicit approval, static IP, daily manual login, and paper
  evidence first.
- Repo is still public on GitHub with data files in history (1 fork).
  Making it private is Keerthi's call — no GitHub push was made.

## Ready verdict

Code-ready for **paper** running: tests green, known safety bugs fixed.
Not ready for live money: no proven edge, 0/20 paper sessions.
