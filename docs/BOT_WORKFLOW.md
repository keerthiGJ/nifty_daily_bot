# NIFTY Daily Bot — Step by Step Workflow

இந்த document bot முழுக்க எப்படி வேலை செய்யுது என்று step by step விளக்குகிறது.

---

## 1. Bot என்ன செய்யும் (ஒரு வரியில்)

NIFTY index-ஐ 1-minute candles மூலம் track செய்து, நாளுக்கு ஒரு strategy (Wednesday = BollingerBands, மற்ற trading days = Renko 9/21) ஓட்டி, அது கொடுக்கும் signal-ப்படி ATM CE/PE option வாங்கி/விற்று, 15:15-க்குள் position-ஐ close செய்யும் intraday bot.

- PAPER mode: real order போடாது. Option LTP-ல fill ஆகும்.
- LIVE mode: Dhan-ல உண்மையா market order போடும்.

---

## 2. Folder structure

```
nifty_daily_bot/
├── bot/                 # Main package
│   ├── main.py          # Main loop (start, poll, entry/exit, square-off)
│   ├── config.py        # .env settings load
│   ├── broker_dhan.py   # Dhan API calls (session, OHLC, LTP, options, orders)
│   ├── strategies.py    # RenkoEngine (EMA 9/21) + BollingerBandsEngine + 5m resample
│   ├── renko.py         # Renko bricks, EMA, entry/exit rules
│   ├── paper_filters.py # PAPER-only PF and optional OI filters
│   ├── state_manager.py # bot_state.json save/load
│   ├── ui.py            # Web dashboard (http://127.0.0.1:8000)
│   ├── live_pnl.py      # Terminal live PnL script
│   ├── costs.py         # Charges and PAPER fill price
│   ├── events.py        # Event-day calendar
│   ├── notifier.py      # Telegram / email alerts
│   ├── token_manager.py # TOTP + Dhan token auto-renew
│   └── log_utils.py     # bot.log rotation
├── scripts/             # Backtest / research / utility scripts
│   ├── update_env.py    # .env helper
│   └── ...
├── tests/               # Unit tests
├── requirements.txt
├── .env                 # Secret config (never commit)
├── bot.log              # Live bot log
├── bot_state.json       # Today's session state
├── data/                # api-scrip-master.csv, nifty_1m_history.csv
├── results/             # Backtest output CSVs
├── docs/                # This document
└── archive/             # Old .bak files
```

| File | வேலை |
|---|---|
| `bot/main.py` | Main loop. Bot start, poll, entry/exit, square-off. Run: `python -m bot.main`. |
| `bot/config.py` | `.env`-ல இருந்து settings படிக்கும். |
| `bot/broker_dhan.py` | Dhan API calls: session check, 1m OHLC, LTP, ATM option select, order place/PAPER fill. |
| `bot/strategies.py` | `RenkoEngine` (EMA 9/21) மற்றும் `BollingerBandsEngine`. 1m → 5m complete bar resample. |
| `bot/renko.py` | Renko bricks build, EMA 9/21, entry/exit rules. |
| `bot/paper_filters.py` | PAPER-only filters: PF filter + optional OI/PCR filter. |
| `bot/state_manager.py` | `bot_state.json` save/load. Open position, trades, PnL, halt reason. |
| `bot/ui.py` | Local web dashboard (`http://127.0.0.1:8000`). Status, live PnL, log, Start/Stop. Run: `python -m bot.ui`. |
| `bot/live_pnl.py` | Terminal-ல live PnL பாக்க ஒரு சிறிய script. Run: `python -m bot.live_pnl`. |
| `scripts/update_env.py` | `.env` token/client id update helper. |
| `.env` | Client code, token, lots, max loss, times, box size. |
| `bot.log` | Bot run log. |
| `bot_state.json` | இன்றைய session state. |
| `bot.lock` | Single-instance lock PID. ஒரே நேரத்தில் ஒரு bot மட்டும் ஓட அனுமதிக்கும். |
| `trades_journal.csv` | ஒவ்வொரு closed trade-ம் (entry/exit price, PnL, reason) append ஆகும். |
| `scripts/validate_renko.py` | t-stat, in-sample/holdout, Monte Carlo, per-year stability, anchor test. |
| `scripts/preopen_check.py` | 09:00 token check; TOTP auto-renew if `DHAN_PIN` + `DHAN_TOTP_SECRET` set. |
| `scripts/journal_report.py` | `trades_journal.csv` summary (overall / day / strategy). |
| `scripts/run_bot_watchdog.py` | Trading window la bot start + crash aana auto-restart. |
| `scripts/install_scheduler.ps1` | Windows Task Scheduler la 3 tasks register pannum (preopen, UI, watchdog). |
| `scripts/uninstall_scheduler.ps1` | Andha tasks-ai remove pannum. |
| `bot_state.json.bak` | Last valid state backup (corrupt state file automatic-ah backup-la irundhu restore aagum). |
| `data/` | Instrument master CSV, 5-year 1-minute history CSV. |
| `scripts/` | Backtest / grid scripts (project root-ல இருந்து ஓட்டலாம்). |
| `results/` | Backtest result CSVs, renko_validation.csv/.txt. |
| `docs/` | Workflow document. |

