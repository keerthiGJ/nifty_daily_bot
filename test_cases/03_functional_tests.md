# 03 — Functional Tests

| ID | Scenario | Steps | Expected | Priority |
|---|---|---|---|---|
| FT-01 | Bot paper run on weekday | start bot, wait one loop | no crash, state saved | P1 |
| FT-02 | ORB entry + exit round trip | feed breakout bars | journal row added, PnL sign correct | P1 |
| FT-03 | Renko brick triggers trade | feed brick data | entry then exit on reverse brick | P1 |
| FT-04 | Daily loss halt stops new entries | inject loss beyond limit | halted_reason set, no new trade | P1 |
| FT-05 | 13:30 cutoff (LIVE) | time after cutoff | no new entry | P1 |
| FT-06 | PAPER ignores cutoff filters | PAPER mode after cutoff | entries allowed per paper rules | P2 |
| FT-07 | UI shows running True when bot alive | start bot, open UI | running true, pid shown | P1 |
| FT-08 | UI Today's PnL uses state.realized_pnl | compare | match | P1 |
| FT-09 | UI History card lists past sessions | open UI | history rendered | P2 |
| FT-10 | Second instance same state file refused | start two bots | second exits, no state overwrite | P1 |
| FT-11 | Stale lock reclaimed on dead pid | kill bot, start new | starts OK | P2 |
| FT-12 | Journal row ORB SHORT positive | inspect journal | pnl +2985.22 | P1 |
| FT-13 | Reset daily state on new day | change date | realized_pnl 0 | P3 |
| FT-14 | Stop flag halts bot gracefully | create stop flag | bot stops, lock released | P2 |
