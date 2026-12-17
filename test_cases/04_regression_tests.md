# 04 — Regression Tests

| ID | Bug fixed | Test | Status |
|---|---|---|---|
| RG-01 | LTP fetch fails for NSE_FNO | UT-BRK-02 fallback | PASS |
| RG-02 | LTP fetch fails for IDX_I | UT-BRK-03 fallback | PASS |
| RG-03 | SHORT PnL sign (costs) | UT-CST-02 | PASS |
| RG-04 | SHORT unrealized PnL (main) | UT-MAIN-03 | PASS |
| RG-05 | SHORT unrealized PnL (live_pnl) | IT-05 | PASS |
| RG-06 | Renko journal rows sign | RG journal inspection | PASS |
| RG-07 | ORB false daily-loss halt (state) | corrected state | PASS |
| RG-08 | ORB journal row sign | FT-12 | PASS |
| RG-09 | Duplicate bot instances | UT-MAIN-04/05/06, FT-10 | PASS |
| RG-10 | UI running indicator false | IT-04, FT-07 | PASS |
| RG-11 | UI today vs history | FT-08, FT-09 | PASS |
| RG-12 | Stale state overwrite | FT-10 | PASS |
| RG-13 | Migration old journal header | IT-13 | PASS |