---

## 3. Start ஆகும்போது (Startup)

1. `.env`-ஐ load செய்யும் (`config.py`).
2. `main.py` start ஆனா:
   - Ctrl+C / SIGTERM / SIGBREAK / `stop.flag` file-க்கு stop handler set செய்யும்.
   - Weekend-ஆ (Saturday/Sunday) இருந்தா log போட்டு exit ஆகும்.
3. Dhan session-ஐ validate செய்யும் (`get_fund_limits`). Fail ஆனா 4 முறை retry (2s, 4s, 8s), பிறகும் fail ஆனா bot நிற்கும்.
4. `bot_state.json`-ஐ load செய்யும். இன்றைய date state இருந்தா அதே தொடரும் (open position உட்பட). இல்லைனா புது state.
5. Engines உருவாக்கும்: `RenkoEngine`, `BollingerBandsEngine`.
6. Log: `Bot started | Date | Strategy | Mode | SquareOff`.

### Strategy selection (day-wise)

- **Wednesday** → BollingerBands
- **Mon / Tue / Thu / Fri** → Renko (EMA 9/21)
- **Sat / Sun** → no trading, exit

---

## 4. Main Loop (2 வினாடிக்கு ஒருமுறை)

ஒவ்வொரு loop-லும் இதே order:

### Step 1 — Square-off check
இப்போது time **15:15** அல்லது அதற்கு மேல் ஆனா:
- Open position இருந்தா `EOD_SQUARE_OFF` reason-ல close.
- `Reached square-off time` log போட்டு loop break → bot நிற்கும்.

### Step 2 — Market open wait
Time `TRADING_START` (default 09:20) வரை `poll_seconds` wait.

### Step 3 — No-trade / halt check
Open position இல்லாமல், புது trade எடுக்க அனுமதி இல்லைனா wait:
- Open position இருக்கு → open-ல இருக்கும் strategy-ஐ மட்டும் தொடரும்.
- `halted_reason`-ல MAX_LOSS இருந்தா → அன்று மீண்டும் எந்த trade-ம் இல்லை.
- LIVE mode-ல `trades_completed >= 1` ஆனா → இன்னொரு trade இல்லை.
- PAPER mode-ல 1 trade/day limit இல்லை (max-loss halt மட்டும்).

### Step 4 — Market data fetch
Dhan-ல இருந்து NIFTY 1-minute OHLC (last 4 days) வாங்கும்.
- Fail ஆனா 4 முறை retry (2s, 4s, 8s backoff).
- கடைசி வரை fail ஆனா warning log போட்டு அடுத்த 2 வினாடி கழிச்சு மறுபடி try.

### Step 5 — Open position MTM max-loss check
Open position இருந்தா option LTP-ஐ fetch செய்யும் (LTP கிடைக்கலைனா skip).
`(LTP - entry) × qty` loss ஆனது strategy max loss-ஐ தாண்டினா:
- Position-ஐ `DAILY_MAX_LOSS` reason-ல close.
- அன்று trading halt (`halted_reason = DAILY_MAX_LOSS`).

### Step 6 — Strategy decision
- Open position இருந்தா அந்த strategy-ஐ, இல்லைனா இன்றைய strategy-ஐ evaluate செய்யும்.
- **BollingerBands**:
  - 1m bars-ஐ 5-minute bars ஆக மாத்தும். 5 minutes-ம் முழுசா இருந்த complete bar மட்டுமே எடுக்கும்.
  - 20 period SMA middle band, 2σ upper/lower band.
  - Entry: முந்தைய candle lower band-க்கு கீழே close ஆகி, இந்த candle மீண்டும் கீழ் band-க்கு மேலே close ஆனா → LONG (ATM CE). Upper band-ல இருந்து கீழே வந்தா → SHORT (ATM PE).
  - Stop: entry close × (1 − 2%) (long), × (1 + 2%) (short). Target: middle band.
  - Exit: candle low ≤ stop → STOP; high ≥ target → TARGET.
