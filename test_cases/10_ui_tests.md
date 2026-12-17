# 10 — UI Tests

| ID | Scenario | Expected | Priority |
|---|---|---|---|
| UI-01 | running indicator true when bot alive | true + pid | P1 |
| UI-02 | running indicator false when bot dead | false | P1 |
| UI-03 | Today's PnL card shows state.realized_pnl | match | P1 |
| UI-04 | Today's Trades lists current date only | filter | P2 |
| UI-05 | History (Past Sessions) card renders | visible | P2 |
| UI-06 | Equity curve renders | chart present | P3 |
| UI-07 | /api/status has today_net field | present | P1 |
| UI-08 | mobile layout no overflow | manual check | P3 |
| UI-09 | clock shows IST | correct tz | P3 |
| UI-10 | no console errors on load | clean | P2 |
