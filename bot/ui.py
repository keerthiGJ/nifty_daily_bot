from __future__ import annotations

import base64
import csv
import hmac
import json
import os
import re
import signal
import subprocess
import sys
import threading
import time
from datetime import date as _date, datetime, timedelta
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from zoneinfo import ZoneInfo

import psutil  # type: ignore[reportMissingModuleSource]

from bot.broker_dhan import DhanClient
from bot.config import BotConfig
from bot import log_utils
from bot.holidays import is_holiday_or_unknown

BASE_DIR = Path(__file__).resolve().parent.parent

def _resolve_path(env_key: str, default: str) -> Path:
    raw = (os.getenv(env_key, default) or default).strip() or default
    path = Path(raw)
    return path if path.is_absolute() else (BASE_DIR / path)

import re as _re

STATE_PATH = _resolve_path("STATE_FILE", "bot_state.json")
LOG_PATH = _resolve_path("LOG_FILE", f"logs/bot_{_date.today().isoformat()}.log")
_STATE_TAG = _re.sub(r"[^A-Za-z0-9_-]", "_", STATE_PATH.stem or "bot_state")
LOCK_PATH = BASE_DIR / f"bot_{_STATE_TAG}.lock"
STOP_FLAG = BASE_DIR / f"stop_{_STATE_TAG}.flag"
JOURNAL_PATH = BASE_DIR / "trades_journal.csv"


def _state_paths() -> list[Path]:
    """All bot state files in BASE_DIR (Renko + ORB + ...)."""
    try:
        found = sorted(STATE_PATH.parent.glob("bot_state*.json"))
    except Exception:
        found = []
    # De-dup while preserving order.
    out = []
    seen = set()
    for p in found:
        if p in seen:
            continue
        seen.add(p)
        out.append(p)
    if not out and STATE_PATH.is_file():
        out = [STATE_PATH]
    return out


def _lock_path_for_state(sp: Path) -> Path:
    """Lock file path used by a bot running on the given state file."""
    tag = _re.sub(r"[^A-Za-z0-9_-]", "_", sp.stem or "bot_state")
    return sp.parent / f"bot_{tag}.lock"


def _bot_running(sp: Path) -> bool:
    """True if a bot process holds the lock for this state file."""
    lp = _lock_path_for_state(sp)
    if not lp.is_file():
        return False
    try:
        pid = int(lp.read_text(encoding="utf-8").strip() or "0")
    except Exception:
        return False
    if pid <= 0:
        return False
    try:
        return bool(psutil.pid_exists(pid))
    except Exception:
        return False
HOLIDAY_FILE = BASE_DIR / "data" / "nse_holidays.txt"
IST = ZoneInfo("Asia/Kolkata")
HOST = "127.0.0.1"
PORT = int(os.getenv("UI_PORT", "8000"))
DASHBOARD_TOKEN = (os.getenv("DASHBOARD_TOKEN") or "").strip()
# Optional previous token kept valid during rotation.
DASHBOARD_TOKEN_PREVIOUS = (os.getenv("DASHBOARD_TOKEN_PREVIOUS") or "").strip()

_lock = threading.Lock()
_control_lock = threading.Lock()
_ltp_cache: dict[str, object] = {"key": None, "ltp": 0.0, "ts": 0.0}
_client: DhanClient | None = None


def _get_client() -> DhanClient:
    global _client
    if _client is None:
        cfg = BotConfig.from_env()
        _client = DhanClient(
            cfg.dhan_client_code,
            cfg.dhan_access_token,
            cfg.instrument_master_csv,
            cfg.live_trading,
            nifty_security_id=cfg.nifty_security_id,
        )
    return _client


def _cached_ltp(security_id: int, max_age: float = 3.0) -> float:
    with _lock:
        now = time.time()
        if _ltp_cache["key"] == security_id and now - float(_ltp_cache["ts"]) < max_age:
            return float(_ltp_cache["ltp"])
    ltp = 0.0
    try:
        client = _get_client()
        for attempt in range(2):
            ltp = client.get_ltp("NSE_FNO", security_id)
            if ltp > 0:
                break
            if attempt == 0:
                time.sleep(0.5)
    except Exception:
        ltp = 0.0
    with _lock:
        _ltp_cache.update({"key": security_id, "ltp": ltp, "ts": time.time()})
    return ltp

def _find_bot_process() -> psutil.Process | None:
    candidates = []
    lock_paths = [LOCK_PATH]
    try:
        for sp in _state_paths():
            lp = _lock_path_for_state(sp)
            if lp not in lock_paths:
                lock_paths.append(lp)
    except Exception:
        pass
    for lp in lock_paths:
        try:
            if lp.is_file():
                pid = int(lp.read_text(encoding="utf-8").strip() or "0")
                if pid > 0 and pid not in candidates:
                    candidates.append(pid)
        except Exception:
            pass
    # Fallback: scan all processes (works in interactive shells).
    for pid in candidates:
        try:
            proc = psutil.Process(pid)
            if proc.is_running():
                return proc
        except (psutil.NoSuchProcess, psutil.AccessDenied):
            continue
    main_path = str(BASE_DIR / "bot" / "main.py").lower().replace("/", "\\")
    for proc in psutil.process_iter(["pid", "cmdline"]):
        try:
            cmd = proc.info.get("cmdline") or []
            if not cmd:
                continue
            exe_name = Path(str(cmd[0])).name.lower()
            if "python" not in exe_name:
                continue
            args = [str(c) for c in cmd[1:]]
            # Match `python -m bot.main` or a direct script path `bot/main.py`.
            is_module = any(
                args[i] == "-m" and i + 1 < len(args) and args[i + 1] == "bot.main"
                for i in range(len(args))
            )
            is_script = any(
                Path(a).name.lower() == "main.py" for a in args if not a.startswith("-")
            )
            if not (is_module or is_script):
                continue
            try:
                cwd = Path(proc.cwd()).resolve()
                in_dir = cwd == BASE_DIR or (is_script and cwd == BASE_DIR / "bot")
            except Exception:
                in_dir = main_path in " ".join(str(c) for c in cmd).lower().replace("/", "\\")
            if in_dir:
                return proc
        except Exception:
            continue
    return None


