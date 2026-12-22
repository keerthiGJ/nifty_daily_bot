from __future__ import annotations

import math
import os
from dataclasses import dataclass, field
from datetime import date as _date, datetime as _datetime, time as dt_time
from pathlib import Path
from zoneinfo import ZoneInfo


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


def _env_raw(key: str, default: str) -> str:
    """Env value, treating blank/whitespace as unset (a blanked-out line in
    .env must mean "use the default", not crash int('')/float(''))."""
    raw = os.getenv(key)
    if raw is None or not raw.strip():
        return default
    return raw.strip()


def _parse_hhmm(val: str, default: str) -> dt_time:
    raw = (val or "").strip() or default
    try:
        hh, mm = raw.split(":")
        return dt_time(int(hh), int(mm))
    except ValueError:
        raise ValueError(f"Invalid HH:MM time {raw!r} (expected e.g. 09:20).") from None


_TRUE = {"1", "true", "yes", "on"}
_FALSE = {"0", "false", "no", "off"}


def _env_bool(key: str, default: bool = False) -> bool:
    """Strict bool: a typo must fail at startup, never silently flip a
    default-True protection (BROKER_SL_ENABLED, SKIP_EVENT_DAYS,
    PAPER_PF_FILTER_ENABLED, ...) to False (engineering audit 2026-12-19).
    Blank means unset -> default."""
    raw = os.getenv(key)
    if raw is None or not raw.strip():
        return default
    val = raw.strip().lower()
    if val in _TRUE:
        return True
    if val in _FALSE:
        return False
    raise ValueError(
        f"{key}={raw!r} is not a boolean (use true/false). Refusing to start."
    )


# --- Live-trading multi-factor gate (safety fix, 2026-12-22) ---------------
# LIVE_TRADING=true alone must NEVER enable real orders: a single env flip
# (typo, copied .env, UI spawn, watchdog env) is too easy. Live requires ALL
# THREE deliberate factors, checked here in the one place config is built:
#   1. LIVE_TRADING=true
#   2. LIVE_TRADING_CONFIRM=I_UNDERSTAND_REAL_MONEY  (exact phrase)
#   3. A confirmation file (default <repo>/live_trading_enabled.flag,
#      override path via LIVE_CONFIRMATION_FILE) containing a line
#      "ENABLE_LIVE_TRADING <YYYY-MM-DD>" dated TODAY (Asia/Kolkata), so a
#      stale flag left from an old session cannot re-arm live trading.
# Anything missing/wrong/stale -> refuse to start (fail closed), never
# silently fall back to paper and never silently go live. Paper is the
# default whenever LIVE_TRADING is unset/false, regardless of factors 2-3.
LIVE_CONFIRM_PHRASE = "I_UNDERSTAND_REAL_MONEY"
LIVE_CONFIRMATION_FILE_NAME = "live_trading_enabled.flag"


def _today_ist() -> _date:
    try:
        return _datetime.now(ZoneInfo("Asia/Kolkata")).date()
    except Exception:
        return _date.today()


def resolve_live_trading(base_dir: Path, today: _date | None = None) -> bool:
    """Return True only if every live-gate factor is present and current.

    Raises ValueError (refusing to start) when LIVE_TRADING=true but the
    confirmation phrase or today's confirmation file is missing/wrong.
    """
    if not _env_bool("LIVE_TRADING", False):
        return False
    problems: list[str] = []
    if os.getenv("LIVE_TRADING_CONFIRM", "").strip() != LIVE_CONFIRM_PHRASE:
        problems.append(
            f"LIVE_TRADING_CONFIRM must be exactly {LIVE_CONFIRM_PHRASE!r}"
        )
    flag_raw = os.getenv("LIVE_CONFIRMATION_FILE", "").strip()
    flag_path = (
        Path(flag_raw)
        if flag_raw and Path(flag_raw).is_absolute()
        else base_dir / (flag_raw or LIVE_CONFIRMATION_FILE_NAME)
    )
    expected_line = f"ENABLE_LIVE_TRADING {(today or _today_ist()).isoformat()}"
    try:
        lines = [
            ln.strip()
            for ln in flag_path.read_text(encoding="utf-8").splitlines()
        ]
    except OSError:
        lines = []
    if expected_line not in lines:
        problems.append(
            f"confirmation file {flag_path} must exist and contain a line "
            f"{expected_line!r} (dated today; delete it after the session)"
        )
    if problems:
        raise ValueError(
            "LIVE_TRADING=true but the live-trading gate is incomplete: "
            + "; ".join(problems)
            + ". Refusing to start (fail closed). "
            "Set LIVE_TRADING=false for paper."
        )
    return True


def _env_int(key: str, default: str) -> int:
    raw = _env_raw(key, default)
    try:
        return int(raw)
    except ValueError:
        raise ValueError(f"{key} must be an integer, got {raw!r}.") from None


# Hard safety cap (audit P1/P2, 2026-12-19): a typo such as RENKO_LOTS=100
# must fail at startup, never size a paper (or live) order. 5 lots = 325 qty
# at the current 65 lot size; raising this is a deliberate code change.
MAX_LOTS_PER_TRADE = 5