- **Renko (EMA 9/21)**:
  - 1-minute closes-ல இருந்து Renko bricks (box size 12.5 points). ஒரு minute-ல பல bricks வரலாம்.
  - Q-Renko reversal ratio 1:4 (`RENKO_REVERSAL_RATIO=4`): trend direction-ல 1 box move-ல continuation brick; எதிர் direction-க்கு 4 boxes move ஆனா reversal brick. (Classic Renko 1:2-ஐ விட backtest-ல குறைவான loss, குறைந்த drawdown.)
  - Brick closes-க்கு EMA 9, EMA 21 கணக்கிடும்.
  - Pullback flags track ஆகும்: flat-ஆ இருக்கும்போது close EMA-க்கு கீழே/மேலே போனா flag set ஆகும்.
  - Fresh entry: green brick + close > EMA9 & EMA21 → LONG; red brick + close < EMA9 & EMA21 → SHORT.
  - Re-entry: pullback flag + brick மீண்டும் EMA-ஐ cross செய்தா, **கடைசியா close ஆன trade direction-ஓட சேர்ந்தால் மட்டும்** entry. Fresh entry-க்கு இந்த direction gate இல்லை.
  - Stop: LONG-க்கு previous brick low, SHORT-க்கு previous brick high.
  - Exit:
    - Close ≤ stop (LONG) / ≥ stop (SHORT) → STOP
    - LONG-ல close < EMA9 & EMA21 → EMA_EXIT (SHORT-க்கு reverse)
    - RR ≥ 1.5 ஆனதுக்கு பிறகு எதிர் color brick → RR_RED_CANDLE / RR_GREEN_CANDLE

### Step 7 — Exit / RR update
- Decision `EXIT` ஆனா `close_open_position` call.
- `rr_armed` state மாறினா state file-ல save.
- Exit ஆனா Renko engine-க்கு அந்த trade direction-ஐ சொல்லும் (அடுத்த re-entry gate-க்கு).

### Step 8 — Midday no-trade window
Flat-ஆ இருந்து, time 12:00–13:00-க்குள் இருந்தா புது entry skip. Open position தொடரும்.

### Step 9 — Fresh entry
Decision `ENTER_LONG` / `ENTER_SHORT` ஆனா:
1. Spot LTP fetch. கிடைக்கலைனா signal-ன் entry underlying value use.
2. **ATM strike**: spot-ஐ 50-ஆல் divide, round.
3. **Expiry**: upcoming expiries-ல 2-வது expiry (next-next weekly).
4. CE (LONG) அல்லது PE (SHORT) contract select.
5. Qty = lots × lot_size.
6. Order:
   - PAPER: option LTP-ஐ fetch. LTP > 0 ஆனா அதே price-ல fill (`PAPER-<time>`). LTP இல்லைனா entry skip (hardcoded price இல்லை).
   - LIVE: Dhan-ல INTRADAY MARKET order. Order status-ஐ 12 × 0.5s poll செய்து traded price எடுக்கும்.
7. Entry ஆனா `bot_state.json`-ல open position save + log.

### Step 10 — Exit order
`close_open_position`:
- SELL MARKET order (paper-ல LTP fill; LTP இல்லைனா exit fail ஆகி log error).
- PnL = `(exit - entry) × qty`.
- `trades_completed += 1`, `realized_pnl += pnl`.
- Open position clear, state save, log:
  `EXITED <symbol> | reason=... | entry=... exit=... qty=... | PnL=Rs.... | order=...`
- MAX_LOSS halt ஆனா `halted_reason` save ஆகும்.

---

## 5. Stop ஆனா என்ன ஆகும்

- Ctrl+C / SIGTERM / UI Stop (`stop.flag`) → loop break.
- Open position இருந்தா `PROCESS_SHUTDOWN` reason-ல close செய்து state save.
- UI Stop: `stop.flag` எழுதி 20s wait. Bot நிக்கலைனா Ctrl+Break, பிறகும் நிக்கலைனா force-terminate (அப்போ position close ஆகாம போகலாம்).

---