def _tail_log(lines: int = 120) -> list[str]:
    if not LOG_PATH.is_file():
        return []
    try:
        with LOG_PATH.open("r", encoding="utf-8", errors="replace") as fh:
            data = fh.readlines()
        return [ln.rstrip("\n") for ln in data[-lines:]]
    except Exception:
        return []


def _load_trades(limit: int = 500) -> list[dict]:
    """Read closed trades from the journal CSV. Never raise into the UI."""
    rows: list[dict] = []
    try:
        with log_utils.file_lock(JOURNAL_PATH):
            if not JOURNAL_PATH.is_file():
                return []
            with JOURNAL_PATH.open("r", newline="", encoding="utf-8") as fh:
                reader = csv.DictReader(fh)
                for raw in reader:
                    trade: dict = {
                        "exit_time": str(raw.get("exit_time") or ""),
                        "session_date": str(raw.get("session_date") or ""),
                        "strategy": str(raw.get("strategy") or ""),
                        "direction": str(raw.get("direction") or ""),
                        "trading_symbol": str(raw.get("trading_symbol") or ""),
                        "entry_time": str(raw.get("entry_time") or ""),
                        "exit_reason": str(raw.get("exit_reason") or ""),
                    }
                    for key in ("quantity", "entry_option_price", "exit_option_price", "pnl", "gross_pnl", "charges"):
                        try:
                            trade[key] = float(raw.get(key) or 0)
                        except (TypeError, ValueError):
                            trade[key] = 0.0
                    trade["quantity"] = int(trade["quantity"])
                    if not trade["session_date"] and len(trade["exit_time"]) >= 10:
                        trade["session_date"] = trade["exit_time"][:10]
                    rows.append(trade)
    except Exception:
        return []
    return rows[-limit:] if limit > 0 else rows


def _equity_curve(trades: list[dict], max_points: int = 30) -> list[dict]:
    daily: dict[str, float] = {}
    for t in trades:
        day = t.get("session_date") or ""
        if not day:
            continue
        daily[day] = daily.get(day, 0.0) + float(t.get("pnl") or 0.0)
    curve: list[dict] = []
    running = 0.0
    for day in sorted(daily):
        running = round(running + daily[day], 2)
        curve.append({"date": day, "pnl": round(daily[day], 2), "cumulative": running})
    return curve[-max_points:] if max_points > 0 else curve


def _token_expiry(token: str) -> str | None:
    """Read the exp claim from the Dhan JWT (no signature check). Returns IST string or None."""
    try:
        parts = (token or "").split(".")
        if len(parts) < 2:
            return None
        payload = parts[1] + "=" * (-len(parts[1]) % 4)
        data = json.loads(base64.urlsafe_b64decode(payload))
        exp = int(data.get("exp") or 0)
        if exp <= 0:
            return None
        return datetime.fromtimestamp(exp, IST).strftime("%Y-%m-%d %H:%M")
    except Exception:
        return None


def _is_holiday(day: str) -> bool:
    # Fail closed, same as watchdog/main: unknown calendar = blocked.
    return is_holiday_or_unknown(day, HOLIDAY_FILE)


def _next_run(now: datetime, hour: int, minute: int, horizon_days: int = 15) -> str | None:
    for offset in range(horizon_days):
        day = (now + timedelta(days=offset)).date()
        if day.weekday() >= 5 or _is_holiday(day.isoformat()):
            continue
        candidate = datetime(day.year, day.month, day.day, hour, minute, tzinfo=IST)
        if candidate > now:
            return candidate.strftime("%Y-%m-%d %H:%M")
    return None


