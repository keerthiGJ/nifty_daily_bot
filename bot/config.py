from __future__ import annotations

import os
from dataclasses import dataclass
from datetime import date as _date, time as dt_time
from pathlib import Path


def _load_env_file(path: Path) -> None:
    if not path.is_file():
        return
    for line in path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line or line.startswith("#"):
            continue
        if line.startswith("export "):
            line = line[7:].lstrip()
        key, separator, value = line.partition("=")
        if not separator or not key.strip():
            continue
        value = value.strip()
        if len(value) >= 2 and value[0] == value[-1] and value[0] in "\"'":
            value = value[1:-1]
        os.environ.setdefault(key.strip(), value)


_load_env_file(Path(__file__).resolve().parent.parent / ".env")


def _parse_hhmm(val: str, default: str) -> dt_time:
    raw = (val or default).strip()
    hh, mm = raw.split(":")
    return dt_time(int(hh), int(mm))


def _env_bool(key: str, default: bool = False) -> bool:
    raw = os.getenv(key)
    if raw is None:
        return default
    return raw.strip().lower() in {"1", "true", "yes", "on"}


@dataclass(frozen=True)
class BotConfig:
    dhan_client_code: str
    dhan_access_token: str
    live_trading: bool
    instrument_master_csv: Path
    renko_lots: int
    renko_max_loss: float
    bollinger_lots: int
    bollinger_max_loss: float
    renko_box_size: float
    renko_reversal_ratio: int
    bb_period: int
    bb_std: float
    bb_stop_loss_pct: float
    trading_start: dt_time
    no_trade_start: dt_time
    no_trade_end: dt_time
    square_off_time: dt_time
    poll_seconds: int
    ohlc_poll_seconds: int
    state_file: Path
    log_file: Path
    nifty_security_id: int = 13
    nifty_exchange_segment: str = "IDX_I"
    nifty_instrument_type: str = "INDEX"
    strike_step: int = 50
    daily_total_max_loss: float = 5000.0
    broker_sl_enabled: bool = False
    renko_anchor: str = "first_close"
    log_max_bytes: int = 5 * 1024 * 1024
    last_entry_time: dt_time = dt_time(13, 30)
    entry_delay_minutes: int = 0
    skip_expiry_day: bool = False
    skip_trading_days: str = ""
    vix_filter_enabled: bool = False
    vix_security_id: int = 21
    vix_max: float = 0.0
    entry_wick_max_pct: float = 0.0
    trailing_sl_enabled: bool = False
    trailing_sl_points: float = 0.0
    gap_filter_enabled: bool = False
    gap_max_pct: float = 0.0
    consolidation_filter_enabled: bool = False
    consolidation_bars: int = 15
    consolidation_min_range_pct: float = 0.0
    pivot_filter_enabled: bool = False
    pivot_proximity_pct: float = 0.0
    mtf_filter_enabled: bool = False
    consecutive_loss_limit: int = 0
    consecutive_loss_cooldown: bool = True
    vix_lot_scaling_enabled: bool = False
    vix_high_level: float = 18.0
    vix_high_lots: int = 1
    paper_pf_filter_enabled: bool = True
    paper_prev_day_range_max_pct: float = 1.5
    paper_atr14_max_pct: float = 1.6
    paper_last_entry_time: dt_time = dt_time(9, 45)
    paper_oi_filter_enabled: bool = False
    paper_oi_pcr_min: float = 0.7
    paper_oi_pcr_max: float = 1.6
    paper_oi_near_pct: float = 0.25
    max_bid_ask_spread: float = 1.5
    paper_slippage_points: float = 0.5
    orb_lots: int = 1
    orb_max_loss: float = 3500.0
    orb_confirm_bars: int = 1
    orb_range_max_pct: float = 0.0
    orb_range_min_pct: float = 0.0
    charges_enabled: bool = True
    brokerage_per_order: float = 20.0
    skip_event_days: bool = True
    event_calendar_file: Path | None = None

    @classmethod
    def from_env(cls) -> "BotConfig":
        base_dir = Path(__file__).resolve().parent.parent
        client_code = os.getenv("DHAN_CLIENT_CODE", "").strip()
        access_token = os.getenv("DHAN_ACCESS_TOKEN", "").strip()
        if not client_code or not access_token:
            raise ValueError("DHAN_CLIENT_CODE and DHAN_ACCESS_TOKEN must be set in .env")

        csv_raw = os.getenv("INSTRUMENT_MASTER_CSV", "api-scrip-master.csv").strip()
        csv_path = Path(csv_raw) if Path(csv_raw).is_absolute() else (base_dir / csv_raw)
        event_raw = os.getenv("EVENT_CALENDAR_FILE", "data/event_calendar.json").strip()
        event_path = Path(event_raw) if Path(event_raw).is_absolute() else (base_dir / event_raw)
        state_file_raw = os.getenv("STATE_FILE", "bot_state.json").strip() or "bot_state.json"
        state_file_path = Path(state_file_raw) if Path(state_file_raw).is_absolute() else (base_dir / state_file_raw)
        _default_log = f"logs/bot_{_date.today().isoformat()}.log"
        log_file_raw = os.getenv("LOG_FILE", _default_log).strip() or _default_log
        log_file_path = Path(log_file_raw) if Path(log_file_raw).is_absolute() else (base_dir / log_file_raw)

        renko_lots = max(1, int(os.getenv("RENKO_LOTS", "1")))
        bb_lots = max(1, int(os.getenv("BOLLINGER_LOTS", "1")))
        orb_lots = max(1, int(os.getenv("ORB_LOTS", "1")))
        renko_max_loss = float(os.getenv("RENKO_MAX_LOSS", "3500.0"))
        bb_max_loss = float(os.getenv("BOLLINGER_MAX_LOSS", "3500.0"))
        orb_max_loss = float(os.getenv("ORB_MAX_LOSS", "3500.0"))
        if renko_max_loss <= 0 or bb_max_loss <= 0:
            raise ValueError("Max loss limits must be positive.")

        return cls(
            dhan_client_code=client_code,
            dhan_access_token=access_token,
            live_trading=_env_bool("LIVE_TRADING", False),
            instrument_master_csv=csv_path,
            renko_lots=renko_lots,
            renko_max_loss=renko_max_loss,
            bollinger_lots=bb_lots,
            bollinger_max_loss=bb_max_loss,
            orb_lots=orb_lots,
            orb_max_loss=orb_max_loss,
            orb_confirm_bars=max(1, int(os.getenv("ORB_CONFIRM_BARS", "1"))),
            orb_range_max_pct=max(0.0, float(os.getenv("ORB_RANGE_MAX_PCT", "0.0"))),
            orb_range_min_pct=max(0.0, float(os.getenv("ORB_RANGE_MIN_PCT", "0.0"))),
            renko_box_size=float(os.getenv("RENKO_BOX_SIZE", "12.5")),
            renko_reversal_ratio=max(1, int(os.getenv("RENKO_REVERSAL_RATIO", "4"))),
            bb_period=int(os.getenv("BB_PERIOD", "20")),
            bb_std=float(os.getenv("BB_STD", "2.0")),
            bb_stop_loss_pct=float(os.getenv("BB_STOP_LOSS_PCT", "0.02")),
            trading_start=_parse_hhmm(os.getenv("TRADING_START", "09:20"), "09:20"),
            no_trade_start=_parse_hhmm(os.getenv("NO_TRADE_START", "12:00"), "12:00"),
            no_trade_end=_parse_hhmm(os.getenv("NO_TRADE_END", "13:00"), "13:00"),
            square_off_time=_parse_hhmm(os.getenv("SQUARE_OFF_TIME", "15:15"), "15:15"),
            poll_seconds=max(1, int(os.getenv("POLL_SECONDS", "2"))),
            ohlc_poll_seconds=max(5, int(os.getenv("OHLC_POLL_SECONDS", "15"))),
            state_file=state_file_path,
            log_file=log_file_path,
            daily_total_max_loss=max(0.0, float(os.getenv("DAILY_TOTAL_MAX_LOSS", "5000.0"))),
            broker_sl_enabled=_env_bool("BROKER_SL_ENABLED", True),
            renko_anchor=(os.getenv("RENKO_ANCHOR", "first_close").strip().lower() or "first_close"),
            log_max_bytes=max(0, int(os.getenv("LOG_MAX_BYTES", str(5 * 1024 * 1024)))),
            last_entry_time=_parse_hhmm(os.getenv("LAST_ENTRY_TIME", "13:30"), "13:30"),
            entry_delay_minutes=max(0, int(os.getenv("ENTRY_DELAY_MINUTES", "0"))),
            skip_expiry_day=_env_bool("SKIP_EXPIRY_DAY", False),
            skip_trading_days=os.getenv("SKIP_TRADING_DAYS", "").strip(),
            vix_filter_enabled=_env_bool("VIX_FILTER_ENABLED", False),
            vix_security_id=int(os.getenv("VIX_SECURITY_ID", "21")),
            vix_max=max(0.0, float(os.getenv("VIX_MAX", "0.0"))),
            entry_wick_max_pct=max(0.0, float(os.getenv("ENTRY_WICK_MAX_PCT", "0.0"))),
            trailing_sl_enabled=_env_bool("TRAILING_SL_ENABLED", False),
            trailing_sl_points=max(0.0, float(os.getenv("TRAILING_SL_POINTS", "0.0"))),
            gap_filter_enabled=_env_bool("GAP_FILTER_ENABLED", False),
            gap_max_pct=max(0.0, float(os.getenv("GAP_MAX_PCT", "0.0"))),
            consolidation_filter_enabled=_env_bool("CONSOLIDATION_FILTER_ENABLED", False),
            consolidation_bars=max(1, int(os.getenv("CONSOLIDATION_BARS", "15"))),
            consolidation_min_range_pct=max(0.0, float(os.getenv("CONSOLIDATION_MIN_RANGE_PCT", "0.0"))),
            pivot_filter_enabled=_env_bool("PIVOT_FILTER_ENABLED", False),
            pivot_proximity_pct=max(0.0, float(os.getenv("PIVOT_PROXIMITY_PCT", "0.0"))),
            mtf_filter_enabled=_env_bool("MTF_FILTER_ENABLED", False),
            consecutive_loss_limit=max(0, int(os.getenv("CONSECUTIVE_LOSS_LIMIT", "0"))),
            consecutive_loss_cooldown=_env_bool("CONSECUTIVE_LOSS_COOLDOWN", True),
            vix_lot_scaling_enabled=_env_bool("VIX_LOT_SCALING_ENABLED", False),
            vix_high_level=max(0.0, float(os.getenv("VIX_HIGH_LEVEL", "18.0"))),
            vix_high_lots=max(1, int(os.getenv("VIX_HIGH_LOTS", "1"))),
            paper_pf_filter_enabled=_env_bool("PAPER_PF_FILTER_ENABLED", True),
            paper_prev_day_range_max_pct=max(0.0, float(os.getenv("PAPER_PREV_DAY_RANGE_MAX_PCT", "1.5"))),
            paper_atr14_max_pct=max(0.0, float(os.getenv("PAPER_ATR14_MAX_PCT", "1.6"))),
            paper_last_entry_time=_parse_hhmm(os.getenv("PAPER_LAST_ENTRY_TIME", "09:45"), "09:45"),
            paper_oi_filter_enabled=_env_bool("PAPER_OI_FILTER_ENABLED", False),
            paper_oi_pcr_min=max(0.0, float(os.getenv("PAPER_OI_PCR_MIN", "0.7"))),
            paper_oi_pcr_max=max(0.0, float(os.getenv("PAPER_OI_PCR_MAX", "1.6"))),
            paper_oi_near_pct=max(0.0, float(os.getenv("PAPER_OI_NEAR_PCT", "0.25"))),
            max_bid_ask_spread=max(0.0, float(os.getenv("MAX_BID_ASK_SPREAD", "1.5"))),
            paper_slippage_points=max(0.0, float(os.getenv("PAPER_SLIPPAGE_POINTS", "0.5"))),
            charges_enabled=_env_bool("CHARGES_ENABLED", True),
            brokerage_per_order=max(0.0, float(os.getenv("BROKERAGE_PER_ORDER", "20.0"))),
            skip_event_days=_env_bool("SKIP_EVENT_DAYS", True),
            event_calendar_file=event_path,
        )