## 6. State file (`bot_state.json`)

```json
{
  "session_date": "2026-12-16",
  "trades_completed": 0,
  "realized_pnl": 0.0,
  "halted_reason": "",
  "open_position": { ... }
}
```

- Date மாறினா புது state.
- Open position restart ஆனாலும் தொடரும்.

---

## 7. UI (`bot/ui.py`)

`cd nifty_daily_bot` → `python -m bot.ui` → browser-ல `http://127.0.0.1:8000`.

- Bot status: Running/Stopped, PID, mode (PAPER/LIVE).
- Open position: symbol, entry, qty, stop, target.
- Live PnL: option LTP, unrealized profit/loss.
- Position இல்லைனா realized PnL, trades count, halted reason.
- Log-ன் கடைசி 120 lines (3 வினாடிக்கு refresh).
- Start (PAPER/LIVE select) / Stop buttons. Duplicate start ஆகாம lock உள்ளது.

---

## 8. Terminal commands

```bash
cd nifty_daily_bot

# Paper-ல bot ஓட்ட
LIVE_TRADING=false python -m bot.main >> bot.log 2>&1

# Log follow
tail -f bot.log

# Live PnL
python -m bot.live_pnl

# UI
python -m bot.ui
```

---

## 9. Config (`.env`) key values

| Key | Meaning |
|---|---|
| `DHAN_CLIENT_CODE`, `DHAN_ACCESS_TOKEN` | Dhan login (token 24h valid). |
| `LIVE_TRADING` | `false` = paper, `true` = real orders. |
| `RENKO_LOTS`, `BOLLINGER_LOTS` | Lots per trade. |
| `RENKO_MAX_LOSS`, `BOLLINGER_MAX_LOSS` | Daily max loss (Rs.) → MTM breach-ல close + halt. |
| `RENKO_BOX_SIZE` | Renko box size (12.5). |
| `RENKO_REVERSAL_RATIO` | Continuation:reversal brick ratio (default 4 = Q-Renko; 2 = classic). |
| `BB_PERIOD`, `BB_STD`, `BB_STOP_LOSS_PCT` | Bollinger settings (20, 2.0, 0.02). |
| `TRADING_START` | Entry poll தொடங்கும் time (09:20). |
| `NO_TRADE_START`, `NO_TRADE_END` | Midday entry block (12:00–13:00). |
| `SQUARE_OFF_TIME` | Day square-off (15:15). |
| `POLL_SECONDS` | Loop interval (2). |
| `DAILY_TOTAL_MAX_LOSS` | Account-level total loss cap (realized + unrealized, default 3000; 0 = off). Breach aana position close + day halt. |
| `BROKER_SL_ENABLED` | `true` = LIVE entry-ku appuram broker-la SELL SL order vaikkum (default `false`, LIVE-la mattum). |
| `RENKO_ANCHOR` | `first_close` (default) or `grid` (first brick base nearest box multiple-ku snap aagum). |
| `LOG_MAX_BYTES` | `bot.log` rotate size (default 5 MB; `.1`, `.2`, `.3` backups). |
| `LAST_ENTRY_TIME` | Indha time-ku apuram fresh entry illa (default 13:30). |
| `MAX_BID_ASK_SPREAD` | Entry-ku munnadi max bid-ask spread Rs. (default 1.5; 0 = off). |
| `PAPER_SLIPPAGE_POINTS` | PAPER fill-la side-ku ethira slippage points (default 0.5). |
| `CHARGES_ENABLED` | `true` = PnL-la estimated charges minus pannum (default `true`). |
| `BROKERAGE_PER_ORDER` | Oru order brokerage Rs. (default 20). |
| `SKIP_EVENT_DAYS` | `true` = event calendar date-la fresh entry block (default `true`). |
| `EVENT_CALENDAR_FILE` | Event dates JSON path (default `data/event_calendar.json`). |
| `TELEGRAM_BOT_TOKEN`, `TELEGRAM_CHAT_ID` | Telegram alerts (empty = off). |
| `SMTP_HOST`, `SMTP_PORT`, `SMTP_USER`, `SMTP_PASS`, `ALERT_EMAIL_TO` | Email alerts (empty = off). |
| `DHAN_PIN`, `DHAN_TOTP_SECRET` | Token auto-renew ku (empty = manual renew). |

---

## 10. Alerts, token, watchdog, reports