def _status() -> dict:
    state: dict = {}
    if STATE_PATH.is_file():
        try:
            state = json.loads(STATE_PATH.read_text(encoding="utf-8"))
        except Exception:
            state = {}

    position = state.get("open_position") if isinstance(state, dict) else None
    if position is not None and not isinstance(position, dict):
        position = None
    ltp = 0.0
    unrealized = None
    unrealized_pct = None
    if position:
        try:
            security_id = int(position.get("security_id", 0) or 0)
            entry = float(position.get("entry_option_price", 0) or 0)
            qty = int(position.get("quantity", 0) or 0)
        except (TypeError, ValueError):
            security_id, entry, qty = 0, 0.0, 0
        ltp = _cached_ltp(security_id) if security_id > 0 else 0.0
        if ltp > 0 and entry > 0:
            unrealized = round((ltp - entry) * qty, 2)
            unrealized_pct = round((ltp - entry) / entry * 100.0, 2)

    # Aggregate realized PnL across all bot state files (Renko + ORB + ...).
    bots = []
    all_realized = 0.0
    all_trades = 0
    all_unrealized = 0.0
    has_unrealized = False
    for sp in _state_paths():
        try:
            s = json.loads(sp.read_text(encoding="utf-8"))
        except Exception:
            s = {}
        if not isinstance(s, dict):
            s = {}
        rp = float(s.get("realized_pnl") or 0)
        tc = int(s.get("trades_completed") or 0)
        all_realized += rp
        all_trades += tc
        pos = s.get("open_position")
        if not isinstance(pos, dict):
            pos = None
        bot_unreal = None
        bot_ltp = 0.0
        if pos:
            try:
                sid = int(pos.get("security_id", 0) or 0)
                en = float(pos.get("entry_option_price", 0) or 0)
                q = int(pos.get("quantity", 0) or 0)
            except (TypeError, ValueError):
                sid, en, q = 0, 0.0, 0
            try:
                bot_ltp = _cached_ltp(sid) if sid > 0 else 0.0
            except Exception:
                bot_ltp = 0.0
            if bot_ltp > 0 and en > 0:
                bot_unreal = round((bot_ltp - en) * q, 2)
                all_unrealized += bot_unreal
                has_unrealized = True
        bots.append({
            "name": sp.stem,
            "state_file": sp.name,
            "realized_pnl": round(rp, 2),
            "trades_completed": tc,
            "halted_reason": s.get("halted_reason") or "",
            "session_date": s.get("session_date") or "",
            "has_position": pos is not None,
            "running": _bot_running(sp),
            "open_position": pos,
            "ltp": bot_ltp,
            "unrealized_pnl": bot_unreal,
        })
    # If the primary (Renko) state has no open position but another bot (e.g. ORB)
    # does, surface that position in the Open Position card.
    if position is None:
        for b in bots:
            if b.get("has_position") and isinstance(b.get("open_position"), dict):
                position = b["open_position"]
                ltp = b.get("ltp") or 0.0
                unrealized = b.get("unrealized_pnl")
                try:
                    entry = float(position.get("entry_option_price", 0) or 0)
                    ltpv = float(ltp or 0)
                    if ltpv > 0 and entry > 0:
                        unrealized_pct = round((ltpv - entry) / entry * 100.0, 2)
                except (TypeError, ValueError):
                    unrealized_pct = None
                break

    proc = _find_bot_process()
    mode = "?"
    square_off = "-"
    token_expiry = None
    live_allowed = False
    try:
        cfg = BotConfig.from_env()
        live_allowed = bool(cfg.live_trading)
        mode = "LIVE" if cfg.live_trading else "PAPER"
        square_off = cfg.square_off_time.strftime("%H:%M")
        token_expiry = _token_expiry(cfg.dhan_access_token)
    except Exception:
        pass
    # Prefer the mode logged by the latest running bot start.
    for line in reversed(_tail_log(400)):
        match = re.search(r"Bot started \|.*Mode=(PAPER|LIVE)", line)
        if match:
            mode = match.group(1)
            break

    now = datetime.now(IST)
    today = now.strftime("%Y-%m-%d")
    trades = _load_trades()
    trades_today = [t for t in trades if t.get("session_date") == today]
    today_net = round(sum(float(t.get("pnl") or 0) for t in trades_today), 2)
    # History: per-session summary excluding today.
    history_daily: dict[str, dict] = {}
    for t in trades:
        day = t.get("session_date") or ""
        if not day or day == today:
            continue
        d = history_daily.setdefault(day, {"date": day, "trades": 0, "net": 0.0})
        d["trades"] += 1
        d["net"] = round(d["net"] + float(t.get("pnl") or 0), 2)
    history_summary = sorted(history_daily.values(), key=lambda x: x["date"])
    history_net = round(sum(d["net"] for d in history_summary), 2)

    strategy_mode = os.getenv("STRATEGY_MODE", "RENKO_BB").strip().upper() or "RENKO_BB"
    for line in reversed(_tail_log(400)):
        if "Bot started" in line:
            match = re.search(r"Strategy=([A-Za-z_]+)", line)
            if match:
                strategy_mode = match.group(1).strip().upper()
                break
    return {
        "strategy_mode": strategy_mode,
        "now": now.strftime("%Y-%m-%d %H:%M:%S"),
        "weekday": now.strftime("%A"),
        "running": proc is not None,
        "pid": proc.pid if proc else None,
        "mode": mode,
        "live_allowed": live_allowed,
        "square_off": square_off,
        "state": state,
        "bots": bots,
        "all_realized_pnl": round(all_realized, 2),
        "all_trades_completed": all_trades,
        "all_unrealized_pnl": (round(all_unrealized, 2) if has_unrealized else None),
        "position": position,
        "ltp": ltp,
        "unrealized_pnl": unrealized,
        "unrealized_pct": unrealized_pct,
        "log": _tail_log(),
        "trades_today": trades_today,
        "today_net": today_net,
        "history_summary": history_summary,
        "history_net": history_net,
        "equity_curve": _equity_curve(trades),
        "token_expiry": token_expiry,
        "is_holiday": _is_holiday(today),
        "next_preopen": _next_run(now, 9, 0),
        "next_watchdog": _next_run(now, 9, 10),
    }


def _start_bot(mode: str) -> tuple[bool, str]:
    with _control_lock:
        if _find_bot_process() is not None:
            return False, "Bot already running."
        want_live = mode.lower() == "live"
        if want_live:
            try:
                live_allowed = bool(BotConfig.from_env().live_trading)
            except Exception:
                live_allowed = False
            if not live_allowed:
                return False, ("LIVE start refused: the live-trading gate is not fully armed. "
                               "It needs LIVE_TRADING=true AND LIVE_TRADING_CONFIRM=I_UNDERSTAND_REAL_MONEY "
                               "AND today's live_trading_enabled.flag confirmation file (see .env.example).")
        if STOP_FLAG.exists():
            STOP_FLAG.unlink()
        env = os.environ.copy()
        env["LIVE_TRADING"] = "true" if want_live else "false"
        flags = getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0)
        try:
            with LOG_PATH.open("a", encoding="utf-8") as log_fh:
                proc = subprocess.Popen(
                    [sys.executable, "-m", "bot.main"],
                    cwd=str(BASE_DIR),
                    env=env,
                    stdin=subprocess.DEVNULL,
                    stdout=log_fh,
                    stderr=subprocess.STDOUT,
                    creationflags=flags,
                    close_fds=True,
                )
        except Exception as exc:
            return False, f"Bot start failed: {exc}"
        time.sleep(0.5)
        if proc.poll() is not None:
            return False, "Bot exited immediately. Check bot.log."
        return True, f"Bot started in {mode.upper()} mode."