def _env_lots(key: str, default: str = "1") -> int:
    lots = _env_int(key, default)
    if lots > MAX_LOTS_PER_TRADE:
        raise ValueError(
            f"{key}={lots} exceeds MAX_LOTS_PER_TRADE={MAX_LOTS_PER_TRADE}. "
            "Refusing to start (fail closed)."
        )
    return max(1, lots)


def _env_float(key: str, default: str) -> float:
    """Parse a float env var, rejecting nan/inf.

    float("nan")/float("inf") parse successfully but every comparison
    against them is False, so a nan max-loss / daily-cap / spread value
    silently DISABLED the risk gate it was meant to set (audit
    2026-12-19). Fail loudly at startup instead.
    """
    raw = _env_raw(key, default)
    try:
        value = float(raw)
    except ValueError:
        raise ValueError(f"{key} must be a number, got {raw!r}.") from None
    if not math.isfinite(value):
        raise ValueError(f"{key} must be a finite number, got {raw!r}.")
    return value


@dataclass(frozen=True)
class BotConfig:
    # repr=False: credentials must never leak via repr()/logging of config.
    dhan_client_code: str = field(repr=False)
    dhan_access_token: str = field(repr=False)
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

        renko_lots = _env_lots("RENKO_LOTS")
        bb_lots = _env_lots("BOLLINGER_LOTS")
        orb_lots = _env_lots("ORB_LOTS")
        renko_max_loss = _env_float("RENKO_MAX_LOSS", "3500.0")
        bb_max_loss = _env_float("BOLLINGER_MAX_LOSS", "3500.0")
        orb_max_loss = _env_float("ORB_MAX_LOSS", "3500.0")
        if renko_max_loss <= 0 or bb_max_loss <= 0 or orb_max_loss <= 0:
            raise ValueError("Max loss limits must be positive.")
        if _env_float("RENKO_BOX_SIZE", "15") <= 0:
            raise ValueError("RENKO_BOX_SIZE must be positive.")
        if _env_int("BB_PERIOD", "20") < 2:
            raise ValueError("BB_PERIOD must be at least 2.")
        if _env_float("BB_STD", "2.0") <= 0:
            raise ValueError("BB_STD must be positive.")
        if not 0.0 < _env_float("BB_STOP_LOSS_PCT", "0.02") < 1.0:
            raise ValueError("BB_STOP_LOSS_PCT must be between 0 and 1 (exclusive).")
        # Negative risk limits used to clamp to 0, which DISABLES the gate
        # (daily_loss_breached/spread_ok treat 0 as off): a sign typo
        # silently removed the protection. Explicit 0 still disables.
        daily_total_max_loss = _env_float("DAILY_TOTAL_MAX_LOSS", "5000.0")
        max_bid_ask_spread = _env_float("MAX_BID_ASK_SPREAD", "1.5")
        if daily_total_max_loss < 0 or max_bid_ask_spread < 0:
            raise ValueError(
                "DAILY_TOTAL_MAX_LOSS / MAX_BID_ASK_SPREAD must be >= 0 "
                "(0 disables the gate; negative is a typo, refusing to start)."
            )
        # Session-window ordering: an inverted window silently means
        # "never trade" or "enter after square-off" instead of an error.
        trading_start = _parse_hhmm(os.getenv("TRADING_START", "09:20"), "09:20")
        no_trade_start = _parse_hhmm(os.getenv("NO_TRADE_START", "12:00"), "12:00")
        no_trade_end = _parse_hhmm(os.getenv("NO_TRADE_END", "13:00"), "13:00")
        square_off_time = _parse_hhmm(os.getenv("SQUARE_OFF_TIME", "15:15"), "15:15")
        last_entry_time = _parse_hhmm(os.getenv("LAST_ENTRY_TIME", "13:30"), "13:30")
        paper_last_entry_time = _parse_hhmm(
            os.getenv("PAPER_LAST_ENTRY_TIME", "09:45"), "09:45"
        )
        if not trading_start < square_off_time:
            raise ValueError("TRADING_START must be before SQUARE_OFF_TIME.")
        if no_trade_start > no_trade_end:
            raise ValueError("NO_TRADE_START must not be after NO_TRADE_END.")
        if last_entry_time > square_off_time or paper_last_entry_time > square_off_time:
            raise ValueError("LAST_ENTRY_TIME / PAPER_LAST_ENTRY_TIME must not be after SQUARE_OFF_TIME.")

        return cls(
            dhan_client_code=client_code,
            dhan_access_token=access_token,
            live_trading=resolve_live_trading(base_dir),
            instrument_master_csv=csv_path,
            renko_lots=renko_lots,
            renko_max_loss=renko_max_loss,
            bollinger_lots=bb_lots,
            bollinger_max_loss=bb_max_loss,
            orb_lots=orb_lots,
            orb_max_loss=orb_max_loss,
            orb_confirm_bars=max(1, _env_int("ORB_CONFIRM_BARS", "1")),
            orb_range_max_pct=max(0.0, _env_float("ORB_RANGE_MAX_PCT", "0.0")),
            orb_range_min_pct=max(0.0, _env_float("ORB_RANGE_MIN_PCT", "0.0")),
            renko_box_size=_env_float("RENKO_BOX_SIZE", "15"),
            renko_reversal_ratio=max(1, _env_int("RENKO_REVERSAL_RATIO", "2")),
            bb_period=_env_int("BB_PERIOD", "20"),
            bb_std=_env_float("BB_STD", "2.0"),
            bb_stop_loss_pct=_env_float("BB_STOP_LOSS_PCT", "0.02"),
            trading_start=trading_start,
            no_trade_start=no_trade_start,
            no_trade_end=no_trade_end,
            square_off_time=square_off_time,
            poll_seconds=max(1, _env_int("POLL_SECONDS", "2")),
            ohlc_poll_seconds=max(5, _env_int("OHLC_POLL_SECONDS", "15")),
            state_file=state_file_path,
            log_file=log_file_path,
            daily_total_max_loss=daily_total_max_loss,
            broker_sl_enabled=_env_bool("BROKER_SL_ENABLED", True),
            renko_anchor=(os.getenv("RENKO_ANCHOR", "first_close").strip().lower() or "first_close"),
            log_max_bytes=max(0, _env_int("LOG_MAX_BYTES", str(5 * 1024 * 1024))),
            last_entry_time=last_entry_time,
            entry_delay_minutes=max(0, _env_int("ENTRY_DELAY_MINUTES", "0")),
            skip_expiry_day=_env_bool("SKIP_EXPIRY_DAY", False),
            skip_trading_days=os.getenv("SKIP_TRADING_DAYS", "").strip(),
            vix_filter_enabled=_env_bool("VIX_FILTER_ENABLED", False),
            vix_security_id=_env_int("VIX_SECURITY_ID", "21"),
            vix_max=max(0.0, _env_float("VIX_MAX", "0.0")),
            entry_wick_max_pct=max(0.0, _env_float("ENTRY_WICK_MAX_PCT", "0.0")),
            trailing_sl_enabled=_env_bool("TRAILING_SL_ENABLED", False),
            trailing_sl_points=max(0.0, _env_float("TRAILING_SL_POINTS", "0.0")),
            gap_filter_enabled=_env_bool("GAP_FILTER_ENABLED", False),
            gap_max_pct=max(0.0, _env_float("GAP_MAX_PCT", "0.0")),
            consolidation_filter_enabled=_env_bool("CONSOLIDATION_FILTER_ENABLED", False),
            consolidation_bars=max(1, _env_int("CONSOLIDATION_BARS", "15")),
            consolidation_min_range_pct=max(0.0, _env_float("CONSOLIDATION_MIN_RANGE_PCT", "0.0")),
            pivot_filter_enabled=_env_bool("PIVOT_FILTER_ENABLED", False),
            pivot_proximity_pct=max(0.0, _env_float("PIVOT_PROXIMITY_PCT", "0.0")),
            mtf_filter_enabled=_env_bool("MTF_FILTER_ENABLED", False),
            consecutive_loss_limit=max(0, _env_int("CONSECUTIVE_LOSS_LIMIT", "0")),
            consecutive_loss_cooldown=_env_bool("CONSECUTIVE_LOSS_COOLDOWN", True),
            vix_lot_scaling_enabled=_env_bool("VIX_LOT_SCALING_ENABLED", False),
            vix_high_level=max(0.0, _env_float("VIX_HIGH_LEVEL", "18.0")),
            vix_high_lots=_env_lots("VIX_HIGH_LOTS"),
            paper_pf_filter_enabled=_env_bool("PAPER_PF_FILTER_ENABLED", True),
            paper_prev_day_range_max_pct=max(0.0, _env_float("PAPER_PREV_DAY_RANGE_MAX_PCT", "1.5")),
            paper_atr14_max_pct=max(0.0, _env_float("PAPER_ATR14_MAX_PCT", "1.6")),
            paper_last_entry_time=paper_last_entry_time,
            paper_oi_filter_enabled=_env_bool("PAPER_OI_FILTER_ENABLED", False),
            paper_oi_pcr_min=max(0.0, _env_float("PAPER_OI_PCR_MIN", "0.7")),
            paper_oi_pcr_max=max(0.0, _env_float("PAPER_OI_PCR_MAX", "1.6")),
            paper_oi_near_pct=max(0.0, _env_float("PAPER_OI_NEAR_PCT", "0.25")),
            max_bid_ask_spread=max_bid_ask_spread,
            paper_slippage_points=max(0.0, _env_float("PAPER_SLIPPAGE_POINTS", "0.5")),
            charges_enabled=_env_bool("CHARGES_ENABLED", True),
            brokerage_per_order=max(0.0, _env_float("BROKERAGE_PER_ORDER", "20.0")),
            skip_event_days=_env_bool("SKIP_EVENT_DAYS", True),
            event_calendar_file=event_path,
        )