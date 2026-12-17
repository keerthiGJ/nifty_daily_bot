from __future__ import annotations

import json
import time
from pathlib import Path

from bot.broker_dhan import DhanClient
from bot.config import BotConfig

BASE_DIR = Path(__file__).resolve().parent.parent


def fetch_ltp(client: DhanClient, segment: str, security_id: int, attempts: int = 3) -> float:
    for attempt in range(attempts):
        ltp = client.get_ltp(segment, security_id)
        if ltp > 0:
            return ltp
        if attempt < attempts - 1:
            time.sleep(2.0)
    return 0.0


def main() -> None:
    state_path = BASE_DIR / "bot_state.json"
    if not state_path.is_file():
        print("bot_state.json illa. Bot innum start aagalai.")
        return

    state = json.loads(state_path.read_text(encoding="utf-8"))
    position = state.get("open_position")

    if not position:
        print("Open position illa.")
        print(f"Session date     : {state.get('session_date', '-')}")
        print(f"Trades completed : {state.get('trades_completed', 0)}")
        print(f"Realized PnL     : Rs. {float(state.get('realized_pnl', 0.0)):.2f}")
        halted = state.get("halted_reason") or ""
        if halted:
            print(f"Halted reason    : {halted}")
        return

    cfg = BotConfig.from_env()
    client = DhanClient(cfg.dhan_client_code, cfg.dhan_access_token, cfg.instrument_master_csv, cfg.live_trading)

    security_id = int(position["security_id"])
    entry = float(position["entry_option_price"])
    qty = int(position["quantity"])
    direction = str(position.get("direction", "LONG")).upper()
    ltp = fetch_ltp(client, "NSE_FNO", security_id)

    print(f"Open position    : {direction} {position.get('trading_symbol', '')}")
    print(f"Entry time       : {position.get('entry_time', '-')}")
    print(f"Quantity         : {qty}")
    print(f"Entry price      : Rs. {entry:.2f}")
    if ltp > 0:
        if direction == "SHORT":
            pnl = (entry - ltp) * qty
            pct = ((entry - ltp) / entry * 100.0) if entry > 0 else 0.0
        else:
            pnl = (ltp - entry) * qty
            pct = ((ltp - entry) / entry * 100.0) if entry > 0 else 0.0
        print(f"Option LTP       : Rs. {ltp:.2f}")
        print(f"Unrealized PnL   : Rs. {pnl:+.2f} ({pct:+.2f}%)")
    else:
        print("Option LTP       : kidaikkavillai (try again in a few seconds)")
    print(f"Spot stop/target : {float(position.get('stop_underlying', 0.0)):.2f} / {float(position.get('target_underlying', 0.0)):.2f}")


if __name__ == "__main__":
    main()