def _stop_bot() -> tuple[bool, str]:
    with _control_lock:
        proc = _find_bot_process()
        if proc is None:
            return False, "Bot is not running."
        # Ask the bot to stop gracefully so it can flatten any open position.
        # Write the stop flag for every state file so multi-bot setups all see it.
        stop_flags = [STOP_FLAG]
        try:
            for sp in _state_paths():
                tag = _re.sub(r"[^A-Za-z0-9_-]", "_", sp.stem or "bot_state")
                fp = sp.parent / f"stop_{tag}.flag"
                if fp not in stop_flags:
                    stop_flags.append(fp)
        except Exception:
            pass
        for fp in stop_flags:
            try:
                fp.write_text(datetime.now(IST).isoformat(), encoding="utf-8")
            except Exception:
                pass
        try:
            try:
                proc.wait(timeout=20)
                return True, "Bot stopped."
            except Exception:
                pass
            try:
                proc.send_signal(signal.CTRL_BREAK_EVENT)
            except Exception:
                pass
            try:
                proc.wait(timeout=8)
                return True, "Bot stopped."
            except Exception:
                pass
            try:
                proc.terminate()
                proc.wait(timeout=5)
                return True, "Bot force-stopped (could not stop gracefully)."
            except Exception as exc:
                return False, f"Could not stop bot: {exc}"
        finally:
            for fp in stop_flags:
                try:
                    if fp.exists():
                        fp.unlink()
                except Exception:
                    pass


