# 01 — Unit Tests

## broker_dhan.py
| ID | Scenario | Expected | Priority |
|---|---|---|---|
| UT-BRK-01 | get_ltp('NSE_FNO', id) with quote available | returns last_price | P1 |
| UT-BRK-02 | get_ltp('NSE_FNO', id) with quote missing, oc has last_price | returns oc last_price (fallback) | P1 |
| UT-BRK-03 | get_ltp('IDX_I', id) with oc fallback | returns index price | P1 |
| UT-BRK-04 | get_ltp stale beyond 60s | returns None or last cached within tolerance | P2 |
| UT-BRK-05 | get_ltp unknown exchange | returns None, no crash | P2 |
| UT-BRK-06 | place_order paper mode does not hit network | no HTTP call | P1 |
| UT-BRK-07 | option chain parse missing fields | graceful None, logged | P2 |

## costs.py
| ID | Scenario | Expected | Priority |
|---|---|---|---|
| UT-CST-01 | net_trade_pnl LONG entry<exit | gross = (exit-entry)*qty | P1 |
| UT-CST-02 | net_trade_pnl SHORT entry>exit | gross = (entry-exit)*qty (positive) | P1 |
| UT-CST-03 | net_trade_pnl charges_enabled=False | charges 0, net=gross | P1 |
| UT-CST-04 | net_trade_pnl charges_enabled=True | net = gross - charges | P1 |
| UT-CST-05 | paper_fill_price BUY slippage | price+slip | P2 |
| UT-CST-06 | paper_fill_price SELL slippage clamp to 0.05 | no negative price | P2 |
| UT-CST-07 | estimate_option_charges components sum | total = sum parts | P2 |

## state_manager.py
| ID | Scenario | Expected | Priority |
|---|---|---|---|
| UT-STA-01 | save then load state | round-trip equal | P1 |
| UT-STA-02 | corrupt state file | backup restored or safe default | P1 |
| UT-STA-03 | can_open_new_trade when halted | False | P1 |
| UT-STA-04 | daily_loss_breached threshold | True at/above limit | P1 |
| UT-STA-05 | OpenPosition serialization | fields preserved | P2 |

## strategies.py (ORBEngine)
| ID | Scenario | Expected | Priority |
|---|---|---|---|
| UT-ORB-01 | no entry before range completes | HOLD | P1 |
| UT-ORB-02 | long breakout | ENTER_LONG with stop/target | P1 |
| UT-ORB-03 | short breakout | ENTER_SHORT | P1 |
| UT-ORB-04 | exit on stop | EXIT STOP | P1 |
| UT-ORB-05 | exit on target | EXIT TARGET | P1 |
| UT-ORB-06 | exit close-only (no intrabar) | uses close price | P2 |

## strategies.py (RenkoEngine)
| ID | Scenario | Expected | Priority |
|---|---|---|---|
| UT-RNK-01 | brick up | BUY signal | P1 |
| UT-RNK-02 | brick down | SELL signal | P1 |
| UT-RNK-03 | no brick change | HOLD | P2 |

## config.py
| ID | Scenario | Expected | Priority |
|---|---|---|---|
| UT-CFG-01 | STATE_FILE env override | path resolved relative to base_dir | P1 |
| UT-CFG-02 | default STATE_FILE | bot_state.json | P1 |
| UT-CFG-03 | STRATEGY_MODE default | RENKO_BB | P1 |

## token_manager.py
| ID | Scenario | Expected | Priority |
|---|---|---|---|
| UT-TOK-01 | TOTP RFC vector | known value | P1 |
| UT-TOK-02 | empty secret | raises ValueError | P1 |
| UT-TOK-03 | write_env_value replace + preserve | correct text | P1 |
| UT-TOK-04 | renew_access_token success | token returned | P2 |

## log_utils.py
| ID | Scenario | Expected | Priority |
|---|---|---|---|
| UT-LOG-01 | file_lock exclusive | second caller waits/blocks | P2 |
| UT-LOG-02 | rotate_log by date | file created under logs/ | P3 |

## main.py
| ID | Scenario | Expected | Priority |
|---|---|---|---|
| UT-MAIN-01 | effective_last_entry_time in ORB mode | returns cfg.last_entry_time | P1 |
| UT-MAIN-02 | effective_last_entry_time non-ORB | None/default | P2 |
| UT-MAIN-03 | unrealized_pnl SHORT | (entry-exit)*qty | P1 |
| UT-MAIN-04 | _acquire_instance_lock first call | True, lock file has PID | P1 |
| UT-MAIN-05 | _acquire_instance_lock live PID | False | P1 |
| UT-MAIN-06 | _acquire_instance_lock stale PID | True, reclaims | P1 |
| UT-MAIN-07 | finalize_exit passes direction | journal row direction set | P2 |
