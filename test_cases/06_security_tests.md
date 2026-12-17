# 06 — Security Tests

| ID | Scenario | Expected | Priority |
|---|---|---|---|
| SEC-01 | .env not committed | .gitignore contains .env | P1 |
| SEC-02 | secrets not in logs | grep logs for token | P1 |
| SEC-03 | state files not committed | .gitignore bot_state*.json | P1 |
| SEC-04 | journal not committed | .gitignore trades_journal.csv* | P1 |
| SEC-05 | API token in URL logged | redacted | P2 |
| SEC-06 | UI binds 127.0.0.1 only | not 0.0.0.0 | P1 |
| SEC-07 | no eval/exec on user input | code review | P2 |
| SEC-08 | path traversal in file reads | blocked | P3 |
| SEC-09 | dependency vulnerabilities | pip audit clean | P3 |
| SEC-10 | lock file PID not spoofable to gain control | OS lock required | P2 |
