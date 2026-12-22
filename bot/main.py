from __future__ import annotations

import atexit
import csv
import logging
import os
import signal
import time
from datetime import datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

import psutil  # type: ignore[reportMissingModuleSource]

from bot.broker_dhan import DhanClient, OptionContract, spread_ok
from bot.config import BotConfig
from bot.costs import net_trade_pnl
from bot.events import event_for_date
from bot.log_utils import file_lock, rotate_log
from bot.notifier import send_alert
from bot import paper_filters
from bot.shadow_log import append_renko_shadow
from bot.state_manager import OpenPosition, StateManager, daily_loss_breached
from bot.strategies import BollingerBandsEngine, ORBEngine, RenkoEngine

IST = ZoneInfo("Asia/Kolkata")
STRATEGY_MODE = os.getenv("STRATEGY_MODE", "RENKO_BB").strip().upper()

_cfg_log = BotConfig.from_env()
_cfg_log.log_file.parent.mkdir(parents=True, exist_ok=True)
rotate_log(_cfg_log.log_file, _cfg_log.log_max_bytes)
logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s | %(levelname)s | %(message)s",
    handlers=[logging.FileHandler(_cfg_log.log_file, encoding="utf-8"), logging.StreamHandler()],
)
log = logging.getLogger("nifty_bot")

STOP_REQUESTED = False


def _on_signal(signum, _frame) -> None:
    global STOP_REQUESTED
    log.warning("Shutdown signal (%s) received. Will flatten if open and exit.", signum)
    STOP_REQUESTED = True


def _active_strategy_for_today(now_ist: datetime) -> tuple[str, bool]:
    """Return (strategy_name, is_trading_day)."""
    wd = now_ist.weekday()
    if wd >= 5:
        return "WEEKEND", False
    if STRATEGY_MODE == "ORB_SCHED":
        # Candidate ORB-SCHED runs on Mon/Tue/Thu/Fri; Wednesday is skipped.
        if wd == 2:
            return "NO_TRADE_DAY", False
        return "ORB", True
    if wd == 2:
        return "BollingerBands", True
    return "Renko", True


BASE_DIR = Path(__file__).resolve().parent.parent
import re as _re

_STATE_TAG = _re.sub(r"[^A-Za-z0-9_-]", "_", Path(os.getenv("STATE_FILE", "bot_state.json")).stem or "bot_state")
STOP_FLAG_FILE = BASE_DIR / f"stop_{_STATE_TAG}.flag"
LOCK_FILE = BASE_DIR / f"bot_{_STATE_TAG}.lock"
TRADE_JOURNAL_FILE = BASE_DIR / "trades_journal.csv"
PAPER_SESSIONS_FILE = Path(os.getenv("PAPER_SESSIONS_FILE", str(BASE_DIR / "paper_sessions.csv")))
JOURNAL_FIELDS = [
    "exit_time",
    "session_date",
    "strategy",
    "direction",
    "trading_symbol",
    "quantity",
    "entry_time",
    "entry_option_price",
    "exit_option_price",
    "pnl",
    "exit_reason",
    "order_id",
    "gross_pnl",
    "charges",
]
STALE_DATA_MAX_AGE_SECONDS = 150.0


def _append_trade_journal(row: dict) -> None:
    """Append one closed trade to the CSV journal. Never raise into the bot loop."""
    try:
        with file_lock(TRADE_JOURNAL_FILE):
            new_file = not TRADE_JOURNAL_FILE.is_file()
            if not new_file:
                # Migrate an older journal header so new columns line up.
                try:
                    with TRADE_JOURNAL_FILE.open("r", newline="", encoding="utf-8") as fh:
                        reader = csv.DictReader(fh)
                        old_fields = list(reader.fieldnames or [])
                        old_rows = list(reader) if old_fields != JOURNAL_FIELDS else []
                    if old_rows or old_fields != JOURNAL_FIELDS:
                        with TRADE_JOURNAL_FILE.open("w", newline="", encoding="utf-8") as wfh:
                            writer = csv.DictWriter(wfh, fieldnames=JOURNAL_FIELDS, extrasaction="ignore")
                            writer.writeheader()
                            for old_row in old_rows:
                                writer.writerow({k: old_row.get(k, "") for k in JOURNAL_FIELDS})
                except Exception as exc:
                    log.warning("Journal header migrate failed: %s", exc)
            with TRADE_JOURNAL_FILE.open("a", newline="", encoding="utf-8") as fh:
                writer = csv.DictWriter(fh, fieldnames=JOURNAL_FIELDS)
                if new_file:
                    writer.writeheader()
                writer.writerow({k: row.get(k, "") for k in JOURNAL_FIELDS})
    except Exception as exc:
        log.warning("Trade journal write failed: %s", exc)


def _journal_totals_for_date(date_str: str) -> dict:
    """Sum gross_pnl/charges/pnl from today's journal rows. Never raises."""
    totals = {"gross": 0.0, "charges": 0.0, "net": 0.0}
    try:
        if not TRADE_JOURNAL_FILE.is_file():
            return totals
        with file_lock(TRADE_JOURNAL_FILE):
            if not TRADE_JOURNAL_FILE.is_file():
                return totals
            with TRADE_JOURNAL_FILE.open("r", newline="", encoding="utf-8") as fh:
                for raw in csv.DictReader(fh):
                    if str(raw.get("session_date", "")) != date_str:
                        continue
                    try:
                        totals["gross"] += float(raw.get("gross_pnl") or raw.get("pnl") or 0)
                        totals["charges"] += float(raw.get("charges") or 0)
                        totals["net"] += float(raw.get("pnl") or 0)
                    except (TypeError, ValueError):
                        continue
    except Exception as exc:
        log.warning("Journal totals read failed: %s", exc)
    return totals


def _combined_daily_realized(own_realized: float, today_str: str) -> float:
    """Account-level realized PnL today across ALL bot processes.

    Renko/BB and ORB run as separate processes with separate state files,
    so each process's own realized_pnl understates the account total.
    The shared trade journal is the cross-process record. Take the more
    negative of (own state, journal net): own closed trades are already
    in the journal (no double count), other processes' losses appear
    only in the journal, and a failed journal write still leaves own
    state as the floor. Conservative by design.
    """
    try:
        own = float(own_realized or 0.0)
    except (TypeError, ValueError):
        own = 0.0
    journal_net = _journal_totals_for_date(today_str).get("net", 0.0)
    return min(own, journal_net)


def _append_paper_session_summary(today_str: str, strat_name: str, state_mgr, totals: dict) -> None:
    """Append one paper session row. Never raise into the bot loop.

    Idempotent: a second call for the same (date, strategy, mode) with identical
    values is a no-op. Conflicting repeats are logged and not overwritten.
    """
    try:
        from bot.state_manager import DailyState  # noqa: F401
        fields = ["session_id", "session_date", "strategy", "mode", "session_status", "trades", "gross_pnl", "charges", "net_pnl", "halted_reason"]
        session_id = f"{today_str}|{strat_name}|PAPER"
        new_row = {
            "session_id": session_id,
            "session_date": today_str,
            "strategy": strat_name,
            "mode": "PAPER",
            "session_status": "completed",
            "trades": int(getattr(state_mgr.state, "trades_completed", 0)),
            "gross_pnl": round(float(totals.get("gross", 0.0)), 2),
            "charges": round(float(totals.get("charges", 0.0)), 2),
            "net_pnl": round(float(state_mgr.state.realized_pnl), 2),
            "halted_reason": state_mgr.state.halted_reason or "none",
        }
        with file_lock(PAPER_SESSIONS_FILE):
            existing = []
            if PAPER_SESSIONS_FILE.is_file():
                try:
                    with PAPER_SESSIONS_FILE.open("r", newline="", encoding="utf-8") as fh:
                        existing = list(csv.DictReader(fh))
                except Exception as exc:
                    log.warning("Paper session read failed: %s", exc)
                    existing = []
            same_key = [r for r in existing if str(r.get("session_date")) == today_str and str(r.get("strategy")) == strat_name and str(r.get("mode")) == "PAPER"]
            if same_key:
                def _norm(r):
                    return (
                        str(r.get("trades")),
                        str(r.get("gross_pnl")),
                        str(r.get("charges")),
                        str(r.get("net_pnl")),
                        str(r.get("halted_reason")),
                        str(r.get("session_status")),
                    )
                new_norm = (str(new_row["trades"]), str(new_row["gross_pnl"]), str(new_row["charges"]), str(new_row["net_pnl"]), str(new_row["halted_reason"]), "completed")
                if any(_norm(r) == new_norm for r in same_key):
                    log.info("Paper session already recorded for %s; skipping duplicate.", today_str)
                    return
                log.warning("Conflicting paper session record for %s; not overwriting. Existing=%s New=%s", today_str, same_key, new_row)
                return
            new_file = not PAPER_SESSIONS_FILE.is_file() or not existing
            old_fields = list(existing[0].keys()) if existing else []
            if existing and old_fields != fields:
                try:
                    with PAPER_SESSIONS_FILE.open("w", newline="", encoding="utf-8") as fh:
                        writer = csv.DictWriter(fh, fieldnames=fields)
                        writer.writeheader()
                        for r in existing:
                            writer.writerow({k: r.get(k, "") for k in fields})
                except Exception as exc:
                    log.warning("Paper session header migrate failed: %s", exc)
            with PAPER_SESSIONS_FILE.open("a", newline="", encoding="utf-8") as fh:
                writer = csv.DictWriter(fh, fieldnames=fields)
                if new_file and not existing:
                    writer.writeheader()
                writer.writerow({k: new_row.get(k, "") for k in fields})
    except Exception as exc:
        log.warning("Paper session summary write failed: %s", exc)


