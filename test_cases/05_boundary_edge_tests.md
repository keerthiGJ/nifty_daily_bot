# 05 — Boundary & Edge Tests

| ID | Scenario | Expected | Priority |
|---|---|---|---|
| BE-01 | quantity = 0 | no trade / no div by zero | P1 |
| BE-02 | LTP = 0 or None | skip entry, log warning | P1 |
| BE-03 | empty journal file | empty list, no crash | P1 |
| BE-04 | journal with bad rows (abc pnl) | bad rows skipped | P2 |
| BE-05 | missing journal file | empty report | P2 |
| BE-06 | state file empty/corrupt | safe default or backup | P1 |
| BE-07 | very large PnL value | no overflow | P3 |
| BE-08 | market closed (weekend) | bot exits early | P2 |
| BE-09 | option expiry day | handle expiry gracefully | P2 |
| BE-10 | data age > 150s | stale data block | P1 |
| BE-11 | spread above limit | entry blocked | P2 |
| BE-12 | zero lot size | no order | P1 |
| BE-13 | negative price from slippage clamp | clamped to 0.05 | P2 |
| BE-14 | concurrent state writes | lock serializes | P1 |
| BE-15 | disk full on state save | logged, not crash | P3 |
