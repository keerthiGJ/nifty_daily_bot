# NIFTY Daily Bot

Paper/live trading bot for NIFTY index options. It runs two strategies: Renko and ORB (Opening Range Breakout). Default mode is Renko/BollingerBands. ORB runs on a separate schedule.

## What It Does

- Runs in paper mode by default (`LIVE_TRADING=False`).
- Renko strategy runs Mon/Tue/Thu/Fri.
- BollingerBands strategy runs on Wednesday.
- ORB strategy runs on its own schedule (Mon/Tue/Thu/Fri, Wednesday skip).
- Fetches 1-minute NIFTY OHLC from DhanHQ.
- Enters and exits option trades based on the active strategy.
- Squares off all positions at 15:15 IST.
- Writes trades to `trades_journal.csv`.
- Sends alerts via Telegram/email (optional).

## Requirements

- Python 3.10 or newer
- DhanHQ account with API access
- Windows or Linux

## Setup (Step by Step)

1. Clone the repo:
   ```
   git clone https://github.com/keerthiGJ/nifty_daily_bot.git
   cd nifty_daily_bot
   ```

2. Create a virtual environment:
   ```
   python -m venv .venv
   ```
   - Windows: `.venv\Scripts\activate`
   - Linux/Mac: `source .venv/bin/activate`

3. Install dependencies:
   ```
   pip install -r requirements.txt
   ```

4. Copy `.env.example` to `.env`:
   ```
   cp .env.example .env
   ```

5. Fill in `.env` with your values:
   - `DHAN_CLIENT_CODE`
   - `DHAN_ACCESS_TOKEN` (renew manually each morning; valid ~24h)
   - `LIVE_TRADING=False` (keep False for paper mode)

   Do NOT store `DHAN_PIN` / `DHAN_TOTP_SECRET`: TOTP auto-login is
   disabled by default because storing PIN + TOTP secret defeats 2FA.
   It only runs with `ALLOW_TOTP_AUTO_LOGIN=I_UNDERSTAND_THE_RISK`.

## Run

Renko bot (default):
```
python -m bot.main
```

ORB bot:
```
python scripts/run_orb.py
```

UI (dashboard):
```
python -m bot.ui
```
Open http://127.0.0.1:8000 in your browser.

Pre-open token check (run at 09:00 IST):
```
python scripts/preopen_check.py
```

## Stop

- Press Ctrl+C in the terminal, or
- Create a stop flag file:
  - Renko: `stop_bot_state.flag`
  - ORB: `stop_bot_state_orb.flag`

## Multi-Instance (Two Bots at Once)

Run both bots in separate terminals:
- Terminal 1: `python -m bot.main`
- Terminal 2: `python scripts/run_orb.py`

Each uses its own state file and log file. The daily total loss cap
(`DAILY_TOTAL_MAX_LOSS`, default Rs.5,000) is account-level: it combines
realized PnL across both processes via the shared `trades_journal.csv`.

## Logs

- Renko: `bot.log`
- ORB: `bot_orb.log`
- Trades: `trades_journal.csv`

## Tests

```
python -m compileall -q bot backtest_bot tests scripts
python -m pytest -q
```

## Backtest

> **Synthetic premium warning:** the backtest invents premiums
> (ATM = 1% of spot, delta fixed 0.5, no theta/IV/expiry). Its PF/PnL
> measure the assumption, not the market, and cannot prove an edge.
> Paper sessions are the judge (currently 0/20).

```
python -m backtest_bot.run --days 30 --family ORB_SCHED
```

## Troubleshooting

- "Another bot instance is already running": remove the stale lock file (`bot_bot_state.lock` or `bot_bot_state_orb.lock`).
- Token expired: renew it manually (Dhan web/API page), update `.env`, then run `python scripts/preopen_check.py` to validate.
- Bot exits before market open: normal; it waits for 09:20 IST.

## Notes

- Keep `LIVE_TRADING=False` until you are ready for live trading.
- Do not commit `.env` (it contains secrets).