def _stop_requested() -> bool:
    return STOP_REQUESTED or STOP_FLAG_FILE.exists()


def _pid_alive(pid: int) -> bool:
    if pid <= 0:
        return False
    try:
        return bool(psutil.pid_exists(pid) and psutil.Process(pid).is_running())
    except Exception:
        return False


_LOCK_FD: int | None = None


def _os_lock_path() -> Path:
    """Sidecar file used for the OS-level lock (keeps the PID file readable)."""
    return LOCK_FILE.with_name(LOCK_FILE.name + ".oslock")


def _os_lock_acquire(fd: int) -> bool:
    """Try to take an exclusive, non-blocking OS-level lock on fd. Returns True on success."""
    try:
        if os.name == "nt":
            import msvcrt
            msvcrt.locking(fd, msvcrt.LK_NBLCK, 1)
        else:
            import fcntl
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        return True
    except (OSError, IOError):
        return False
    except Exception:
        return False


def _os_lock_release(fd: int) -> None:
    try:
        if os.name == "nt":
            import msvcrt
            msvcrt.locking(fd, msvcrt.LK_UNLCK, 1)
        else:
            import fcntl
            fcntl.flock(fd, fcntl.LOCK_UN)
    except Exception:
        pass


def _release_instance_lock() -> None:
    global _LOCK_FD
    try:
        if _LOCK_FD is not None:
            _os_lock_release(_LOCK_FD)
            try:
                os.close(_LOCK_FD)
            except Exception:
                pass
            _LOCK_FD = None
        try:
            _os_lock_path().unlink()
        except FileNotFoundError:
            pass
        except Exception:
            pass
        if LOCK_FILE.is_file():
            try:
                raw = LOCK_FILE.read_text(encoding="utf-8").strip()
                if raw == str(os.getpid()):
                    LOCK_FILE.unlink()
            except Exception:
                pass
    except Exception:
        pass


def _acquire_instance_lock() -> bool:
    """Only one bot process may run per state file. OS-level lock + PID check.

    The OS-level exclusive lock is held on a sidecar file for the whole process
    lifetime and is released automatically when the process dies (even on
    SIGKILL), which prevents stale lock files from letting a second instance
    overwrite state.
    """
    global _LOCK_FD
    os_lock_file = _os_lock_path()
    # Startup lock check: refuse if a live process already owns this state file.
    try:
        raw = LOCK_FILE.read_text(encoding="utf-8").strip()
        pid = int(raw or "0")
    except Exception:
        pid = 0
    if pid and pid != os.getpid() and _pid_alive(pid):
        log.error("Another bot instance is already running (PID %d). Exiting.", pid)
        return False
    # Remove stale PID file (no live owner).
    if pid and not _pid_alive(pid):
        try:
            LOCK_FILE.unlink()
        except FileNotFoundError:
            pass
        except Exception:
            pass
    for _ in range(5):
        try:
            fd = os.open(str(os_lock_file), os.O_RDWR | os.O_CREAT)
        except Exception as exc:
            log.error("Could not create bot lock: %s", exc)
            return False
        if not _os_lock_acquire(fd):
            # Another process holds the OS lock -> refuse to start.
            try:
                os.close(fd)
            except Exception:
                pass
            try:
                raw = LOCK_FILE.read_text(encoding="utf-8").strip()
                pid = int(raw or "0")
            except Exception:
                pid = 0
            if pid and pid != os.getpid() and _pid_alive(pid):
                log.error("Another bot instance is already running (PID %d). Exiting.", pid)
                return False
            # Stale: retry.
            try:
                os_lock_file.unlink()
            except FileNotFoundError:
                pass
            except Exception:
                pass
            continue
        # OS lock acquired. Write our PID to the (readable) lock file.
        try:
            with LOCK_FILE.open("w", encoding="utf-8") as fh:
                fh.write(str(os.getpid()))
                fh.flush()
        except Exception as exc:
            log.warning("Could not write PID to lock file: %s", exc)
        _LOCK_FD = fd
        atexit.register(_release_instance_lock)
        return True
    log.error("Could not acquire bot lock after retries.")
    return False


def _drop_forming_bar(ohlc_1m, now_ist: datetime):
    """Keep only 1m bars that are fully closed (bar start <= current minute - 1 min)."""
    if ohlc_1m is None or ohlc_1m.empty:
        return ohlc_1m
    cutoff = now_ist.replace(tzinfo=None, second=0, microsecond=0) - timedelta(minutes=1)
    return ohlc_1m[ohlc_1m["timestamp"] <= cutoff].reset_index(drop=True)


def _data_age_seconds(ohlc_1m, now_ist: datetime) -> float:
    if ohlc_1m is None or ohlc_1m.empty:
        return float("inf")
    latest = ohlc_1m["timestamp"].max()
    return (now_ist.replace(tzinfo=None) - latest).total_seconds()


def _contract_from_pos(pos: OpenPosition) -> OptionContract:
    return OptionContract(
        security_id=pos.security_id,
        trading_symbol=pos.trading_symbol,
        strike=pos.strike,
        option_type=pos.option_type,
        expiry=datetime.strptime(pos.expiry, "%Y-%m-%d").date(),
        lot_size=pos.lot_size,
    )