HTML_PAGE = """<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>NIFTY Daily Bot</title>
<style>
  :root { --bg:#0f172a; --card:#1e293b; --muted:#94a3b8; --text:#e2e8f0; --green:#22c55e; --red:#ef4444; --amber:#f59e0b; --border:#334155; }
  * { box-sizing:border-box; }
  body { margin:0; font-family:system-ui,Segoe UI,Arial,sans-serif; background:var(--bg); color:var(--text); padding:20px; }
  h1 { font-size:20px; margin:0 0 4px; }
  .sub { color:var(--muted); font-size:13px; }
  .top { display:flex; flex-wrap:wrap; gap:12px; align-items:center; justify-content:space-between; margin-bottom:18px; }
  .badge { padding:4px 10px; border-radius:999px; font-size:12px; font-weight:600; }
  .badge.run { background:rgba(34,197,94,.15); color:var(--green); }
  .badge.stop { background:rgba(239,68,68,.15); color:var(--red); }
  .badge.mode { background:rgba(148,163,184,.15); color:var(--text); }
  .grid { display:grid; grid-template-columns:repeat(auto-fit,minmax(220px,1fr)); gap:14px; margin-bottom:18px; }
  .card { background:var(--card); border:1px solid var(--border); border-radius:12px; padding:16px; }
  .card h3 { margin:0 0 10px; font-size:13px; color:var(--muted); font-weight:600; text-transform:uppercase; letter-spacing:.04em; }
  .big { font-size:26px; font-weight:700; }
  .pos { color:var(--green); } .neg { color:var(--red); }
  .row { display:flex; justify-content:space-between; padding:4px 0; font-size:14px; }
  .row span:first-child { color:var(--muted); }
  button { border:0; border-radius:8px; padding:8px 14px; font-size:14px; font-weight:600; cursor:pointer; margin-left:8px; }
  button.start { background:var(--green); color:#052e16; }
  button.stop { background:var(--red); color:#fff; }
  button:disabled { opacity:.5; cursor:not-allowed; }
  select { background:var(--card); color:var(--text); border:1px solid var(--border); border-radius:8px; padding:8px; }
  .log { background:#020617; border:1px solid var(--border); border-radius:12px; padding:12px; height:360px; overflow:auto; font-family:Consolas,monospace; font-size:12px; line-height:1.5; white-space:pre-wrap; }
  .log .err { color:#f87171; } .log .warn { color:#fbbf24; } .log .info { color:#cbd5e1; }
  .msg { font-size:13px; color:var(--muted); margin-top:8px; }
  .controls { display:flex; align-items:center; gap:8px; flex-wrap:wrap; }
  .banner { display:none; margin-bottom:14px; padding:12px 16px; border-radius:12px; border:1px solid rgba(239,68,68,.5); background:rgba(239,68,68,.12); color:#fecaca; font-size:14px; font-weight:600; }
  .section { margin-bottom:18px; }
  table.trades { width:100%; border-collapse:collapse; font-size:13px; }
  table.trades th { text-align:left; color:var(--muted); font-weight:600; padding:6px 8px; border-bottom:1px solid var(--border); white-space:nowrap; }
  table.trades td { padding:7px 8px; border-bottom:1px solid rgba(51,65,85,.6); white-space:nowrap; }
  table.trades th.num, table.trades td.num { text-align:right; }
  .table-wrap { overflow-x:auto; }
  .empty { color:var(--muted); font-size:13px; padding:6px 0; }
  .chart { width:100%; height:auto; max-height:220px; display:block; }
  .filters { display:flex; gap:8px; align-items:center; flex-wrap:wrap; }
  .filters input { background:var(--card); color:var(--text); border:1px solid var(--border); border-radius:8px; padding:8px 10px; font-size:13px; min-width:180px; flex:1; }
  .chip { background:var(--card); color:var(--muted); border:1px solid var(--border); border-radius:999px; padding:6px 12px; font-size:12px; font-weight:600; cursor:pointer; margin-left:0; }
  .chip.active { background:rgba(148,163,184,.2); color:var(--text); border-color:var(--muted); }
  .log-head { display:flex; justify-content:space-between; align-items:center; flex-wrap:wrap; gap:8px; margin-bottom:10px; }
  .log-head h3 { margin:0; }
</style>
</head>
<body>
<div class="top">
  <div>
    <h1>NIFTY Daily Bot</h1>
    <div class="sub" id="clock">-</div>
  </div>
  <div class="controls">
    <span class="badge mode" id="mode">MODE -</span>
    <span class="badge mode" id="strategyMode">STRATEGY -</span>
    <span class="badge stop" id="run">-</span>
    <select id="startMode">
      <option value="paper">PAPER</option>
      <option value="live">LIVE</option>
    </select>
    <button class="start" id="btnStart">Start</button>
    <button class="stop" id="btnStop">Stop</button>
  </div>
</div>
<div id="msg" class="msg"></div>
<div id="haltBanner" class="banner"></div>

<div class="grid">
  <div class="card">
    <h3>Open Position</h3>
    <div id="posBox">-</div>
  </div>
  <div class="card">
    <h3>Today's PnL</h3>
    <div class="big" id="pnl">-</div>
    <div class="sub" id="pnlSub"></div>
  </div>
  <div class="card">
    <h3>Session</h3>
    <div class="row"><span>Date</span><span id="sDate">-</span></div>
    <div class="row"><span>Trades completed</span><span id="sTrades">-</span></div>
    <div class="row"><span>Realized PnL</span><span id="sRealized">-</span></div>
    <div class="row"><span>Square-off</span><span id="sSquare">-</span></div>
    <div class="row"><span>Halted reason</span><span id="sHalted">-</span></div>
  </div>
  <div class="card">
    <h3>All Bots</h3>
    <div id="botsBox"><div class="empty">No bot state found.</div></div>
  </div>
  <div class="card">
    <h3>Schedule &amp; Token</h3>
    <div class="row"><span>Token expiry</span><span id="sToken">-</span></div>
    <div class="row"><span>Holiday today</span><span id="sHoliday">-</span></div>
    <div class="row"><span>Next preopen</span><span id="sNextPreopen">-</span></div>
    <div class="row"><span>Next watchdog</span><span id="sNextWatchdog">-</span></div>
  </div>
</div>

<div class="card section">
  <h3>Today's Trades</h3>
  <div id="tradesBox"><div class="empty">No closed trades today.</div></div>
</div>

<div class="card section">
  <h3>History (Past Sessions)</h3>
  <div id="historyBox"><div class="empty">No past sessions.</div></div>
</div>

<div class="card section">
  <h3>Equity Curve</h3>
  <div id="equityBox"><div class="empty">No closed trades yet.</div></div>
</div>

<div class="card section">
  <div class="log-head">
    <h3>Bot Log (last 120 lines)</h3>
    <div class="filters">
      <input id="logSearch" type="search" placeholder="Search log...">
      <button class="chip active" data-level="all">All</button>
      <button class="chip" data-level="errors">Errors</button>
      <button class="chip" data-level="warnings">Warnings</button>
    </div>
  </div>
  <div class="log" id="log"></div>
</div>

<script>
function fmt(n){ return Number(n).toLocaleString('en-IN',{minimumFractionDigits:2, maximumFractionDigits:2}); }
function cls(n){ return n>=0 ? 'pos' : 'neg'; }
function esc(s){ return String(s).replace(/[&<>]/g, c => ({'&':'&amp;','<':'&lt;','>':'&gt;'}[c])); }
let lastLog = [];
let logLevel = 'all';
let lastTradesKey = '';
let lastEquityKey = '';
let lastHistoryKey = '';
let lastLogKey = '';

function renderTrades(trades){
  const box = document.getElementById('tradesBox');
  if(!trades || !trades.length){ box.innerHTML = '<div class="empty">No closed trades today.</div>'; return; }
  let html = '<div class="table-wrap"><table class="trades"><thead><tr><th>Exit time</th><th>Strategy</th><th>Side</th><th>Symbol</th><th class="num">Qty</th><th class="num">Entry</th><th class="num">Exit</th><th class="num">Charges</th><th class="num">Net PnL</th><th>Reason</th></tr></thead><tbody>';
  for(const t of trades){
    const pnl = Number(t.pnl || 0);
    html += '<tr><td>' + esc(String(t.exit_time || '').slice(11)) + '</td><td>' + esc(t.strategy) + '</td><td>' + esc(t.direction) + '</td><td>' + esc(t.trading_symbol) + '</td><td class="num">' + (t.quantity ?? 0) + '</td><td class="num">' + fmt(t.entry_option_price || 0) + '</td><td class="num">' + fmt(t.exit_option_price || 0) + '</td><td class="num">' + fmt(t.charges || 0) + '</td><td class="num ' + cls(pnl) + '">' + (pnl >= 0 ? '+' : '-') + 'Rs. ' + fmt(Math.abs(pnl)) + '</td><td>' + esc(t.exit_reason) + '</td></tr>';
  }
  box.innerHTML = html + '</tbody></table></div>';
}

function renderHistory(rows){
  const box = document.getElementById('historyBox');
  if(!rows || !rows.length){ box.innerHTML = '<div class="empty">No past sessions.</div>'; return; }
  let total = 0;
  let html = '<div class="table-wrap"><table class="trades"><thead><tr><th>Date</th><th class="num">Trades</th><th class="num">Net PnL</th></tr></thead><tbody>';
  for(const r of rows){
    const net = Number(r.net || 0);
    total += net;
    html += '<tr><td>' + esc(r.date) + '</td><td class="num">' + (r.trades ?? 0) + '</td><td class="num ' + cls(net) + '">' + (net >= 0 ? '+' : '-') + 'Rs. ' + fmt(Math.abs(net)) + '</td></tr>';
  }
  html += '<tr><td><b>Total</b></td><td class="num"><b>' + rows.reduce((a,r)=>a+(r.trades||0),0) + '</b></td><td class="num ' + cls(total) + '"><b>' + (total >= 0 ? '+' : '-') + 'Rs. ' + fmt(Math.abs(total)) + '</b></td></tr>';
  box.innerHTML = html + '</tbody></table></div>';
}

function renderBots(bots){
  const box = document.getElementById('botsBox');
  if(!bots || !bots.length){ box.innerHTML = '<div class="empty">No bot state found.</div>'; return; }
  let html = '<div class="table-wrap"><table class="trades"><thead><tr><th>Bot</th><th>Status</th><th class="num">Trades</th><th class="num">Realized</th><th class="num">Unrealized</th><th>Open pos</th><th>Halted</th></tr></thead><tbody>';
  for(const b of bots){
    const rp = Number(b.realized_pnl || 0);
    const up = (b.unrealized_pnl === null || b.unrealized_pnl === undefined) ? null : Number(b.unrealized_pnl);
    const st = b.running ? 'Running' : 'Stopped';
    html += '<tr><td>' + esc(b.name) + '</td><td class="' + (b.running ? 'pos' : 'neg') + '">' + st + '</td><td class="num">' + (b.trades_completed ?? 0) + '</td><td class="num ' + cls(rp) + '">' + (rp>=0?'+':'-') + 'Rs. ' + fmt(Math.abs(rp)) + '</td><td class="num ' + (up===null?'':cls(up)) + '">' + (up===null?'-':((up>=0?'+':'-') + 'Rs. ' + fmt(Math.abs(up)))) + '</td><td>' + (b.has_position ? esc((b.open_position||{}).trading_symbol || 'yes') : '-') + '</td><td>' + esc(b.halted_reason || '-') + '</td></tr>';
  }
  const totR = bots.reduce((a,b)=>a+Number(b.realized_pnl||0),0);
  const totU = bots.reduce((a,b)=>a+Number(b.unrealized_pnl||0),0);
  html += '<tr><td><b>Total</b></td><td></td><td class="num"><b>' + bots.reduce((a,b)=>a+(b.trades_completed||0),0) + '</b></td><td class="num ' + cls(totR) + '"><b>' + (totR>=0?'+':'-') + 'Rs. ' + fmt(Math.abs(totR)) + '</b></td><td class="num ' + cls(totU) + '"><b>' + (totU>=0?'+':'-') + 'Rs. ' + fmt(Math.abs(totU)) + '</b></td><td></td><td></td></tr>';
  box.innerHTML = html + '</tbody></table></div>';
}

function renderEquity(curve){
  const box = document.getElementById('equityBox');
  if(!curve || !curve.length){ box.innerHTML = '<div class="empty">No closed trades yet.</div>'; return; }
  const W = 600, H = 190, padL = 58, padR = 18, padT = 16, padB = 30;
  const vals = curve.map(p => Number(p.cumulative || 0));
  let min = Math.min(0, ...vals), max = Math.max(0, ...vals);
  if(max === min){ max += 1; min -= 1; }
  const x = i => curve.length === 1 ? (padL + (W - padR)) / 2 : padL + i * (W - padL - padR) / (curve.length - 1);
  const y = v => padT + (max - v) * (H - padT - padB) / (max - min);
  const zeroY = y(0);
  const last = curve[curve.length - 1];
  const total = Number(last.cumulative || 0);
  const color = total >= 0 ? '#22c55e' : '#ef4444';
  let svg = '<svg class="chart" viewBox="0 0 ' + W + ' ' + H + '" preserveAspectRatio="xMidYMid meet" role="img" aria-label="Equity curve">';
  svg += '<line x1="' + padL + '" y1="' + zeroY + '" x2="' + (W - padR) + '" y2="' + zeroY + '" stroke="#334155" stroke-width="1" stroke-dasharray="4 4"/>';
  svg += '<line x1="' + padL + '" y1="' + padT + '" x2="' + padL + '" y2="' + (H - padB) + '" stroke="#334155" stroke-width="1"/>';
  if(curve.length > 1){
    const pts = vals.map((v, i) => x(i) + ',' + y(v)).join(' ');
    svg += '<polyline fill="none" stroke="' + color + '" stroke-width="2.5" stroke-linejoin="round" stroke-linecap="round" points="' + pts + '"/>';
  }
  curve.forEach((p, i) => {
    const v = Number(p.cumulative || 0);
    svg += '<circle cx="' + x(i) + '" cy="' + y(v) + '" r="3.5" fill="' + color + '"><title>' + esc(p.date) + ' | day ' + fmt(p.pnl || 0) + ' | total ' + fmt(v) + '</title></circle>';
  });
  svg += '<text x="' + (padL - 8) + '" y="' + (padT + 4) + '" fill="#94a3b8" font-size="11" text-anchor="end">' + fmt(max) + '</text>';
  svg += '<text x="' + (padL - 8) + '" y="' + (zeroY + 4) + '" fill="#94a3b8" font-size="11" text-anchor="end">0</text>';
  svg += '<text x="' + (padL - 8) + '" y="' + (H - padB + 4) + '" fill="#94a3b8" font-size="11" text-anchor="end">' + fmt(min) + '</text>';
  svg += '<text x="' + padL + '" y="' + (H - 8) + '" fill="#94a3b8" font-size="11">' + esc(String(curve[0].date || '').slice(5)) + '</text>';
  if(curve.length > 1){
    svg += '<text x="' + (W - padR) + '" y="' + (H - 8) + '" fill="#94a3b8" font-size="11" text-anchor="end">' + esc(String(last.date || '').slice(5)) + '</text>';
  }
  svg += '</svg>';
  box.innerHTML = '<div class="sub" style="margin-bottom:8px">Cumulative net PnL (' + curve.length + ' session' + (curve.length === 1 ? '' : 's') + ') | last: <span class="' + cls(total) + '">' + (total >= 0 ? '+' : '-') + 'Rs. ' + fmt(Math.abs(total)) + '</span></div>' + svg;
}

function renderLog(){
  const logEl = document.getElementById('log');
  const q = (document.getElementById('logSearch').value || '').trim().toLowerCase();
  const lines = lastLog.filter(line => {
    if(q && !line.toLowerCase().includes(q)) return false;
    if(logLevel === 'errors') return line.includes('| ERROR |');
    if(logLevel === 'warnings') return line.includes('| WARNING |');
    return true;
  });
  logEl.innerHTML = lines.length ? lines.map(line => {
    let c = 'info';
    if(line.includes('| ERROR |')) c = 'err';
    else if(line.includes('| WARNING |')) c = 'warn';
    return '<span class="' + c + '">' + esc(line) + '</span>';
  }).join('\\n') : '<span class="info">No matching log lines.</span>';
  logEl.scrollTop = logEl.scrollHeight;
}

async function refresh(){
  try {
    const token = sessionStorage.getItem('dash_token') || '';
  const r = await fetch('/api/status', {headers: token ? {'X-Dashboard-Token': token} : {}});
    const d = await r.json();
    document.getElementById('clock').textContent = d.now + ' IST (' + d.weekday + ')';
    document.getElementById('mode').textContent = 'MODE ' + d.mode;
    document.getElementById('strategyMode').textContent = 'STRATEGY ' + (d.strategy_mode || '-');
    const runEl = document.getElementById('run');
    runEl.textContent = d.running ? ('RUNNING' + (d.pid ? ' PID ' + d.pid : '')) : 'STOPPED';
    runEl.className = 'badge ' + (d.running ? 'run' : 'stop');
    document.getElementById('btnStart').disabled = d.running;
    document.getElementById('btnStop').disabled = !d.running;
    const modeSel = document.getElementById('startMode');
    const liveOpt = modeSel.querySelector('option[value="live"]');
    if(liveOpt){
      liveOpt.disabled = !d.live_allowed;
      liveOpt.textContent = d.live_allowed ? 'LIVE' : 'LIVE (arm the 3-factor live gate first)';
    }
    if(!d.live_allowed && modeSel.value === 'live') modeSel.value = 'paper';
    modeSel.title = d.live_allowed ? '' : 'LIVE is locked until the 3-factor live gate is armed (see .env.example).';

    const p = d.position;
    const posBox = document.getElementById('posBox');
    if (p) {
      posBox.innerHTML =
        '<div class="row"><span>Symbol</span><span>' + esc(p.trading_symbol) + '</span></div>' +
        '<div class="row"><span>Side</span><span>' + esc(p.direction) + '</span></div>' +
        '<div class="row"><span>Quantity</span><span>' + p.quantity + '</span></div>' +
        '<div class="row"><span>Entry price</span><span>Rs. ' + fmt(p.entry_option_price) + '</span></div>' +
        '<div class="row"><span>Entry time</span><span>' + esc(p.entry_time) + '</span></div>' +
        '<div class="row"><span>Spot stop</span><span>' + fmt(p.stop_underlying) + '</span></div>' +
        '<div class="row"><span>Spot target</span><span>' + fmt(p.target_underlying) + '</span></div>';
    } else {
      posBox.innerHTML = '<div class="sub">No open position.</div>';
    }

    const pnlEl = document.getElementById('pnl');
    const realizedTotal = Number((d.all_realized_pnl !== undefined && d.all_realized_pnl !== null) ? d.all_realized_pnl : (d.state.realized_pnl || 0));
    pnlEl.textContent = (realizedTotal >= 0 ? '+Rs. ' : '-Rs. ') + fmt(Math.abs(realizedTotal));
    pnlEl.className = 'big ' + cls(realizedTotal);
    if (p && d.unrealized_pnl !== null && d.unrealized_pnl !== undefined) {
      document.getElementById('pnlSub').textContent = 'Realized (all bots) | Live unrealized: ' + (d.unrealized_pnl >= 0 ? '+' : '-') + 'Rs. ' + fmt(Math.abs(d.unrealized_pnl)) + ' | LTP Rs. ' + fmt(d.ltp);
    } else if (p) {
      document.getElementById('pnlSub').textContent = 'Realized (all bots) | LTP n/a, retrying.';
    } else {
      document.getElementById('pnlSub').textContent = 'Realized PnL (all bots)';
    }

    document.getElementById('sDate').textContent = d.state.session_date || '-';
    const totalTrades = (d.all_trades_completed !== undefined && d.all_trades_completed !== null) ? d.all_trades_completed : (d.state.trades_completed ?? 0);
    document.getElementById('sTrades').textContent = totalTrades;
    const rp2 = Number((d.all_realized_pnl !== undefined && d.all_realized_pnl !== null) ? d.all_realized_pnl : (d.state.realized_pnl || 0));
    document.getElementById('sRealized').textContent = (rp2>=0?'+Rs. ':'-Rs. ') + fmt(Math.abs(rp2));
    document.getElementById('sSquare').textContent = d.square_off;
    const halted = (d.bots || []).map(b => b.halted_reason).filter(Boolean);
    document.getElementById('sHalted').textContent = halted.length ? halted.join(', ') : (d.state.halted_reason || '-');

    const haltEl = document.getElementById('haltBanner');
    if(d.state.halted_reason){
      haltEl.textContent = 'TRADING HALTED: ' + d.state.halted_reason + ' - no more trades today.';
      haltEl.style.display = 'block';
    } else {
      haltEl.style.display = 'none';
    }

    document.getElementById('sToken').textContent = d.token_expiry || '-';
    document.getElementById('sHoliday').textContent = d.is_holiday ? 'Yes (market closed)' : 'No';
    document.getElementById('sNextPreopen').textContent = d.next_preopen || '-';
    document.getElementById('sNextWatchdog').textContent = d.next_watchdog || '-';

    const tradesKey = JSON.stringify(d.trades_today || []);
    if(tradesKey !== lastTradesKey){ lastTradesKey = tradesKey; renderTrades(d.trades_today); }
    const equityKey = JSON.stringify(d.equity_curve || []);
    if(equityKey !== lastEquityKey){ lastEquityKey = equityKey; renderEquity(d.equity_curve); }
    const historyKey = JSON.stringify(d.history_summary || []);
    if(historyKey !== lastHistoryKey){ lastHistoryKey = historyKey; renderHistory(d.history_summary); }
    renderBots(d.bots || []);
    const logKey = JSON.stringify(d.log || []);
    if(logKey !== lastLogKey){ lastLogKey = logKey; lastLog = d.log || []; renderLog(); }
  } catch (e) {
    document.getElementById('msg').textContent = 'UI connection failed: ' + e;
  }
}

async function control(action){
  const msg = document.getElementById('msg');
  const mode = document.getElementById('startMode').value;
  if (action === 'stop' && !confirm('Stop the bot?')) return;
  if (action === 'start' && mode === 'live') {
    const typed = prompt('LIVE mode will place REAL money orders. Type LIVE to confirm.');
    if (typed !== 'LIVE') { msg.textContent = 'LIVE start cancelled.'; return; }
  }
  msg.textContent = 'Please wait...';
  const token = sessionStorage.getItem('dash_token') || '';
  const url = '/api/' + action + '?mode=' + encodeURIComponent(mode);  // token in header only, never URL
  try {
    let r = await fetch(url, {method:'POST', headers: token ? {'X-Dashboard-Token': token} : {}});
    if (r.status === 401) {
      const entered = prompt('Dashboard token required:');
      if (entered) {
        sessionStorage.setItem('dash_token', entered);
        const t2 = entered;
        const url2 = '/api/' + action + '?mode=' + encodeURIComponent(mode);
        r = await fetch(url2, {method:'POST', headers: {'X-Dashboard-Token': t2}});
      }
    }
    const d = await r.json();
    msg.textContent = d.message;
  } catch (e) {
    msg.textContent = 'Failed: ' + e;
  }
  refresh();
}

document.getElementById('btnStart').onclick = () => control('start');
document.getElementById('btnStop').onclick = () => control('stop');
document.querySelectorAll('.chip[data-level]').forEach(btn => {
  btn.onclick = () => {
    logLevel = btn.dataset.level;
    document.querySelectorAll('.chip[data-level]').forEach(b => b.classList.toggle('active', b === btn));
    renderLog();
  };
});
document.getElementById('logSearch').addEventListener('input', renderLog);
refresh();
setInterval(refresh, 3000);
</script>
</body>
</html>
"""


