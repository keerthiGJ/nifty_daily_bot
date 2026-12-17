# 09 — Data Integrity Tests

| ID | Scenario | Expected | Priority |
|---|---|---|---|
| DI-01 | journal columns match JOURNAL_FIELDS | exact header | P1 |
| DI-02 | old journal header migration | columns aligned | P2 |
| DI-03 | state backup on save | .bak created | P2 |
| DI-04 | state restore from .bak on corrupt | restored | P1 |
| DI-05 | realized_pnl persists across restart | unchanged | P1 |
| DI-06 | trades_completed increments on close | +1 | P1 |
| DI-07 | halted_reason cleared on fresh day | empty | P2 |
| DI-08 | journal gross_pnl + charges = pnl approx | consistent | P2 |
| DI-09 | no duplicate journal rows on retry | one row per trade | P1 |
| DI-10 | state file atomic write | no partial file | P2 |
