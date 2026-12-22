from __future__ import annotations

import logging
import math
import threading
import time
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

import socket
import pandas as pd

# Force IPv4 on Windows: some Python builds hang on IPv6 resolution.
_orig_getaddrinfo = socket.getaddrinfo
def _ipv4_getaddrinfo(host, port, family=0, type=0, proto=0, flags=0):
    try:
        return [r for r in _orig_getaddrinfo(host, port, socket.AF_INET, type, proto, flags) if r[0] == socket.AF_INET]
    except Exception:
        return _orig_getaddrinfo(host, port, family, type, proto, flags)
socket.getaddrinfo = _ipv4_getaddrinfo
from dhanhq import DhanContext, dhanhq

from bot.costs import paper_fill_price

IST = ZoneInfo("Asia/Kolkata")
log = logging.getLogger("nifty_bot.dhan")


def spread_ok(bid: float, ask: float, max_spread: float, live: bool = False) -> bool:
    """True when bid-ask spread is within limit. 0 limit disables.

    In PAPER mode a missing quote passes (fail open) so tests/sims are not blocked.
    In LIVE mode a missing/invalid quote fails closed so entries are not made blind.
    """
    try:
        cap = float(max_spread)
    except (TypeError, ValueError):
        return True
    if cap <= 0:
        return True
    try:
        b = float(bid or 0.0)
        a = float(ask or 0.0)
    except (TypeError, ValueError):
        return not live
    if b <= 0 or a <= 0 or a < b:
        return not live
    return (a - b) <= cap


def validate_fill_qty(filled: int, requested: int) -> bool:
    """Validate broker fill quantities. Reject negatives and over-fills."""
    try:
        f = int(filled)
        r = int(requested)
    except (TypeError, ValueError):
        return False
    if f < 0 or r < 0:
        return False
    if r > 0 and f > r:
        return False
    return True


def validate_price(price) -> bool:
    """Validate a price is finite and positive."""
    try:
        p = float(price)
    except (TypeError, ValueError):
        return False
    if not math.isfinite(p) or p <= 0:
        return False
    return True


@dataclass(frozen=True)
class OptionContract:
    security_id: int
    trading_symbol: str
    strike: float
    option_type: str        # "CE" or "PE"
    expiry: date
    lot_size: int