- **Alerts** (`notifier.py`): Telegram / email. Bot start, entry, exit, max-loss halt, LTP 5+ min missing, order/entry fail, fatal error ellam alert varum. Channel configure pannala na silent-ah skip aagum.
- **LTP retry** (`broker_dhan.py`): ticker fail aana 3 tries + backoff, appuram `quote_data` fallback, appuram 5s stale price. Ellam fail aana 0 return aagum.
- **Daily total loss breaker**: realized + unrealized total `DAILY_TOTAL_MAX_LOSS`-ai thanda position close + `DAILY_TOTAL_MAX_LOSS` halt.
- **Broker-side SL** (`BROKER_SL_ENABLED=true`, LIVE only): entry-ku appuram option price la SELL SL order vaikkum (trigger = entry − max_loss / qty). Normal exit-ku munnadi cancel aagum. SL fill aana `BROKER_SL` reason la journal aagum. SL cancel aagala na bot innoru SELL anupadhu (double-sell prevent).
- **Token**: `python scripts/preopen_check.py` token check pannum; `DHAN_PIN` + `DHAN_TOTP_SECRET` irundha Puthu token generate panni `.env`-la save pannum. Illa na alert + exit code 1.
- **Watchdog**: `python scripts/run_bot_watchdog.py` — Mon–Fri 09:10 la bot start, 15:15 varaikkum crash aana restart (max 5), `data/nse_holidays.txt` dates skip. Watchdog log `watchdog.log`-la save aagum (2 MB rotate).
- **Scheduler**: `powershell -ExecutionPolicy Bypass -File scripts\install_scheduler.ps1` (admin power venum) → 09:00 preopen, 09:00 UI, 09:10 watchdog. Remove: `scripts\uninstall_scheduler.ps1`.
- **Reports**: `python scripts/journal_report.py` (all), `--date 2026-12-16` (one day).
- **State backup**: every save-kum munnadi last valid `bot_state.json` → `bot_state.json.bak`. Main file corrupt aana backup-la irundhu restore aagum.
- **Log rotation**: `bot.log` `LOG_MAX_BYTES`-ai thanda rotate aagum.
- **Renko anchor**: `RENKO_ANCHOR=grid` na first brick base box multiple-ku snap aagum. Default `first_close` (old behaviour).
- **Event-day skip** (`events.py`, `data/event_calendar.json`): `{"YYYY-MM-DD": "reason"}` format. Event date-la fresh entry block; open position manage aagum, EOD square-off normal-ah nadakkum. File illa na skip illa.
- **Charges + slippage** (`costs.py`): PAPER BUY = LTP + `PAPER_SLIPPAGE_POINTS`, SELL = LTP − points. Exit-la gross PnL-la irundhu estimated charges (brokerage, STT, exchange, SEBI, stamp, GST) minus panni net PnL state/journal-la save aagum; journal-la `gross_pnl`, `charges` columns.
- **Bid-ask guard**: entry-ku munnadi `get_bid_ask()` quote_data-la bid/ask paathu spread > `MAX_BID_ASK_SPREAD` na entry skip (60s log, 300s alert throttle). Quote kidaikkala na block pannaadhu.
- **Late entry cutoff**: `LAST_ENTRY_TIME` (default 13:30)-ku apuram fresh entry illa; open position exit normal-ah nadakkum.
- **EOD Telegram summary**: bot loop mudinja apuram (square-off / stop) date, mode, strategy, trades, gross, charges, net, halted reason alert-ah varum.

## 11. தற்போதைய limitations

- Trading days Monday–Friday மட்டும்; watchdog `data/nse_holidays.txt`-la irundha holidays skip pannum. 2026-12-25 add pannirukku; NSE 2027 list innum publish aagala (vandha apuram file-la add pannunga).
- Data source fail ஆனா (network timeout) அந்த நேரம் signal miss ஆகலாம்.
- PAPER fill = option LTP + slippage points (default 0.5); charges estimate mattum (broker contract note exact amount vera).
- Token 24h-க்கு valid; தினமும் refresh வேண்டும் (`update_env.py` அல்லது `preopen_check.py` + TOTP).
- Paper-ல 1 trade/day limit இல்லை (வேணும்னா LIVE-ல மட்டும் உள்ளது).
- Token auto-renew-ku Dhan TOTP secret + PIN `.env`-la set pannirukku; `preopen_check.py` auto-renew path real token-la test pannirukku.
- Broker-side SL code irukku aana LIVE Dhan-ல test pannala; default off.