class Handler(BaseHTTPRequestHandler):
    def log_message(self, fmt: str, *args) -> None:
        pass

    def _send(self, code: int, body: bytes, content_type: str) -> None:
        self.send_response(code)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("X-Frame-Options", "DENY")
        self.send_header("Referrer-Policy", "no-referrer")
        self.send_header(
            "Content-Security-Policy",
            "default-src 'self'; script-src 'self' 'unsafe-inline'; "
            "style-src 'self' 'unsafe-inline'; frame-ancestors 'none'",
        )
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self) -> None:
        path = self.path.split("?", 1)[0]
        if path in ("/", "/index.html"):
            self._send(200, HTML_PAGE.encode("utf-8"), "text/html; charset=utf-8")
        elif path == "/api/status":
            if not self._auth_ok():
                self._send(401, b"Unauthorized", "text/plain")
                return
            body = json.dumps(_status()).encode("utf-8")
            self._send(200, body, "application/json")
        else:
            self._send(404, b"Not found", "text/plain")

    def _origin_allowed(self) -> bool:
        origin = (self.headers.get("Origin") or "").strip()
        if not origin:
            # No Origin header (CLI / same-origin simple request): allow.
            return True
        allowed = {
            f"http://127.0.0.1:{PORT}",
            f"http://localhost:{PORT}",
            f"https://127.0.0.1:{PORT}",
            f"https://localhost:{PORT}",
        }
        return origin in allowed

    def _request_token(self) -> str:
        return (self.headers.get("X-Dashboard-Token") or "").strip()

    def _auth_ok(self) -> bool:
        if not DASHBOARD_TOKEN:
            # Fail closed: missing token means no access.
            return False
        supplied = self._request_token()
        if hmac.compare_digest(supplied, DASHBOARD_TOKEN):
            return True
        if DASHBOARD_TOKEN_PREVIOUS and hmac.compare_digest(supplied, DASHBOARD_TOKEN_PREVIOUS):
            return True
        return False

    def do_POST(self) -> None:
        from urllib.parse import parse_qs, urlparse

        parsed = urlparse(self.path)
        query = parse_qs(parsed.query)
        mode = (query.get("mode") or ["paper"])[0]
        if not self._auth_ok():
            self._send(401, b"Unauthorized: bad or missing dashboard token", "text/plain")
            return
        if not self._origin_allowed():
            self._send(403, b"Forbidden: bad origin", "text/plain")
            return
        if parsed.path in ("/api/start", "/api/stop"):
            try:
                if parsed.path == "/api/start":
                    ok, message = _start_bot(mode)
                else:
                    ok, message = _stop_bot()
                self._send(200 if ok else 400, json.dumps({"ok": ok, "message": message}).encode("utf-8"), "application/json")
            except Exception:
                body = json.dumps({"ok": False, "message": "Server error. Check bot.log."}).encode("utf-8")
                self._send(500, body, "application/json")
        else:
            self._send(404, b"Not found", "text/plain")


def main() -> None:
    server = ThreadingHTTPServer((HOST, PORT), Handler)
    print(f"Bot UI running at http://{HOST}:{PORT}  (Ctrl+C to stop)")
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()


if __name__ == "__main__":
    if any(arg in ("-h", "--help") for arg in sys.argv[1:]):
        print("Usage: python -m bot.ui  (no arguments; starts the dashboard server)")
        raise SystemExit(0)
    main()