class DhanClient:
    def __init__(self, client_code: str, access_token: str, instrument_csv: Path, live_trading: bool, nifty_security_id: int = 13) -> None:
        self.live_trading = live_trading
        self.instrument_csv = instrument_csv
        self.nifty_security_id = int(nifty_security_id or 13)
        self._ctx = DhanContext(client_code, access_token)
        self.dhan = dhanhq(self._ctx)
        try:
            http = self._ctx.get_dhan_http()
            if http is not None:
                http.timeout = 8.0
        except Exception:
            pass
        self._options_df: pd.DataFrame | None = None
        self._cache_day: date | None = None
        # Dhan quote API is rate limited (~1 request/sec). Serialize ticker calls with a min gap + short cache.
        self._ltp_lock = threading.Lock()
        self._ltp_cache: dict[tuple[str, int], tuple[float, float]] = {}
        self._last_ticker_request = 0.0
        self._ltp_min_interval = 1.1
        self._ltp_cache_ttl = 1.0
        self._ltp_max_stale = 60.0
        self._ltp_attempts = 3
        self._ltp_retry_delay = 0.4
        self._ltp_fail_streak = 0
        self._ltp_last_fail = 0.0
        self._order_baselines: dict[str, dict] = {}
        # Option chain API is limited to 1 request per 3 seconds.
        self._oc_lock = threading.Lock()
        self._last_oc_request = 0.0
        self._oc_min_interval = 3.1
        self._expiries_day: date | None = None
        self._expiries: list[str] = []
        self._oc_cache: dict[str, tuple[float, dict]] = {}

    @staticmethod
    def _pick_col(df: pd.DataFrame, candidates: tuple[str, ...]) -> str | None:
        lower_map = {str(c).strip().lower(): c for c in df.columns}
        for name in candidates:
            if name.lower() in lower_map:
                return lower_map[name.lower()]
        return None

    def _call_with_retry(self, fn, label: str, attempts: int = 4, base_delay: float = 2.0):
        """Call a Dhan API function. Retry with exponential backoff on errors or failure status."""
        last_err: object = None
        for attempt in range(attempts):
            try:
                resp = fn()
                if isinstance(resp, dict) and str(resp.get("status", "")).lower() == "success":
                    return resp
                last_err = resp
            except Exception as exc:
                last_err = exc
            if attempt < attempts - 1:
                delay = base_delay * (2 ** attempt)
                log.warning("%s failed (attempt %d/%d): %s. Retrying in %.1fs.", label, attempt + 1, attempts, last_err, delay)
                time.sleep(delay)
        raise RuntimeError(f"{label} failed after {attempts} attempts: {last_err}")

    def validate_session(self) -> None:
        resp = self._call_with_retry(self.dhan.get_fund_limits, "DhanHQ session validation")
        log.info("DhanHQ session validated successfully (LIVE_TRADING=%s).", self.live_trading)

    @staticmethod
    def _parse_ohlc_response(resp: dict, label: str) -> pd.DataFrame:
        """Parse a Dhan OHLC response into timestamp/open/high/low/close rows."""
        data = resp.get("data") or {}
        df = pd.DataFrame(data)
        if df.empty:
            raise RuntimeError(f"Empty {label} returned by DhanHQ.")
        ts_col = next((c for c in ("timestamp", "start_time", "datetime", "time") if c in df.columns), None)
        if ts_col is None:
            raise RuntimeError(f"Missing timestamp column in {label}: {list(df.columns)}")
        ts_num = pd.to_numeric(df[ts_col], errors="coerce")
        if ts_num.notna().sum() >= max(1, len(df) // 2):
            unit = "ms" if ts_num.dropna().iloc[0] > 1e11 else "s"
            ts = pd.to_datetime(ts_num, unit=unit, utc=True)
        else:
            ts = pd.to_datetime(df[ts_col], utc=True)
        out = pd.DataFrame(
            {
                "timestamp": ts.dt.tz_convert("Asia/Kolkata").dt.tz_localize(None),
                "open": pd.to_numeric(df["open"], errors="coerce"),
                "high": pd.to_numeric(df["high"], errors="coerce"),
                "low": pd.to_numeric(df["low"], errors="coerce"),
                "close": pd.to_numeric(df["close"], errors="coerce"),
            }
        ).dropna()
        if out.empty:
            raise RuntimeError(f"Empty {label} after parsing DhanHQ response.")
        return out.sort_values("timestamp").drop_duplicates("timestamp").reset_index(drop=True)

    def fetch_nifty_1m_ohlc(self, lookback_days: int = 4) -> pd.DataFrame:
        today = datetime.now(IST).date()
        from_date = (today - timedelta(days=lookback_days)).strftime("%Y-%m-%d")
        to_date = today.strftime("%Y-%m-%d")
        resp = self._call_with_retry(
            lambda: self.dhan.intraday_minute_data(
                security_id=str(getattr(self, "nifty_security_id", 13)),
                exchange_segment="IDX_I",
                instrument_type="INDEX",
                from_date=from_date,
                to_date=to_date,
                interval=1,
            ),
            "NIFTY 1m OHLC fetch",
            attempts=2,
        )
        return self._parse_ohlc_response(resp, "NIFTY 1m OHLC")

    def fetch_nifty_daily_ohlc(self, days: int = 60) -> pd.DataFrame:
        """Fetch NIFTY daily OHLC history for prior-day filters."""
        today = datetime.now(IST).date()
        from_date = (today - timedelta(days=max(1, int(days)))).strftime("%Y-%m-%d")
        to_date = today.strftime("%Y-%m-%d")
        resp = self._call_with_retry(
            lambda: self.dhan.historical_daily_data(
                security_id=str(getattr(self, "nifty_security_id", 13)),
                exchange_segment="IDX_I",
                instrument_type="INDEX",
                from_date=from_date,
                to_date=to_date,
            ),
            "NIFTY daily OHLC fetch",
            attempts=2,
        )
        return self._parse_ohlc_response(resp, "NIFTY daily OHLC")

    def _rate_limited_option_call(self, fn, label: str):
        """Call one option-chain API with 3s spacing and retry/backoff."""
        def _call():
            with self._oc_lock:
                wait = self._oc_min_interval - (time.monotonic() - self._last_oc_request)
                if wait > 0:
                    time.sleep(wait)
                self._last_oc_request = time.monotonic()
            return fn()

        return self._call_with_retry(_call, label, attempts=2)

    def _nearest_expiry(self) -> str:
        today = datetime.now(IST).date()
        today_s = today.isoformat()
        if self._expiries_day == today:
            valid = [e for e in self._expiries if e >= today_s]
            if valid:
                return valid[0]
        resp = self._rate_limited_option_call(
            lambda: self.dhan.expiry_list(getattr(self, "nifty_security_id", 13), "IDX_I"), "NIFTY expiry list fetch"
        )
        data = resp.get("data") or []
        if isinstance(data, dict):
            data = data.get("data") or []
        dates = sorted(str(d) for d in data if str(d) >= today_s)
        if not dates:
            raise RuntimeError("No NIFTY option expiries available.")
        self._expiries_day = today
        self._expiries = dates
        return dates[0]

    def fetch_nifty_option_chain(self, expiry: str | None = None, cache_seconds: float = 60.0) -> dict:
        """Fetch NIFTY option chain (rate-limited, short cache) for PAPER filters."""
        expiry = expiry or self._nearest_expiry()
        cached = self._oc_cache.get(expiry)
        if cached is not None and (time.monotonic() - cached[0]) < max(0.0, cache_seconds):
            return cached[1]
        resp = self._rate_limited_option_call(
            lambda: self.dhan.option_chain(getattr(self, "nifty_security_id", 13), "IDX_I", expiry), "NIFTY option chain fetch"
        )
        self._oc_cache[expiry] = (time.monotonic(), resp)
        return resp

    @staticmethod
    def _extract_ltp(resp, segment: str, security_id: int) -> float:
        if not isinstance(resp, dict) or str(resp.get("status", "")).lower() != "success":
            return 0.0
        payload = resp.get("data") or {}
        if isinstance(payload, dict) and isinstance(payload.get("data"), dict):
            payload = payload["data"]
        if not isinstance(payload, dict):
            return 0.0
        sec_entry = (payload.get(segment) or {}).get(str(int(security_id))) or {}
        if not isinstance(sec_entry, dict):
            return 0.0
        for key in ("last_price", "ltp", "LTP", "close"):
            val = sec_entry.get(key)
            if val is None:
                continue
            try:
                price = float(val)
            except (TypeError, ValueError):
                continue
            if price > 0:
                return price
        return 0.0

    @staticmethod
    def _extract_bid_ask(resp, segment: str, security_id: int) -> tuple[float, float]:
        """Extract (bid, ask) from a Dhan quote_data response. Missing keys return 0."""
        if not isinstance(resp, dict) or str(resp.get("status", "")).lower() != "success":
            return 0.0, 0.0
        payload = resp.get("data") or {}
        if isinstance(payload, dict) and isinstance(payload.get("data"), dict):
            payload = payload["data"]
        if not isinstance(payload, dict):
            return 0.0, 0.0
        sec_entry = (payload.get(segment) or {}).get(str(int(security_id))) or {}
        if not isinstance(sec_entry, dict):
            return 0.0, 0.0

        def pick(keys: tuple[str, ...]) -> float:
            for key in keys:
                val = sec_entry.get(key)
                if val in (None, ""):
                    continue
                try:
                    price = float(val)
                except (TypeError, ValueError):
                    continue
                if price > 0:
                    return price
            return 0.0

        bid = pick(("bid", "bid_price", "best_bid", "bidPrice", "buy_price", "buyPrice"))
        ask = pick(("ask", "ask_price", "best_ask", "askPrice", "sell_price", "sellPrice"))
        return bid, ask

    def get_bid_ask(self, segment: str, security_id: int) -> tuple[float, float]:
        """Fetch best bid/ask via quote_data once. Returns (0, 0) on failure."""
        with self._ltp_lock:
            try:
                wait = self._ltp_min_interval - (time.monotonic() - self._last_ticker_request)
                if wait > 0:
                    time.sleep(wait)
                self._last_ticker_request = time.monotonic()
                resp = self.dhan.quote_data({segment: [int(security_id)]})
                return self._extract_bid_ask(resp, segment, security_id)
            except Exception as exc:
                log.warning("Bid/ask fetch failed for %s:%s: %s", segment, security_id, exc)
                return 0.0, 0.0

    def _ticker_call(self, fn, segment: str, security_id: int) -> float:
        """One rate-limited quote request."""
        wait = self._ltp_min_interval - (time.monotonic() - self._last_ticker_request)
        if wait > 0:
            time.sleep(wait)
        self._last_ticker_request = time.monotonic()
        return self._extract_ltp(fn({segment: [int(security_id)]}), segment, security_id)

    def get_ltp(self, segment: str, security_id: int) -> float:
        """Rate-limited LTP fetch with retries, quote fallback, cache and stale fallback.

        Tries ticker_data up to _ltp_attempts times with a short backoff, then
        quote_data once as a fallback. Reuses the last good price for up to
        _ltp_max_stale seconds when the API is throttling or timing out.
        """
        key = (segment, int(security_id))
        with self._ltp_lock:
            now = time.monotonic()
            cached = self._ltp_cache.get(key)
            if cached is not None and cached[0] > 0 and (now - cached[1]) < self._ltp_cache_ttl:
                return cached[0]
            ltp = 0.0
            last_err: object = None
            attempts = max(1, int(self._ltp_attempts))
            for attempt in range(attempts):
                try:
                    resp = self.dhan.ticker_data({segment: [int(security_id)]})
                    ltp = self._extract_ltp(resp, segment, security_id)
                    if ltp <= 0:
                        last_err = resp
                except Exception as exc:
                    last_err = exc
                if ltp > 0:
                    break
                if attempt < attempts - 1:
                    time.sleep(self._ltp_retry_delay * (attempt + 1))
            if ltp <= 0:
                # Fallback: full market quote endpoint (heavier, sometimes works when ticker fails).
                try:
                    ltp = self._ticker_call(self.dhan.quote_data, segment, security_id)
                except Exception as exc:
                    last_err = exc
            if ltp <= 0 and segment in ("NSE_FNO", "IDX_I"):
                # Fallback: option chain (works even when ticker/quote return empty for
                # a specific contract). Search the chain matching this contract's expiry.
                try:
                    expiry = None
                    if segment == "NSE_FNO":
                        try:
                            opts = self._load_nifty_options()
                            rows = opts[opts["security_id"] == int(security_id)]
                            if not rows.empty:
                                expiry = str(rows.iloc[0]["expiry"])
                        except Exception:
                            expiry = None
                    chain = self.fetch_nifty_option_chain(expiry=expiry, cache_seconds=30.0)
                    payload = chain.get("data") if isinstance(chain, dict) else None
                    if isinstance(payload, dict) and isinstance(payload.get("data"), dict):
                        payload = payload["data"]
                    if segment == "IDX_I":
                        val = payload.get("last_price") if isinstance(payload, dict) else None
                        try:
                            price = float(val)
                        except (TypeError, ValueError):
                            price = 0.0
                        if price > 0:
                            ltp = price
                    else:
                        oc = payload.get("oc") if isinstance(payload, dict) else None
                        if isinstance(oc, dict):
                            for sides in oc.values():
                                if not isinstance(sides, dict):
                                    continue
                                for key in ("ce", "pe", "CE", "PE"):
                                    o = sides.get(key)
                                    if not isinstance(o, dict):
                                        continue
                                    if int(o.get("security_id", 0) or 0) != int(security_id):
                                        continue
                                    val = o.get("last_price") or o.get("ltp") or o.get("LTP")
                                    try:
                                        price = float(val)
                                    except (TypeError, ValueError):
                                        price = 0.0
                                    if price > 0:
                                        ltp = price
                                        break
                                if ltp > 0:
                                    break
                except Exception as exc:
                    last_err = exc
            if ltp > 0:
                self._ltp_cache[key] = (ltp, time.monotonic())
                self._ltp_fail_streak = 0
                return ltp
            self._ltp_fail_streak += 1
            self._ltp_last_fail = time.monotonic()
            log.warning(
                "LTP fetch returned no price for %s:%s after %d tries (last error: %s)",
                segment, security_id, attempts, last_err,
            )
            # Keep MTM/exits working briefly when the quote API throttles or times out.
            if cached is not None and cached[0] > 0 and (time.monotonic() - cached[1]) <= self._ltp_max_stale:
                return cached[0]
            return 0.0

    def _load_nifty_options(self) -> pd.DataFrame:
        today = datetime.now(IST).date()
        if self._options_df is not None and self._cache_day == today:
            return self._options_df
        if not self.instrument_csv.is_file():
            raise FileNotFoundError(
                f"Instrument master CSV not found at {self.instrument_csv}. "
                "Download from https://images.dhan.co/api-data/api-scrip-master.csv"
            )
        raw = pd.read_csv(self.instrument_csv, dtype=str, low_memory=False)
        exch_c = self._pick_col(raw, ("SEM_EXM_EXCH_ID", "EXCH_ID"))
        seg_c = self._pick_col(raw, ("SEM_SEGMENT", "SEGMENT"))
        inst_c = self._pick_col(raw, ("SEM_INSTRUMENT_NAME", "INSTRUMENT"))
        sym_c = self._pick_col(raw, ("SEM_TRADING_SYMBOL", "SYMBOL_NAME", "SEM_CUSTOM_SYMBOL"))
        sec_c = self._pick_col(raw, ("SEM_SMST_SECURITY_ID", "SECURITY_ID"))
        strike_c = self._pick_col(raw, ("SEM_STRIKE_PRICE", "STRIKE_PRICE"))
        opt_c = self._pick_col(raw, ("SEM_OPTION_TYPE", "OPTION_TYPE"))
        exp_c = self._pick_col(raw, ("SEM_EXPIRY_DATE", "SM_EXPIRY_DATE"))
        lot_c = self._pick_col(raw, ("SEM_LOT_UNITS", "LOT_SIZE"))

        required = [exch_c, seg_c, inst_c, sym_c, sec_c, strike_c, opt_c, exp_c, lot_c]
        if any(col is None for col in required):
            raise RuntimeError(f"Missing required columns in {self.instrument_csv}: {list(raw.columns)}")

        work = pd.DataFrame(
            {
                "exchange": raw[exch_c].fillna("").str.upper().str.strip(),
                "segment": raw[seg_c].fillna("").str.upper().str.strip(),
                "instrument": raw[inst_c].fillna("").str.upper().str.strip(),
                "trading_symbol": raw[sym_c].fillna("").str.strip(),
                "security_id": pd.to_numeric(raw[sec_c], errors="coerce"),
                "strike": pd.to_numeric(raw[strike_c], errors="coerce"),
                "option_type": raw[opt_c].fillna("").str.upper().str.strip(),
                "expiry": pd.to_datetime(raw[exp_c], errors="coerce").dt.date,
                # Keep missing lot sizes as NaN: never silently assume 65.
                "lot_size": pd.to_numeric(raw[lot_c], errors="coerce"),
            }
        )
        mask = (
            work["exchange"].isin({"NSE", "NSE_FNO"})
            & work["segment"].isin({"D", "FNO", "NSE_FNO"})
            & (work["instrument"] == "OPTIDX")
            & work["trading_symbol"].str.upper().str.startswith("NIFTY-")
            & work["option_type"].isin(["CE", "PE"])
            & work["security_id"].notna()
            & work["strike"].notna()
            & work["lot_size"].notna()
            & (work["lot_size"] > 0)
            & (work["expiry"] >= today)
        )
        opts = work.loc[mask].copy()
        opts["security_id"] = opts["security_id"].astype(int)
        opts["lot_size"] = opts["lot_size"].astype(int)
        if opts.empty:
            raise RuntimeError("No active NIFTY option contracts found in instrument CSV.")
        self._options_df = opts.sort_values(["expiry", "strike", "option_type"]).reset_index(drop=True)
        self._cache_day = today
        return self._options_df

    def resolve_atm_contract(self, spot: float, direction: str, strike_step: int = 50) -> OptionContract:
        """Select ATM CE (LONG) or PE (SHORT) using next-next weekly expiry (matching reference ATM family)."""
        opts = self._load_nifty_options()
        expiries = sorted(opts["expiry"].unique().tolist())
        if not expiries:
            raise RuntimeError("No upcoming NIFTY option expiries available.")
        target_expiry = expiries[1] if len(expiries) >= 2 else expiries[0]
        opt_type = "CE" if direction == "LONG" else "PE"
        atm_strike = round(spot / strike_step) * strike_step

        sub = opts[(opts["expiry"] == target_expiry) & (opts["option_type"] == opt_type)].copy()
        if sub.empty:
            raise RuntimeError(f"No {opt_type} contracts found for expiry {target_expiry}")
        sub["dist"] = (sub["strike"] - atm_strike).abs()
        sub = sub[sub["lot_size"].notna() & (sub["lot_size"] > 0)]
        if sub.empty:
            raise RuntimeError(f"No {opt_type} contracts with a valid lot_size for expiry {target_expiry}")
        best = sub.sort_values(["dist", "strike"]).iloc[0]
        return OptionContract(
            security_id=int(best["security_id"]),
            trading_symbol=str(best["trading_symbol"]),
            strike=float(best["strike"]),
            option_type=opt_type,
            expiry=target_expiry,
            lot_size=int(best["lot_size"]),
        )

    def _order_status(self, order_id: str) -> tuple[str, float, str]:
        """Return (state, avg_price, detail) where state is FILLED / FAILED / PENDING / UNKNOWN."""
        try:
            st = self.dhan.get_order_by_id(order_id)
        except Exception as exc:
            return "UNKNOWN", 0.0, f"order status error: {exc}"
        if not isinstance(st, dict) or str(st.get("status", "")).lower() != "success":
            return "UNKNOWN", 0.0, f"order status bad: {st}"
        odata = st.get("data")
        if isinstance(odata, list) and odata:
            odata = odata[0]
        if not isinstance(odata, dict):
            return "UNKNOWN", 0.0, "order data missing"
        ostatus = str(odata.get("orderStatus") or odata.get("order_status") or "").upper()
        avg_px = float(odata.get("tradedPrice") or odata.get("averageTradedPrice") or 0.0)
        if ostatus == "TRADED" and avg_px > 0:
            return "FILLED", avg_px, ostatus
        if ostatus in {"REJECTED", "CANCELLED", "EXPIRED"}:
            return "FAILED", 0.0, f"{ostatus}: {odata}"
        return "PENDING", 0.0, ostatus or "UNKNOWN"

    def _pos_summary(self, security_id: int) -> tuple[bool, dict | None]:
        """Read broker position for one security. Returns (api_ok, summary or None when API failed)."""
        try:
            resp = self.dhan.get_positions()
        except Exception as exc:
            log.warning("Positions fetch failed: %s", exc)
            return False, None
        if not isinstance(resp, dict) or str(resp.get("status", "")).lower() != "success":
            log.warning("Positions fetch returned bad status: %s", resp)
            return False, None
        data = resp.get("data") or []
        if isinstance(data, dict):
            data = data.get("data") or []
        row = None
        for item in data if isinstance(data, list) else []:
            if not isinstance(item, dict):
                continue
            if str(item.get("securityId") or item.get("security_id")) == str(int(security_id)):
                row = item
                break
        if row is None:
            return True, {"net": 0.0, "buy_qty": 0.0, "sell_qty": 0.0, "buy_avg": 0.0, "sell_avg": 0.0}

        def num(*keys: str) -> float:
            for key in keys:
                val = row.get(key)
                if val not in (None, ""):
                    try:
                        return float(val)
                    except (TypeError, ValueError):
                        continue
            return 0.0

        return True, {
            "net": num("netQty", "net_qty"),
            "buy_qty": num("buyQty", "buy_qty"),
            "sell_qty": num("sellQty", "sell_qty"),
            "buy_avg": num("buyAvg", "buyAvgPrice", "buy_avg_price"),
            "sell_avg": num("sellAvg", "sellAvgPrice", "sell_avg_price"),
        }

    def resolve_order(
        self,
        contract: OptionContract,
        side: str,
        quantity: int,
        order_id: str,
        allow_cancel: bool = False,
    ) -> tuple[str, float, str]:
        """Reconcile one live order against the order book and positions.

        Returns (state, price, detail): FILLED / FAILED / UNKNOWN. Never places a new order.
        """
        side = side.upper()
        status, px, detail = self._order_status(order_id)
        if status == "FILLED":
            return "FILLED", px, detail
        if status == "FAILED":
            return "FAILED", 0.0, detail

        baseline = getattr(self, "_order_baselines", {}).get(order_id)
        api_ok, pos = self._pos_summary(contract.security_id)
        if api_ok and pos is not None:
            if baseline is not None:
                # Compare against the position snapshot taken just before this order.
                if (
                    side == "BUY"
                    and pos["buy_qty"] - baseline["buy_qty"] >= quantity
                    and pos["net"] - baseline["net"] >= quantity
                    and pos["buy_avg"] > 0
                ):
                    return "FILLED", pos["buy_avg"], "reconciled from positions"
                if (
                    side == "SELL"
                    and pos["sell_qty"] - baseline["sell_qty"] >= quantity
                    and pos["net"] <= baseline["net"] - quantity
                ):
                    fill_px = pos["sell_avg"] if pos["sell_avg"] > 0 else self.get_ltp("NSE_FNO", contract.security_id)
                    if fill_px > 0:
                        return "FILLED", fill_px, "reconciled from positions"
            else:
                # No baseline (e.g. after a restart): only a flat SELL result is trusted.
                # For BUY we refuse to guess because a manual position can look identical.
                if side == "SELL" and pos["sell_qty"] >= quantity and pos["net"] <= 0:
                    fill_px = pos["sell_avg"] if pos["sell_avg"] > 0 else self.get_ltp("NSE_FNO", contract.security_id)
                    if fill_px > 0:
                        return "FILLED", fill_px, "reconciled from positions"

        if allow_cancel and status == "PENDING":
            try:
                cresp = self.dhan.cancel_order(order_id)
            except Exception as exc:
                log.warning("Cancel order %s failed: %s", order_id, exc)
                cresp = None
            if isinstance(cresp, dict) and str(cresp.get("status", "")).lower() == "success":
                time.sleep(1.0)
                s2, px2, d2 = self._order_status(order_id)
                if s2 == "FILLED":
                    return "FILLED", px2, d2
                return "FAILED", 0.0, f"cancelled {order_id}"
            time.sleep(1.0)
            s3, px3, d3 = self._order_status(order_id)
            if s3 == "FILLED":
                return "FILLED", px3, d3
            if s3 == "FAILED":
                return "FAILED", 0.0, d3

        return "UNKNOWN", 0.0, f"order {order_id} state={status}/{detail}; positions_api_ok={api_ok}"

    def _order_filled_qty(self, order_id: str) -> tuple[int, int]:
        """Return (filled_qty, requested_qty) parsed from the broker order book."""
        try:
            st = self.dhan.get_order_by_id(order_id)
        except Exception:
            return 0, 0
        if not isinstance(st, dict) or str(st.get("status", "")).lower() != "success":
            return 0, 0
        odata = st.get("data")
        if isinstance(odata, list) and odata:
            odata = odata[0]
        if not isinstance(odata, dict):
            return 0, 0

        def num(*keys: str) -> int:
            for key in keys:
                val = odata.get(key)
                if val in (None, ""):
                    continue
                try:
                    return int(float(val))
                except (TypeError, ValueError):
                    continue
            return 0

        filled = num("tradedQty", "traded_qty", "filledQty", "filled_qty", "executedQty", "executed_qty")
        requested = num("quantity", "qty", "orderQty", "order_qty", "totalQty")
        # Validate broker response: reject negatives and over-fills.
        if not validate_fill_qty(filled, requested):
            log.warning("Invalid broker fill quantities: filled=%s requested=%s", filled, requested)
            return 0, 0
        return filled, requested

    def place_protective_sl(
        self, contract: OptionContract, quantity: int, trigger_price: float, tag: str = "SL"
    ) -> tuple[bool, str]:
        """Place a broker-side SELL stop-loss order (LIVE only). Returns (ok, order_id)."""
        if not self.live_trading or quantity <= 0 or trigger_price <= 0:
            return False, ""
        trigger = round(float(trigger_price), 2)
        try:
            resp = self.dhan.place_order(
                security_id=str(contract.security_id),
                exchange_segment=self.dhan.NSE_FNO,
                transaction_type=self.dhan.SELL,
                quantity=int(quantity),
                order_type=getattr(self.dhan, "SL", "SL"),
                product_type=self.dhan.INTRA,
                price=trigger,
                trigger_price=trigger,
                tag=tag[:25],
            )
        except Exception as exc:
            log.warning("Protective SL place failed: %s", exc)
            return False, ""
        if not isinstance(resp, dict) or str(resp.get("status", "")).lower() != "success":
            log.warning("Protective SL rejected: %s", resp)
            return False, ""
        data = resp.get("data") or {}
        order_id = str(data.get("orderId") or data.get("order_id") or "")
        if not order_id:
            return False, ""
        return True, order_id

    def cancel_protective_sl(self, order_id: str) -> tuple[str, float, str]:
        """Cancel a protective SL order before a normal exit.

        Returns (state, fill_price, detail):
          CANCELLED = safe to send the normal SELL exit
          FILLED    = SL already executed; position is sold (fill_price is the SL price)
          PENDING   = could not cancel; do NOT send another SELL
        """
        status, px, detail = self._order_status(order_id)
        if status == "FILLED":
            return "FILLED", px, detail
        if status == "FAILED":
            return "CANCELLED", 0.0, detail
        try:
            self.dhan.cancel_order(order_id)
        except Exception as exc:
            log.warning("Cancel protective SL %s failed: %s", order_id, exc)
        time.sleep(1.0)
        status2, px2, detail2 = self._order_status(order_id)
        if status2 == "FILLED":
            return "FILLED", px2, detail2
        if status2 == "FAILED":
            return "CANCELLED", 0.0, detail2
        return "PENDING", 0.0, detail2 or detail

    def execute_market_order(
        self,
        contract: OptionContract,
        side: str,
        quantity: int,
        tag: str,
        ltp_hint: float = 0.0,
        slippage_points: float = 0.0,
    ) -> tuple[bool, float, str]:
        """Place an INTRADAY market order (or simulate in PAPER mode) and confirm fill price.

        ltp_hint lets the caller pass an already-fetched LTP (avoids a second
        rate-limited quote call in PAPER mode).

        A fill is confirmed from the order book or from broker positions. If the
        result cannot be confirmed, the info string starts with "ORDER_UNKNOWN|"
        followed by the order id; callers must reconcile with resolve_order()
        and MUST NOT blindly place the same order again.
        """
        side = side.upper()
        if quantity is None or int(quantity) <= 0:
            return False, 0.0, "Invalid quantity"
        quantity = int(quantity)
        ltp = ltp_hint if ltp_hint > 0 else self.get_ltp("NSE_FNO", contract.security_id)
        if not self.live_trading:
            if ltp <= 0:
                return False, 0.0, "Paper fill skipped: option LTP unavailable"
            fill_px = paper_fill_price(ltp, side, slippage_points)
            return True, fill_px, f"PAPER-{int(time.time())}"

        api_ok, pos = self._pos_summary(contract.security_id)
        # Guards before placing a LIVE order:
        #  - BUY: refuse if the broker already shows any position/activity in this contract.
        #    Do not assume it is ours (could be a manual trade).
        #  - SELL (exit): if the position is already flat with enough sell quantity, treat as sold.
        if api_ok and pos is not None:
            if side == "BUY" and (pos["net"] != 0 or pos["buy_qty"] > 0 or pos["sell_qty"] > 0):
                return False, 0.0, (
                    "Existing broker position/activity found for this contract; refusing duplicate BUY. Manual check needed."
                )
            if side == "SELL" and pos["sell_qty"] >= quantity and pos["net"] <= 0:
                fill_px = pos["sell_avg"] if pos["sell_avg"] > 0 else ltp
                if fill_px > 0:
                    return True, fill_px, "RECONCILED_ALREADY_SOLD"
        baseline = dict(pos) if (api_ok and pos is not None) else None

        tx_type = self.dhan.BUY if side == "BUY" else self.dhan.SELL
        try:
            resp = self.dhan.place_order(
            security_id=str(contract.security_id),
            exchange_segment=self.dhan.NSE_FNO,
            transaction_type=tx_type,
            quantity=int(quantity),
            order_type=self.dhan.MARKET,
            product_type=self.dhan.INTRA,
            price=0,
            tag=tag[:25],
        )
        except Exception as exc:
            return False, 0.0, f"Order rejected: {exc}"
        if not isinstance(resp, dict) or str(resp.get("status", "")).lower() != "success":
            return False, 0.0, f"Order rejected: {resp}"

        data = resp.get("data") or {}
        order_id = str(data.get("orderId") or data.get("order_id") or "")
        if not order_id:
            return False, 0.0, f"Missing orderId in response: {resp}"
        if baseline is not None:
            self._order_baselines[order_id] = baseline

        for attempt in range(15):
            time.sleep(1.0)
            s, px, detail = self._order_status(order_id)
            if s == "FILLED":
                filled, _ = self._order_filled_qty(order_id)
                if 0 < filled < quantity:
                    return True, px, f"PARTIAL|{order_id}|{filled}"
                return True, px, order_id
            if s == "FAILED":
                filled, _ = self._order_filled_qty(order_id)
                if filled > 0:
                    px2 = px if px > 0 else (self.get_ltp("NSE_FNO", contract.security_id) if False else px)
                    if px2 <= 0:
                        px2 = self.get_ltp("NSE_FNO", contract.security_id)
                    return True, (px2 if px2 > 0 else 0.0), f"PARTIAL|{order_id}|{filled}"
                return False, 0.0, f"Order {order_id} ended with {detail}"
            if attempt >= 5:
                # While waiting, also check positions in case the order book lags.
                res, rpx, _ = self.resolve_order(contract, side, quantity, order_id, allow_cancel=False)
                if res == "FILLED":
                    filled, _ = self._order_filled_qty(order_id)
                    if 0 < filled < quantity:
                        return True, rpx, f"PARTIAL|{order_id}|{filled}"
                    return True, rpx, order_id
                if res == "FAILED":
                    filled, _ = self._order_filled_qty(order_id)
                    if filled > 0:
                        return True, (rpx if rpx > 0 else self.get_ltp("NSE_FNO", contract.security_id)), f"PARTIAL|{order_id}|{filled}"
                    return False, 0.0, f"Order {order_id} failed"

        for _ in range(2):
            time.sleep(5.0)
            res, rpx, _ = self.resolve_order(contract, side, quantity, order_id, allow_cancel=True)
            if res == "FILLED":
                filled, _ = self._order_filled_qty(order_id)
                if 0 < filled < quantity:
                    return True, rpx, f"PARTIAL|{order_id}|{filled}"
                return True, rpx, order_id
            if res == "FAILED":
                filled, _ = self._order_filled_qty(order_id)
                if filled > 0:
                    return True, (rpx if rpx > 0 else self.get_ltp("NSE_FNO", contract.security_id)), f"PARTIAL|{order_id}|{filled}"
                return False, 0.0, f"Order {order_id} cancelled/not filled"

        return False, 0.0, f"ORDER_UNKNOWN|{order_id}|fill state unconfirmed; check Dhan order book"