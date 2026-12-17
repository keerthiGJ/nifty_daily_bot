# ARCHITECTURE_AND_EXECUTION_FLOW

## Entry points
- python -m bot.main
- bot/ui.py (dashboard)
- scripts/*

## Modules
- bot/config.py, main.py, broker_dhan.py, state_manager.py, strategies.py, renko.py, paper_filters.py, costs.py, order_state.py, ui.py, notifier.py

## Flow
Startup -> load config -> reconcile broker -> main loop (fetch data, stale guard, strategy, risk, entry/exit) -> EOD summary -> shutdown.