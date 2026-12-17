# 08 — Concurrency Tests

| ID | Scenario | Expected | Priority |
|---|---|---|---|
| CC-01 | two bots same state file | second refused | P1 |
| CC-02 | ui + bot read journal simultaneously | no deadlock | P1 |
| CC-03 | two journal appends same time | no lost rows | P1 |
| CC-04 | state save during read | lock serializes | P1 |
| CC-05 | lock file stale cleanup race | one winner | P2 |
| CC-06 | atexit release on normal exit | lock removed | P2 |
| CC-07 | SIGKILL leaves OS lock released | new instance can start | P1 |
| CC-08 | file_lock reentrant same process | works | P3 |