def main() -> None:
    signal.signal(signal.SIGINT, _on_signal)
    signal.signal(signal.SIGTERM, _on_signal)
    if hasattr(signal, "SIGBREAK"):
        signal.signal(signal.SIGBREAK, _on_signal)
    if STOP_FLAG_FILE.exists():
        STOP_FLAG_FILE.unlink()

    if not _acquire_instance_lock():
        return

    cfg = BotConfig.from_env()
    now_ist = datetime.now(IST)
    today_str = now_ist.strftime("%Y-%m-%d")

    skip_days = paper_filters.parse_skip_trading_days(cfg.skip_trading_days)
    if now_ist.weekday() in skip_days:
        log.info("Today (%s) is in SKIP_TRADING_DAYS (%s). Exiting.", today_str, cfg.skip_trading_days)
        send_alert("Skip day", f"{today_str}: weekday {now_ist.weekday()} in skip list.")
        return

    strat_name, is_weekday = _active_strategy_for_today(now_ist)
    if not is_weekday:
        log.info("Today (%s) is %s. Exiting.", today_str, strat_name)
        return

    client = DhanClient(
        client_code=cfg.dhan_client_code,
        access_token=cfg.dhan_access_token,
        instrument_csv=cfg.instrument_master_csv,
        live_trading=cfg.live_trading,
        nifty_security_id=cfg.nifty_security_id,
    )
    try:
        client.validate_session()
    except Exception as exc:
        log.error("Dhan session validation failed: %s", exc)
        send_alert("Bot startup failed", f"Dhan session validation failed: {exc}")
        raise

    # VIX filter (opt-in): block fresh entries when India VIX is elevated.
    vix_blocked = False
    vix_value = 0.0
    if cfg.vix_filter_enabled and cfg.vix_max > 0:
        try:
            vix_value = float(client.get_ltp("IDX_I", cfg.vix_security_id))
        except Exception as exc:
            vix_value = 0.0
            log.warning("VIX fetch failed: %s", exc)
        if vix_value <= 0:
            vix_blocked = True
            log.warning("VIX unavailable; entries blocked (fail closed).")
            send_alert("VIX filter", f"{today_str}: VIX unavailable; entries blocked.")
        elif vix_value > cfg.vix_max:
            vix_blocked = True
            log.warning("VIX %.2f > %.2f; entries blocked today.", vix_value, cfg.vix_max)
            send_alert("VIX filter", f"{today_str}: VIX {vix_value:.2f} > {cfg.vix_max:.2f}; entries blocked.")
        else:
            log.info("VIX filter OK: VIX %.2f <= %.2f", vix_value, cfg.vix_max)

    state_mgr = StateManager(cfg.state_file, today_str, live_trading=cfg.live_trading)

    # Startup broker-position reconciliation (LIVE only): a crash between order
    # fill and state save can leave a broker position with no local state.
    # Fail closed: halt the day instead of risking a duplicate entry.
    if cfg.live_trading:
        try:
            # Full broker startup reconciliation.
            dhan = getattr(client, "dhan", None)
            fetcher = getattr(client, "get_positions", None)
            resp = None
            api_ok = False
            try:
                if callable(fetcher):
                    resp = fetcher()
                elif dhan is not None:
                    resp = dhan.get_positions()
            except Exception as exc:
                resp = None
                log.warning("Startup position fetch failed: %s", exc)
            if not (isinstance(resp, dict) and str(resp.get("status", "")).lower() == "success"):
                log.critical("Startup: broker position API unavailable; halting.")
                send_alert("Broker reconciliation failed", f"{today_str}: broker position API unavailable; manual check required.")
                state_mgr.set_halt("BROKER_RECONCILIATION_FAILED")
            else:
                data = resp.get("data") or []
                if isinstance(data, dict):
                    data = data.get("data") or []
                broker_open = []
                for item in (data if isinstance(data, list) else []):
                    if not isinstance(item, dict):
                        continue
                    try:
                        net = float(item.get("netQty") or item.get("net_qty") or 0)
                    except (TypeError, ValueError):
                        net = 0.0
                    if net != 0:
                        broker_open.append(item)
                local_pos = state_mgr.get_open_position()
                # Multiple broker positions: halt.
                if len(broker_open) > 1:
                    log.critical("Startup: multiple broker positions open; halting.")
                    send_alert("Broker reconciliation failed", f"{today_str}: multiple broker positions open; manual check required.")
                    state_mgr.set_halt("BROKER_RECONCILIATION_FAILED")
                elif not broker_open and local_pos is None:
                    log.info("Startup: broker flat and local flat; reconciled.")
                elif broker_open and local_pos is None:
                    log.critical("Startup: broker has open position but local state empty; halting.")
                    send_alert("Broker position unreconciled", f"{today_str}: broker position exists but local state empty; manual check required.")
                    state_mgr.set_halt("BROKER_POSITION_UNRECONCILED")
                elif (not broker_open) and local_pos is not None:
                    log.critical("Startup: local open position but broker flat; halting.")
                    send_alert("Broker position unreconciled", f"{today_str}: local position exists but broker flat; manual check required.")
                    state_mgr.set_halt("BROKER_POSITION_UNRECONCILED")
                else:
                    # Both present: compare fields.
                    b = broker_open[0]
                    def _num(*keys):
                        for k in keys:
                            v = b.get(k)
                            if v not in (None, ""):
                                try:
                                    return float(v)
                                except (TypeError, ValueError):
                                    continue
                        return 0.0
                    b_sym = str(b.get("tradingSymbol") or b.get("trading_symbol") or b.get("symbol") or "").strip()
                    b_sid = str(b.get("securityId") or b.get("security_id") or "").strip()
                    b_qty = _num("netQty", "net_qty")
                    b_prod = str(b.get("productType") or b.get("product_type") or "").strip().upper()
                    mismatch = None
                    if b_sid and str(local_pos.security_id) != b_sid:
                        mismatch = "security id"
                    elif b_sym and local_pos.trading_symbol and b_sym != local_pos.trading_symbol:
                        mismatch = "trading symbol"
                    elif int(round(b_qty)) != int(local_pos.quantity):
                        mismatch = "quantity"
                    elif b_prod and b_prod not in ("", "INTRA", "INTRADAY") and b_prod != "INTRA":
                        # Only flag obvious product-type mismatch; accept common intraday aliases.
                        if b_prod not in ("MIS", "INTRA", "INTRADAY"):
                            mismatch = "product type"
                    if mismatch:
                        log.critical("Startup: %s mismatch (local vs broker); halting.", mismatch)
                        send_alert("Broker reconciliation failed", f"{today_str}: {mismatch} mismatch between local and broker; manual check required.")
                        state_mgr.set_halt("BROKER_RECONCILIATION_FAILED")
                    else:
                        log.info("Startup: broker and local positions reconciled.")
                # Pending orders check (best-effort): if broker exposes order list.
                try:
                    order_list_fn = None
                    if dhan is not None:
                        order_list_fn = getattr(dhan, "get_order_list", None) or getattr(dhan, "get_pending_orders", None)
                    if callable(order_list_fn):
                        orsp = order_list_fn()
                        if isinstance(orsp, dict) and str(orsp.get("status", "")).lower() == "success":
                            odata = orsp.get("data") or []
                            if isinstance(odata, dict):
                                odata = odata.get("data") or []
                            pending = []
                            for o in (odata if isinstance(odata, list) else []):
                                if not isinstance(o, dict):
                                    continue
                                st = str(o.get("orderStatus") or o.get("order_status") or "").upper()
                                if st in ("PENDING", "OPEN", "TRANSIT"):
                                    pending.append(o)
                            # If local has no open position but pending entry orders exist -> halt.
                            if local_pos is None and pending:
                                log.critical("Startup: pending orders exist but no local position; halting.")
                                send_alert("Broker reconciliation failed", f"{today_str}: pending broker orders with no local position; manual check required.")
                                state_mgr.set_halt("BROKER_RECONCILIATION_FAILED")
                except Exception as exc:
                    log.warning("Startup pending-order reconciliation skipped: %s", exc)
        except Exception as exc:
            log.warning("Startup position reconciliation failed: %s", exc)
            try:
                state_mgr.set_halt("BROKER_RECONCILIATION_FAILED")
            except Exception:
                pass

    renko_engine = RenkoEngine(
        box_size=cfg.renko_box_size,
        reversal_ratio=cfg.renko_reversal_ratio,
        anchor=cfg.renko_anchor,
    )
    bb_engine = BollingerBandsEngine(
        period=cfg.bb_period,
        std_dev=cfg.bb_std,
        stop_loss_pct=cfg.bb_stop_loss_pct,
    )
    orb_engine = ORBEngine(
        range_min=30,
        rr=3.0,
        confirm_bars=cfg.orb_confirm_bars,
        range_max_pct=cfg.orb_range_max_pct,
        range_min_pct=cfg.orb_range_min_pct,
    )

    # Restore in-memory engine state saved before a restart (same session).
    saved_engine_state = state_mgr.get_engine_state()
    try:
        bb_saved = saved_engine_state.get("bb") or {}
        if bb_saved.get("entry_bar_ts"):
            bb_engine._entry_bar_ts = datetime.strptime(bb_saved["entry_bar_ts"], "%Y-%m-%d %H:%M:%S")
        if bb_saved.get("exit_bar_ts"):
            bb_engine._exit_bar_ts = datetime.strptime(bb_saved["exit_bar_ts"], "%Y-%m-%d %H:%M:%S")
    except Exception as exc:
        log.warning("Could not restore BB engine state: %s", exc)
    try:
        rk_saved = saved_engine_state.get("renko") or {}
        for attr in ("ce_pullback_ema9", "ce_pullback_ema21", "pe_pullback_ema9", "pe_pullback_ema21"):
            if attr in rk_saved:
                setattr(renko_engine._signal_state, attr, bool(rk_saved[attr]))
        if rk_saved.get("previous_trade_direction") in ("LONG", "SHORT"):
            renko_engine._signal_state.previous_trade_direction = rk_saved["previous_trade_direction"]
    except Exception as exc:
        log.warning("Could not restore Renko engine state: %s", exc)

    def engine_snapshot() -> dict:
        def fmt_ts(val) -> str:
            try:
                return val.strftime("%Y-%m-%d %H:%M:%S") if val is not None else ""
            except Exception:
                return ""

        sig = renko_engine._signal_state
        return {
            "bb": {
                "entry_bar_ts": fmt_ts(bb_engine._entry_bar_ts),
                "exit_bar_ts": fmt_ts(bb_engine._exit_bar_ts),
            },
            "renko": {
                "ce_pullback_ema9": bool(sig.ce_pullback_ema9),
                "ce_pullback_ema21": bool(sig.ce_pullback_ema21),
                "pe_pullback_ema9": bool(sig.pe_pullback_ema9),
                "pe_pullback_ema21": bool(sig.pe_pullback_ema21),
                "previous_trade_direction": sig.previous_trade_direction,
            },
        }

    last_engine_snapshot = saved_engine_state

    def persist_engine_state() -> None:
        nonlocal last_engine_snapshot
        snap = engine_snapshot()
        if snap != last_engine_snapshot:
            state_mgr.set_engine_state(snap)
            last_engine_snapshot = snap

    log.info(
        "Bot started | Date=%s (%s) | Strategy=%s | Mode=%s | SquareOff=%s | PID=%d",
        today_str,
        now_ist.strftime("%A"),
        strat_name,
        "LIVE" if cfg.live_trading else "PAPER",
        cfg.square_off_time.strftime("%H:%M"),
        os.getpid(),
    )
    send_alert(
        "Bot started",
        f"{today_str} | {strat_name} | {'LIVE' if cfg.live_trading else 'PAPER'} | PID {os.getpid()}",
    )

    def finalize_exit(pos: OpenPosition, reason: str, exit_px: float, info: str, halt_day: bool) -> None:
        nonlocal consecutive_losses, cooldown_active
        gross_pnl, charges, pnl = net_trade_pnl(
            pos.entry_option_price,
            exit_px,
            pos.quantity,
            charges_enabled=cfg.charges_enabled,
            brokerage_per_order=cfg.brokerage_per_order,
        )
        state_mgr.record_closed_trade(pnl, halt_reason=reason if halt_day else "")
        _append_trade_journal(
            {
                "exit_time": datetime.now(IST).strftime("%Y-%m-%d %H:%M:%S"),
                "session_date": state_mgr.session_date,
                "strategy": pos.strategy,
                "direction": pos.direction,
                "trading_symbol": pos.trading_symbol,
                "quantity": pos.quantity,
                "entry_time": pos.entry_time,
                "entry_option_price": pos.entry_option_price,
                "exit_option_price": exit_px,
                "pnl": pnl,
                "exit_reason": reason,
                "order_id": info,
                "gross_pnl": gross_pnl,
                "charges": charges,
            }
        )
        # Renko shadow log (paper only, measurement only — never gates).
        if pos.strategy == "Renko" and not cfg.live_trading:
            append_renko_shadow(
                session_date=state_mgr.session_date,
                signal_time=pos.entry_time,
                direction=pos.direction,
                option_type=pos.option_type,
                strike=pos.strike,
                trading_symbol=pos.trading_symbol,
                quantity=pos.quantity,
                entry_premium=pos.entry_option_price,
                entry_premium_source="paper_fill",
                exit_time=datetime.now(IST).strftime("%Y-%m-%d %H:%M:%S"),
                exit_premium=exit_px,
                exit_premium_source="paper_fill",
                exit_reason=reason,
                renko_box_size=cfg.renko_box_size,
                renko_reversal_ratio=cfg.renko_reversal_ratio,
                charges_enabled=cfg.charges_enabled,
                brokerage_per_order=cfg.brokerage_per_order,
                mode="PAPER",
            )
        if pnl < 0:
            consecutive_losses += 1
        else:
            consecutive_losses = 0
        if cfg.consecutive_loss_limit > 0 and consecutive_losses >= cfg.consecutive_loss_limit and cfg.consecutive_loss_cooldown:
            cooldown_active = True
            log.warning("Consecutive loss limit reached (%d). Entries disabled for the rest of the day.", consecutive_losses)
            send_alert("Consecutive loss cooldown", f"{consecutive_losses} losses in a row. Entries disabled for today.")
        if pos.strategy == "Renko":
            renko_engine.update_previous_trade_direction(pos.direction)
        persist_engine_state()
        log.info(
            "EXITED %s | reason=%s | entry=%.2f exit=%.2f qty=%d | gross=Rs.%.2f charges=Rs.%.2f net=Rs.%.2f | order=%s",
            pos.trading_symbol,
            reason,
            pos.entry_option_price,
            exit_px,
            pos.quantity,
            gross_pnl,
            charges,
            pnl,
            info,
        )
        send_alert(
            "Trade exited" + (" (HALT)" if halt_day else ""),
            f"{pos.trading_symbol} | {reason} | entry={pos.entry_option_price:.2f} exit={exit_px:.2f} | gross=Rs.{gross_pnl:.2f} charges=Rs.{charges:.2f} net=Rs.{pnl:.2f}",
        )

    def close_open_position(
        pos: OpenPosition, reason: str, halt_day: bool = False, ltp_hint: float = 0.0
    ) -> tuple[str, str]:
        """Send one exit order. Returns (status, order_id): ok / failed / unknown."""
        contract = _contract_from_pos(pos)
        # Cancel the broker-side protective SL first so it cannot sell after our exit.
        if cfg.live_trading and pos.sl_order_id:
            sl_state, sl_px, sl_detail = client.cancel_protective_sl(pos.sl_order_id)
            if sl_state == "FILLED":
                fill_px = sl_px if sl_px > 0 else (ltp_hint if ltp_hint > 0 else client.get_ltp("NSE_FNO", pos.security_id))
                if fill_px <= 0:
                    log.error("Protective SL %s filled but fill price unavailable.", pos.sl_order_id)
                    return "failed", ""
                finalize_exit(pos, "BROKER_SL", fill_px, pos.sl_order_id, halt_day)
                return "ok", pos.sl_order_id
            if sl_state == "PENDING":
                log.error("Protective SL %s still pending (%s); not sending another SELL this round.", pos.sl_order_id, sl_detail)
                return "failed", ""
        ok, exit_px, info = client.execute_market_order(
            contract, side="SELL", quantity=pos.quantity, tag=f"EXIT_{reason}", ltp_hint=ltp_hint,
            slippage_points=cfg.paper_slippage_points,
        )
        if ok:
            _parsed = None
            try:
                from bot.order_state import parse_partial_info
                _parsed = parse_partial_info(info)
            except Exception:
                _parsed = None
            if _parsed is not None:
                _oid, _filled = _parsed
                remaining = pos.quantity - (_filled if _filled > 0 else 0)
                if remaining <= 0:
                    finalize_exit(pos, reason, exit_px, _oid, halt_day)
                    return "ok", _oid
                # Partial sell: update position quantity, keep open.
                pos.quantity = remaining
                try:
                    state_mgr.set_open_position(pos)
                except Exception:
                    pass
                send_alert("Partial sell", f"{pos.trading_symbol} sold {_filled}/{pos.quantity + _filled}; {remaining} remain.")
                return "failed", _oid
            finalize_exit(pos, reason, exit_px, info, halt_day)
            return "ok", info
        if info.startswith("ORDER_UNKNOWN|"):
            parts = info.split("|", 2)
            order_id = parts[1] if len(parts) > 1 else ""
            log.error("CRITICAL: Exit order state unknown for %s (%s): %s", pos.trading_symbol, reason, info)
            return "unknown", order_id
        log.error("CRITICAL: Failed to exit %s (%s): %s", pos.trading_symbol, reason, info)
        return "failed", ""

    def flatten(
        pos: OpenPosition, reason: str, halt_day: bool = False, ltp_hint: float = 0.0, max_rounds: int = 3
    ) -> bool:
        """Close a position safely. Never blindly re-sends when an order state is unknown."""
        contract = _contract_from_pos(pos)
        for round_no in range(1, max_rounds + 1):
            status, order_id = close_open_position(pos, reason, halt_day, ltp_hint=ltp_hint)
            if status == "ok":
                return True
            if status == "failed":
                if _stop_requested():
                    return False
                log.error("Exit attempt %d/%d failed; retrying in 5s.", round_no, max_rounds)
                time.sleep(5)
                continue
            # Order state unknown: reconcile this exact order, do not place a new one yet.
            log.critical("Exit order %s unconfirmed; reconciling with broker positions/order book.", order_id)
            for attempt in range(1, 61):
                time.sleep(5)
                res, px, rinfo = client.resolve_order(
                    contract, "SELL", pos.quantity, order_id, allow_cancel=(attempt >= 6)
                )
                if res == "FILLED":
                    finalize_exit(pos, reason, px, order_id, halt_day)
                    return True
                if res == "FAILED":
                    log.warning("Exit order %s confirmed not filled (%s); will retry exit.", order_id, rinfo)
                    break
                if attempt % 6 == 0:
                    log.warning("Waiting on exit order %s confirmation: %s", order_id, rinfo)
            else:
                log.critical(
                    "Exit order %s still unconfirmed after 5 min. Stopping bot. CHECK DHAN ORDERS/POSITIONS NOW.",
                    order_id,
                )
                raise RuntimeError("Unconfirmed exit order; manual check required")
        return False

    def resolve_unknown_entry(contract: OptionContract, qty: int, order_id: str) -> tuple[bool, float]:
        """Reconcile an entry order with unknown state. Never re-sends while pending."""
        log.critical("Entry order %s unconfirmed; reconciling with broker.", order_id)
        for attempt in range(1, 61):
            time.sleep(5)
            res, px, rinfo = client.resolve_order(
                contract, "BUY", qty, order_id, allow_cancel=(attempt >= 6)
            )
            if res == "FILLED":
                return True, px
            if res == "FAILED":
                log.error("Entry order %s confirmed not filled (%s).", order_id, rinfo)
                return False, 0.0
            if attempt % 6 == 0:
                log.warning("Waiting on entry order %s confirmation: %s", order_id, rinfo)
        log.critical(
            "Entry order %s still unconfirmed after 5 min. Stopping bot. CHECK DHAN ORDERS/POSITIONS NOW.",
            order_id,
        )
        raise RuntimeError("Unconfirmed entry order; manual check required")

    event_today = ""
    if cfg.skip_event_days and cfg.event_calendar_file is not None:
        event_today = event_for_date(cfg.event_calendar_file, today_str)
        if event_today:
            log.warning("Event day (%s): fresh entries disabled today.", event_today)
            send_alert("Event day skip", f"{today_str}: fresh entries disabled ({event_today}).")

    # Expiry-day guard (opt-in): weekly expiry (Thursday) gamma/pinning risk.
    expiry_today = bool(cfg.skip_expiry_day and now_ist.weekday() == 3)
    if expiry_today:
        log.warning("Expiry day (Thursday): fresh entries disabled today.")
        send_alert("Expiry day skip", f"{today_str}: fresh entries disabled (expiry day).")

    entry_cutoff = paper_filters.effective_last_entry_time(cfg, STRATEGY_MODE)
    paper_filter = paper_filters.prepare_paper_pf_filter(client, cfg, now_ist.date())
    gap_blocked = False
    gap_prev_close = 0.0
    gap_reason = ""
    if cfg.gap_filter_enabled and cfg.gap_max_pct > 0:
        gap_blocked, gap_reason, gap_prev_close = paper_filters.prepare_gap_filter(client, cfg, now_ist.date())
        if gap_blocked:
            log.warning("GAP filter: entries blocked | %s", gap_reason)
            send_alert("Gap filter", f"{today_str}: entries blocked ({gap_reason}).")
        else:
            log.info("GAP filter armed | %s", gap_reason)
    pivot_level = 0.0
    if cfg.pivot_filter_enabled and cfg.pivot_proximity_pct > 0:
        pivot_level = paper_filters.prepare_pivot_level(client, now_ist.date())
        if pivot_level > 0:
            log.info("Pivot filter armed | pivot %.2f", pivot_level)
        else:
            log.warning("Pivot filter: previous-day data unavailable; inactive.")
    if paper_filter.active:
        if paper_filter.allowed:
            log.info(
                "PAPER PF filter active | %s | fresh-entry cutoff=%s",
                paper_filter.reason,
                entry_cutoff.strftime("%H:%M"),
            )
        else:
            log.warning("PAPER PF filter: fresh entries disabled today | %s", paper_filter.reason)
            send_alert("PAPER PF filter skip", f"{today_str}: fresh entries disabled ({paper_filter.reason}).")

    ohlc_1m = None
    last_ohlc_fetch = 0.0
    last_stale_log = 0.0
    last_stale_alert = 0.0
    last_mtm_ok = time.monotonic()
    mtm_skip_alerted = False
    last_ltp_warn = 0.0
    last_spread_skip_log = 0.0
    last_spread_skip_alert = 0.0
    oi_error = ""
    oi_error_at = 0.0
    oi_block_alerted = False
    last_entry_fail_at = 0.0
    gap_evaluated = False
    consecutive_losses = 0
    cooldown_active = False

    def _entry_blocked(direction=None):
        """Return a non-empty reason if any entry filter blocks a fresh trade."""
        if event_today or expiry_today:
            return "event/expiry day"
        if paper_filter.active and not paper_filter.allowed:
            return "PAPER PF filter"
        if vix_blocked:
            return "VIX filter"
        if gap_blocked:
            return "GAP filter"
        if cooldown_active:
            return "consecutive-loss cooldown"
        if cfg.consolidation_filter_enabled and cfg.consolidation_min_range_pct > 0:
            if not paper_filters.consolidation_ok(ohlc_1m, cfg.consolidation_bars, cfg.consolidation_min_range_pct):
                return "consolidation filter"
        if cfg.pivot_filter_enabled and cfg.pivot_proximity_pct > 0 and pivot_level > 0:
            try:
                _spot = client.get_ltp(cfg.nifty_exchange_segment, cfg.nifty_security_id)
                if _spot and _spot > 0 and paper_filters.near_pivot(_spot, pivot_level, cfg.pivot_proximity_pct):
                    return "pivot filter"
            except Exception:
                pass
        if cfg.no_trade_start <= cur_time < cfg.no_trade_end:
            return "no-trade window"
        if cur_time >= entry_cutoff:
            return "late-entry cutoff"
        if direction is not None:
            if cfg.mtf_filter_enabled and not paper_filters.mtf_trend_ok(ohlc_1m, direction):
                return "MTF filter"
            if not paper_filters.wick_ratio_ok(ohlc_1m, direction, cfg.entry_wick_max_pct):
                return "wick filter"
        return ""

    while not _stop_requested():
        now_ist = datetime.now(IST)
        cur_time = now_ist.time()
        open_pos = state_mgr.get_open_position()

        # 1. Hard Intraday Square-Off at 15:15 IST (guaranteed same-day exit)
        if cur_time >= cfg.square_off_time:
            if open_pos is not None:
                flatten(open_pos, "EOD_SQUARE_OFF", halt_day=True)
                remaining = state_mgr.get_open_position()
                if remaining is not None:
                    log.critical("EOD square-off did not complete! Position still open: %s", remaining.trading_symbol)
            log.info("Reached square-off time (%s). Session complete.", cfg.square_off_time.strftime("%H:%M"))
            break

        # 2. Wait for market open (plus optional entry delay to skip opening trap)
        effective_start = cfg.trading_start
        if cfg.entry_delay_minutes > 0:
            from datetime import timedelta as _td
            effective_start = (datetime.combine(datetime.today(), cfg.trading_start) + _td(minutes=cfg.entry_delay_minutes)).time()
        if cur_time < effective_start:
            time.sleep(cfg.poll_seconds)
            continue

        # 3. Daily Max-Loss Kill-Switch on option MTM — runs even if OHLC API is down.
        opt_ltp = 0.0
        unrealized_pnl = 0.0
        if open_pos is not None:
            opt_ltp = client.get_ltp("NSE_FNO", open_pos.security_id)
            if opt_ltp > 0:
                last_mtm_ok = time.monotonic()
                mtm_skip_alerted = False
                # Bot always BUYs the option (CE for LONG, PE for SHORT), so PnL is
                # (ltp - entry) * qty for both directions.
                unrealized_pnl = (opt_ltp - open_pos.entry_option_price) * open_pos.quantity
                if open_pos.strategy == "BollingerBands":
                    max_loss_cap = cfg.bollinger_max_loss
                elif open_pos.strategy == "ORB":
                    max_loss_cap = cfg.orb_max_loss
                else:
                    max_loss_cap = cfg.renko_max_loss
                if unrealized_pnl <= -abs(max_loss_cap):
                    log.warning("Max loss breached (MTM=Rs.%.2f <= -Rs.%.2f). Closing.", unrealized_pnl, max_loss_cap)
                    flatten(open_pos, "DAILY_MAX_LOSS", halt_day=True, ltp_hint=opt_ltp)
                    continue
            else:
                if time.monotonic() - last_ltp_warn > 30:
                    log.warning("Option LTP unavailable for %s; MTM max-loss check skipped.", open_pos.trading_symbol)
                    last_ltp_warn = time.monotonic()
                if not mtm_skip_alerted and (time.monotonic() - last_mtm_ok) > 300:
                    mtm_skip_alerted = True
                    log.error("Option LTP unavailable for 5+ minutes; MTM max-loss check blind.")
                    send_alert("LTP unavailable", f"MTM max-loss check skipped for 5+ minutes for {open_pos.trading_symbol}.")

        # 3b. Account-level daily total loss circuit breaker (realized + unrealized).
        # Realized is combined across processes via the shared journal, so
        # Renko + ORB together cannot exceed the daily cap. Skip when already
        # halted to avoid a tight spin loop (re-saving state + re-alerting).
        combined_realized = _combined_daily_realized(state_mgr.state.realized_pnl, today_str)
        if not getattr(state_mgr.state, "halted_reason", None) and daily_loss_breached(combined_realized, unrealized_pnl, cfg.daily_total_max_loss):
            total_pnl = combined_realized + unrealized_pnl
            log.warning("Daily total loss limit breached (total=Rs.%.2f <= -Rs.%.2f).", total_pnl, cfg.daily_total_max_loss)
            if open_pos is not None:
                flatten(open_pos, "DAILY_TOTAL_MAX_LOSS", halt_day=True, ltp_hint=opt_ltp)
            else:
                state_mgr.set_halt("DAILY_TOTAL_MAX_LOSS")
                send_alert("Daily total loss limit hit", f"Total PnL Rs.{total_pnl:.2f}. Trading halted for today.")
            continue

        # 4. If no position is open and we already finished 1 trade (or halted), idle until EOD
        allowed, block_reason = state_mgr.can_open_new_trade()
        if open_pos is None and not allowed:
            time.sleep(max(5, cfg.poll_seconds))
            continue

        # 5. Fetch 1m OHLC at most once per ohlc_poll_seconds (reduces Dhan timeouts).
        now_mono = time.monotonic()
        if ohlc_1m is None or (now_mono - last_ohlc_fetch) >= cfg.ohlc_poll_seconds:
            last_ohlc_fetch = now_mono
            try:
                raw = client.fetch_nifty_1m_ohlc(lookback_days=4)
            except Exception as exc:
                log.warning("Market data poll failed: %s", exc)
                time.sleep(cfg.poll_seconds)
                continue
            ohlc_1m = _drop_forming_bar(raw, datetime.now(IST))
            if ohlc_1m.empty:
                log.warning("No complete 1m candles available yet.")
                time.sleep(cfg.poll_seconds)
                continue
            # Evaluate opening gap once (gap filter).
            if cfg.gap_filter_enabled and cfg.gap_max_pct > 0 and not gap_evaluated and gap_prev_close > 0:
                gap_evaluated = True
                blocked, reason = paper_filters.gap_blocked_now(ohlc_1m, now_ist.date(), gap_prev_close, cfg.gap_max_pct)
                if blocked:
                    gap_blocked = True
                    log.warning("GAP filter: %s", reason)
                    send_alert("Gap filter", f"{today_str}: {reason}.")
                else:
                    log.info("GAP filter OK: %s", reason)

        # 6. Stale data guard (holiday / feed down): do not trade on old bars.
        age = _data_age_seconds(ohlc_1m, datetime.now(IST))
        if age > STALE_DATA_MAX_AGE_SECONDS:
            if now_mono - last_stale_log > 30:
                log.warning(
                    "Market data stale: latest complete bar is %.0fs old. Skipping strategy evaluation.", age
                )
                last_stale_log = now_mono
            # Escalate if an open position exists and data stays stale.
            if open_pos is not None and now_mono - last_stale_alert > 120:
                send_alert("Stale market data", f"{today_str}: open position present while data stale ({age:.0f}s). Risk cannot be recalculated; protective orders rely on broker SL.")
                last_stale_alert = now_mono
            time.sleep(cfg.poll_seconds)
            continue

        # 7. Evaluate active strategy (Renko on Mon/Tue/Thu/Fri, BollingerBands on Wed)
        active_strat = open_pos.strategy if open_pos is not None else strat_name
        if active_strat == "BollingerBands":
            decision = bb_engine.evaluate(
                ohlc_1m,
                is_open=(open_pos is not None),
                direction=open_pos.direction if open_pos else "",
                stop_underlying=open_pos.stop_underlying if open_pos else 0.0,
                target_underlying=open_pos.target_underlying if open_pos else 0.0,
            )
        elif active_strat == "ORB":
            decision = orb_engine.evaluate(
                ohlc_1m,
                is_open=(open_pos is not None),
                direction=open_pos.direction if open_pos else "",
                entry_underlying=open_pos.entry_underlying if open_pos else 0.0,
                stop_underlying=open_pos.stop_underlying if open_pos else 0.0,
                target_underlying=open_pos.target_underlying if open_pos else 0.0,
            )
        else:
            decision = renko_engine.evaluate(
                ohlc_1m,
                is_open=(open_pos is not None),
                direction=open_pos.direction if open_pos else "",
                entry_underlying=open_pos.entry_underlying if open_pos else 0.0,
                stop_underlying=open_pos.stop_underlying if open_pos else 0.0,
                rr_armed=open_pos.rr_armed if open_pos else False,
            )

        persist_engine_state()

        # 8. Process EXIT or update RR state
        if open_pos is not None:
            if decision.action == "EXIT":
                flatten(open_pos, decision.exit_reason or "SIGNAL_EXIT", halt_day=False)
            else:
                if decision.rr_armed != open_pos.rr_armed:
                    open_pos.rr_armed = decision.rr_armed
                    state_mgr.set_open_position(open_pos)
                # Trailing stop-loss (opt-in): ratchet stop in favorable direction.
                if cfg.trailing_sl_enabled and cfg.trailing_sl_points > 0:
                    try:
                        spot = client.get_ltp(cfg.nifty_exchange_segment, cfg.nifty_security_id)
                        if spot and spot > 0:
                            if open_pos.direction == "LONG":
                                profit = spot - open_pos.entry_underlying
                                if profit >= cfg.trailing_sl_points:
                                    new_stop = spot - cfg.trailing_sl_points
                                    if new_stop > open_pos.stop_underlying:
                                        open_pos.stop_underlying = new_stop
                                        state_mgr.set_open_position(open_pos)
                                        log.info("Trailing SL raised to %.2f (spot %.2f)", new_stop, spot)
                            else:
                                profit = open_pos.entry_underlying - spot
                                if profit >= cfg.trailing_sl_points:
                                    new_stop = spot + cfg.trailing_sl_points
                                    if new_stop < open_pos.stop_underlying:
                                        open_pos.stop_underlying = new_stop
                                        state_mgr.set_open_position(open_pos)
                                        log.info("Trailing SL lowered to %.2f (spot %.2f)", new_stop, spot)
                    except Exception as exc:
                        log.warning("Trailing SL update failed: %s", exc)
            time.sleep(cfg.poll_seconds)
            continue

        # 9. Fresh-entry filters (consolidated)
        _block = _entry_blocked()
        if _block:
            log.info("Entry blocked: %s", _block)
            time.sleep(cfg.poll_seconds)
            continue

        # 10. Process fresh ENTER_LONG / ENTER_SHORT
        if decision.action in ("ENTER_LONG", "ENTER_SHORT"):
            direction = "LONG" if decision.action == "ENTER_LONG" else "SHORT"
            _block = _entry_blocked(direction)
            if _block:
                log.info("Entry blocked: %s", _block)
                time.sleep(cfg.poll_seconds)
                continue
            if paper_filters.is_oi_filter_active(cfg):
                now_oi = time.monotonic()
                metrics = None
                if not (oi_error and (now_oi - oi_error_at) < 60):
                    try:
                        metrics = paper_filters.compute_option_chain_metrics(client.fetch_nifty_option_chain())
                        oi_error = ""
                    except Exception as exc:
                        oi_error = str(exc)
                        oi_error_at = now_oi
                oi_state = paper_filters.evaluate_paper_oi_filter(cfg, direction, metrics, error=oi_error)
                if not oi_state.allowed:
                    log.warning("PAPER OI filter blocked %s | %s", direction, oi_state.reason)
                    if not oi_block_alerted:
                        oi_block_alerted = True
                        send_alert("PAPER OI filter skip", f"{today_str}: {direction} entry blocked ({oi_state.reason}).")
                    time.sleep(cfg.poll_seconds)
                    continue
                oi_block_alerted = False
                log.info("PAPER OI filter allowed %s | %s", direction, oi_state.reason)
            try:
                spot = client.get_ltp(cfg.nifty_exchange_segment, cfg.nifty_security_id)
                if spot <= 0:
                    spot = decision.entry_underlying
                contract = client.resolve_atm_contract(spot, direction, strike_step=cfg.strike_step)
            except Exception as exc:
                log.error("Contract resolution failed: %s", exc)
                time.sleep(cfg.poll_seconds)
                continue
            # Bid-ask spread guard: skip illiquid / wide-spread contracts.
            if cfg.max_bid_ask_spread > 0:
                bid_px, ask_px = client.get_bid_ask("NSE_FNO", contract.security_id)
                if not spread_ok(bid_px, ask_px, cfg.max_bid_ask_spread, live=cfg.live_trading):
                    now_spread = time.monotonic()
                    if now_spread - last_spread_skip_log > 60:
                        log.warning(
                            "Entry skipped: %s bid=%.2f ask=%.2f spread=%.2f > max %.2f",
                            contract.trading_symbol, bid_px, ask_px, ask_px - bid_px, cfg.max_bid_ask_spread,
                        )
                        last_spread_skip_log = now_spread
                    if now_spread - last_spread_skip_alert > 300:
                        last_spread_skip_alert = now_spread
                        send_alert(
                            "Entry skipped",
                            f"{contract.trading_symbol} bid-ask spread Rs.{ask_px - bid_px:.2f} > limit Rs.{cfg.max_bid_ask_spread:.2f}.",
                        )
                    time.sleep(cfg.poll_seconds)
                    continue
            if strat_name == "BollingerBands":
                lots = cfg.bollinger_lots
            elif strat_name == "ORB":
                lots = cfg.orb_lots
            else:
                lots = cfg.renko_lots
            if cfg.vix_lot_scaling_enabled and vix_value > cfg.vix_high_level:
                lots = min(lots, cfg.vix_high_lots)
                log.info("VIX lot scaling: VIX %.2f > %.2f, lots capped to %d.", vix_value, cfg.vix_high_level, lots)
            lots = max(1, int(lots))
            qty = lots * contract.lot_size

            ok, fill_px, order_id = client.execute_market_order(
                contract, side="BUY", quantity=qty, tag=f"ENT_{strat_name[:6]}",
                slippage_points=cfg.paper_slippage_points,
            )
            if not ok and order_id.startswith("ORDER_UNKNOWN|"):
                oid = order_id.split("|", 2)[1] if order_id.count("|") >= 2 else ""
                ok, fill_px = resolve_unknown_entry(contract, qty, oid)
                order_id = oid
            if ok:
                sl_order_id = ""
                emergency_flattened = False
                # Partial-fill awareness: a BUY may have filled less than requested.
                try:
                    from bot.order_state import parse_partial_info
                    _partial = parse_partial_info(order_id)
                except Exception:
                    _partial = None
                if _partial is not None:
                    _pid, _pfilled = _partial
                    if _pfilled > 0 and _pfilled < qty:
                        qty = _pfilled
                        filled_qty_partial = True
                    else:
                        filled_qty_partial = False
                    order_id = _pid if _pid else order_id
                    if filled_qty_partial:
                        send_alert("Partial fill", f"{contract.trading_symbol} BUY filled {qty}/{lots * contract.lot_size}.")
                else:
                    filled_qty_partial = False
                if cfg.live_trading and cfg.broker_sl_enabled and fill_px > 0 and qty > 0:
                    if strat_name == "BollingerBands":
                        max_loss_cap = cfg.bollinger_max_loss
                    elif strat_name == "ORB":
                        max_loss_cap = cfg.orb_max_loss
                    else:
                        max_loss_cap = cfg.renko_max_loss
                    sl_trigger = round(fill_px - max_loss_cap / qty, 2)
                    if sl_trigger > 0:
                        sl_ok, sl_order_id = client.place_protective_sl(contract, qty, sl_trigger, tag="SL_ENTRY")
                        if sl_ok:
                            log.info("Protective SL placed | order=%s trigger=%.2f", sl_order_id, sl_trigger)
                        else:
                            sl_order_id = ""
                            log.error("Protective SL order failed; emergency flattening position.")
                            send_alert("Protective SL failed", f"{contract.trading_symbol} broker SL not placed (trigger {sl_trigger:.2f}).")
                            if cfg.live_trading:
                                try:
                                    state_mgr.set_halt("BROKER_SL_FAILED")
                                except Exception:
                                    pass
                                # Emergency auto-flatten: never leave an unprotected position.
                                try:
                                    emrg_pos = OpenPosition(
                                        strategy=strat_name,
                                        direction=direction,
                                        option_type=contract.option_type,
                                        trading_symbol=contract.trading_symbol,
                                        security_id=contract.security_id,
                                        strike=contract.strike,
                                        expiry=contract.expiry.strftime("%Y-%m-%d"),
                                        lots=lots,
                                        lot_size=contract.lot_size,
                                        quantity=qty,
                                        entry_option_price=fill_px,
                                        entry_underlying=decision.entry_underlying,
                                        stop_underlying=decision.stop_underlying,
                                        target_underlying=decision.target_underlying,
                                        entry_time=now_ist.strftime("%H:%M:%S"),
                                        order_id=order_id,
                                        sl_order_id="",
                                    )
                                except Exception:
                                    emrg_pos = None
                                confirmed_flat = False
                                for _attempt in range(3):
                                    # Determine actual open quantity from broker (preferred).
                                    remaining = 0
                                    api_ok = False
                                    pos_summary = None
                                    try:
                                        fetcher = getattr(client, "get_positions", None)
                                        if callable(fetcher):
                                            resp = fetcher()
                                        else:
                                            dhan = getattr(client, "dhan", None)
                                            resp = dhan.get_positions() if dhan is not None else None
                                        if isinstance(resp, dict) and str(resp.get("status", "")).lower() == "success":
                                            data = resp.get("data") or []
                                            if isinstance(data, dict):
                                                data = data.get("data") or []
                                            for item in (data if isinstance(data, list) else []):
                                                if not isinstance(item, dict):
                                                    continue
                                                sid = str(item.get("securityId") or item.get("security_id") or "")
                                                if sid != str(int(contract.security_id)):
                                                    continue
                                                try:
                                                    net = float(item.get("netQty") or item.get("net_qty") or 0)
                                                except (TypeError, ValueError):
                                                    net = 0.0
                                                def _n(*ks):
                                                    for k in ks:
                                                        v = item.get(k)
                                                        if v not in (None, ""):
                                                            try:
                                                                return float(v)
                                                            except (TypeError, ValueError):
                                                                continue
                                                    return 0.0
                                                pos_summary = {"net": net, "buy_qty": _n("buyQty", "buy_qty"), "sell_qty": _n("sellQty", "sell_qty")}
                                                api_ok = True
                                                break
                                            if pos_summary is None:
                                                pos_summary = {"net": 0.0}
                                                api_ok = True
                                    except Exception as exc:
                                        log.warning("Emergency flatten: broker position fetch failed: %s", exc)
                                        api_ok = False
                                    if api_ok and pos_summary is not None:
                                        remaining = int(round(pos_summary.get("net", 0.0)))
                                        if remaining < 0:
                                            remaining = 0
                                        # Broker may lag right after a fill: if it shows no
                                        # activity for this contract yet, fall back to local qty once.
                                        if remaining <= 0 and _attempt == 0 and emrg_pos is not None:
                                            if pos_summary.get("buy_qty", 0.0) == 0.0 and pos_summary.get("sell_qty", 0.0) == 0.0:
                                                remaining = int(emrg_pos.quantity)
                                    else:
                                        # Broker unavailable: fall back to local qty once.
                                        if _attempt == 0 and emrg_pos is not None:
                                            remaining = int(emrg_pos.quantity)
                                    if remaining <= 0:
                                        # Already flat (or unknown with no fallback): stop retrying.
                                        confirmed_flat = (remaining == 0 and api_ok)
                                        break
                                    ok2, fill_px2, oid2 = client.execute_market_order(
                                        contract, side="SELL", quantity=remaining,
                                        tag="EMRG_FLAT", slippage_points=cfg.paper_slippage_points,
                                    )
                                    if ok2:
                                        _p = None
                                        try:
                                            from bot.order_state import parse_partial_info
                                            _p = parse_partial_info(oid2)
                                        except Exception:
                                            _p = None
                                        if _p is not None:
                                            _oid2, _filled2 = _p
                                            if _filled2 > 0 and _filled2 < remaining:
                                                # Partial square-off: keep trying.
                                                if emrg_pos is not None:
                                                    emrg_pos.quantity = max(1, remaining - _filled2)
                                                send_alert("Partial flatten", f"{contract.trading_symbol} flattened {_filled2}/{remaining}.")
                                                time.sleep(1.0)
                                                continue
                                            oid2 = _oid2 if _oid2 else oid2
                                        if emrg_pos is not None:
                                            try:
                                                finalize_exit(emrg_pos, "BROKER_SL_FAILED", fill_px2, oid2, True)
                                            except Exception as exc:
                                                log.warning("Emergency flatten journal failed: %s", exc)
                                        confirmed_flat = True
                                        break
                                    # Unconfirmed: reconcile this exact order.
                                    if isinstance(oid2, str) and oid2.startswith("ORDER_UNKNOWN|"):
                                        oid = oid2.split("|", 2)[1] if oid2.count("|") >= 2 else ""
                                        try:
                                            res, rpx, _ = client.resolve_order(contract, "SELL", remaining, oid, allow_cancel=False)
                                            if res == "FILLED":
                                                if emrg_pos is not None:
                                                    try:
                                                        finalize_exit(emrg_pos, "BROKER_SL_FAILED", rpx if rpx > 0 else fill_px2, oid, True)
                                                    except Exception as exc:
                                                        log.warning("Emergency flatten journal failed: %s", exc)
                                                confirmed_flat = True
                                                break
                                        except Exception as exc:
                                            log.warning("Emergency flatten reconcile failed: %s", exc)
                                    time.sleep(1.0)
                                if not confirmed_flat:
                                    send_alert("Emergency flatten failed", f"{contract.trading_symbol}: position may still be open. Manual intervention required.")
                                    log.critical("Emergency flatten could not confirm flat position for %s.", contract.trading_symbol)
                                emergency_flattened = True
                if emergency_flattened:
                    time.sleep(cfg.poll_seconds)
                    continue
                new_pos = OpenPosition(
                    strategy=strat_name,
                    direction=direction,
                    option_type=contract.option_type,
                    trading_symbol=contract.trading_symbol,
                    security_id=contract.security_id,
                    strike=contract.strike,
                    expiry=contract.expiry.strftime("%Y-%m-%d"),
                    lots=lots,
                    lot_size=contract.lot_size,
                    quantity=qty,
                    entry_option_price=fill_px,
                    entry_underlying=decision.entry_underlying,
                    stop_underlying=decision.stop_underlying,
                    target_underlying=decision.target_underlying,
                    entry_time=now_ist.strftime("%H:%M:%S"),
                    order_id=order_id,
                    sl_order_id=sl_order_id,
                )
                state_mgr.set_open_position(new_pos)
                log.info(
                    "ENTERED %s | %s %s | fill=%.2f qty=%d | spot=%.2f stop=%.2f target=%.2f | order=%s",
                    strat_name,
                    direction,
                    contract.trading_symbol,
                    fill_px,
                    qty,
                    decision.entry_underlying,
                    decision.stop_underlying,
                    decision.target_underlying,
                    order_id,
                )
                send_alert(
                    "Trade entered",
                    f"{strat_name} {direction} {contract.trading_symbol} | fill={fill_px:.2f} qty={qty} | stop={decision.stop_underlying:.2f} target={decision.target_underlying:.2f}",
                )
            else:
                log.error("Entry order failed: %s", order_id)
                now_fail = time.monotonic()
                # Rate-limit alerts and cool down to avoid hammering the API on
                # repeated failures (e.g. insufficient margin in LIVE).
                if now_fail - last_entry_fail_at > 60:
                    last_entry_fail_at = now_fail
                    send_alert("Entry failed", f"{strat_name} {direction}: {order_id}")
                time.sleep(max(cfg.poll_seconds, 30))
                continue

        time.sleep(cfg.poll_seconds)

    # Final safety flatten on Ctrl+C / SIGTERM / UI stop
    rem_pos = state_mgr.get_open_position()
    if rem_pos is not None:
        flatten(rem_pos, "PROCESS_SHUTDOWN", halt_day=True)
    if STOP_FLAG_FILE.exists():
        STOP_FLAG_FILE.unlink()

    # EOD daily summary on Telegram
    totals = _journal_totals_for_date(today_str)
    try:
        summary = (
            f"{today_str} | {'LIVE' if cfg.live_trading else 'PAPER'} | {strat_name} | "
            f"trades={state_mgr.state.trades_completed} | gross=Rs.{totals['gross']:.2f} | "
            f"charges=Rs.{totals['charges']:.2f} | net=Rs.{state_mgr.state.realized_pnl:.2f} | "
            f"halted={state_mgr.state.halted_reason or 'none'}"
        )
        log.info("EOD summary | %s", summary)
        try:
            send_alert("EOD summary", summary)
        except Exception as exc:
            log.warning("EOD alert failed: %s", exc)
    except Exception as exc:
        log.warning("EOD summary failed: %s", exc)

    # Persist paper-session summary for the 20-session framework (PAPER mode only).
    if not cfg.live_trading:
        try:
            _append_paper_session_summary(today_str, strat_name, state_mgr, totals)
        except Exception as exc:
            log.warning("Paper session summary write failed: %s", exc)


if __name__ == "__main__":
    try:
        main()
    except Exception as exc:
        log.exception("Bot stopped with fatal error: %s", exc)
        send_alert("Bot stopped with error", str(exc))
        raise
