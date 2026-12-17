# 02 — Integration Tests

| ID | Scenario | Modules | Expected | Priority |
|---|---|---|---|---|
| IT-01 | main reads state + config + broker | main, state_manager, config, broker | bot starts without error in paper mode | P1 |
| IT-02 | state save + journal append on exit | main, state_manager | state and journal consistent | P1 |
| IT-03 | ui reads journal under lock | ui, main, log_utils | trades loaded, no deadlock | P1 |
| IT-04 | ui _find_bot_process via lock file | ui, main | pid found when lock file present | P1 |
| IT-05 | LTP fallback chain broker->oc | broker | price returned | P1 |
| IT-06 | paper filter blocks entry in live | paper_filters, main | entry blocked, logged | P2 |
| IT-07 | event day blocks fresh entry | events, main | no new trade | P2 |
| IT-08 | notifier sends on trade close | notifier, main | message sent (mocked) | P2 |
| IT-09 | token renewal writes .env | token_manager, config | token updated | P2 |
| IT-10 | run_orb launcher sets env and calls main | scripts/run_orb, main | STRATEGY_MODE=ORB_SCHED | P1 |
| IT-11 | watchdog detects dead bot and restarts | scripts/run_bot_watchdog | restart triggered | P2 |
| IT-12 | ui /api/status returns today_net | ui | field present | P1 |
| IT-13 | state migration old header | main journal migrate | columns aligned | P2 |
| IT-14 | concurrent ui + bot journal read/write | ui, main, log_utils | no corruption | P1 |
