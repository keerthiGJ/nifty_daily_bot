# 07 — Performance Tests

| ID | Scenario | Metric | Target | Priority |
|---|---|---|---|---|
| PF-01 | LTP fetch latency | ms | < 500 | P2 |
| PF-02 | option chain fetch | ms | < 2000 | P2 |
| PF-03 | UI /api/status response | ms | < 300 | P2 |
| PF-04 | journal load 10k rows | ms | < 1000 | P3 |
| PF-05 | state save | ms | < 100 | P3 |
| PF-06 | bot loop iteration | s | < 5 | P2 |
| PF-07 | memory over 8h run | MB | < 300 | P3 |
| PF-08 | log file rotation | no unbounded growth | P3 |
