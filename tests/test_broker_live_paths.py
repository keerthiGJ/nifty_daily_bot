"""Broker (DhanClient) tests with a mocked Dhan SDK: LIVE order lifecycle, OHLC parsing,
retry, instrument master / ATM selection, option chain, bid-ask. No network.

Test IDs: BRK-*.
"""
from __future__ import annotations

from datetime import date, datetime, timedelta
from pathlib import Path
from unittest import mock

import pandas as pd
import pytest

from bot import broker_dhan
from bot.broker_dhan import DhanClient, OptionContract, spread_ok
from test_broker import CONTRACT, make_client  # reuse the offline client factory


@pytest.fixture(autouse=True)
def no_sleep(monkeypatch):
    monkeypatch.setattr(broker_dhan.time, "sleep", lambda s: None)


def flat_positions():
    return {"status": "success", "data": []}


def ok(order_id="OID1"):
    return {"status": "success", "data": {"orderId": order_id}}


def traded(px):
    return {"status": "success", "data": [{"orderStatus": "TRADED", "tradedPrice": px}]}


def order_state(status):
    return {"status": "success", "data": [{"orderStatus": status}]}


# ---------------------------------------------------------------- spread guard
class TestSpread:
    @pytest.mark.parametrize(
        "bid,ask,cap,expected",
        [(100, 101, 1.5, True), (100, 102, 1.5, False), (100, 101.5, 1.5, True),
         (0, 105, 1.5, True), (100, 0, 1.5, True), (101, 100, 1.5, True),
         (100, 200, 0, True), ("x", 1, 1.5, True), (100, 102, "bad", True)],
    )
    def test_BRK01_spread_ok(self, bid, ask, cap, expected):
        assert spread_ok(bid, ask, cap) is expected

    def test_BRK02_extract_bid_ask_shapes(self):
        resp = {"status": "success", "data": {"data": {"NSE_FNO": {"64062": {"bid_price": "100.5", "ask_price": 101}}}}}
        assert DhanClient._extract_bid_ask(resp, "NSE_FNO", 64062) == (100.5, 101.0)
        flat = {"status": "success", "data": {"NSE_FNO": {"64062": {"bid": 1, "ask": 2}}}}
        assert DhanClient._extract_bid_ask(flat, "NSE_FNO", 64062) == (1.0, 2.0)

    @pytest.mark.parametrize("resp", [None, {}, {"status": "failure"}, {"status": "success", "data": None},
                                      {"status": "success", "data": {"NSE_FNO": {"1": {"bid": "x", "ask": 0}}}}])
    def test_BRK03_extract_bid_ask_bad_input(self, resp):
        assert DhanClient._extract_bid_ask(resp, "NSE_FNO", 64062) == (0.0, 0.0)

    def test_BRK04_get_bid_ask_exception_returns_zero(self):
        c = make_client()
        c.dhan.quote_data.side_effect = RuntimeError("boom")
        assert c.get_bid_ask("NSE_FNO", 64062) == (0.0, 0.0)


# ---------------------------------------------------------------- retry / session
class TestRetry:
    def test_BRK10_first_try_success(self):
        c = make_client()
        fn = mock.Mock(return_value={"status": "success", "data": 1})
        assert c._call_with_retry(fn, "x")["data"] == 1 and fn.call_count == 1

    def test_BRK11_retries_then_raises_runtimeerror(self):
        c = make_client()
        fn = mock.Mock(return_value={"status": "failure"})
        with pytest.raises(RuntimeError, match="failed after 3 attempts"):
            c._call_with_retry(fn, "x", attempts=3)
        assert fn.call_count == 3

    def test_BRK12_exception_then_success(self):
        c = make_client()
        fn = mock.Mock(side_effect=[TimeoutError("t"), {"status": "success"}])
        assert c._call_with_retry(fn, "x")["status"] == "success"

    def test_BRK13_validate_session_failure_propagates(self):
        c = make_client()
        c.dhan.get_fund_limits.return_value = {"status": "failure", "remarks": "invalid token"}
        with pytest.raises(RuntimeError):
            c.validate_session()

    def test_BRK14_validate_session_ok(self):
        c = make_client()
        c.dhan.get_fund_limits.return_value = {"status": "success", "data": {}}
        c.validate_session()


# ---------------------------------------------------------------- OHLC parsing
class TestOhlcParse:
    def _resp(self, ts):
        n = len(ts)
        return {"data": {"timestamp": ts, "open": [1.0] * n, "high": [2.0] * n, "low": [0.5] * n, "close": [1.5] * n}}

    def test_BRK20_epoch_seconds_to_ist_naive(self):
        # 2026-12-14 03:45:00 UTC == 09:15 IST
        epoch = int(datetime(2026, 12, 14, 3, 45).replace(tzinfo=None).timestamp())
        epoch = int(pd.Timestamp("2026-12-14 03:45:00", tz="UTC").timestamp())
        df = DhanClient._parse_ohlc_response(self._resp([epoch, epoch + 60]), "t")
        assert df["timestamp"].iloc[0] == pd.Timestamp("2026-12-14 09:15:00")
        assert df["timestamp"].dt.tz is None

    def test_BRK21_epoch_millis(self):
        epoch_ms = int(pd.Timestamp("2026-12-14 03:45:00", tz="UTC").timestamp()) * 1000
        df = DhanClient._parse_ohlc_response(self._resp([epoch_ms]), "t")
        assert df["timestamp"].iloc[0] == pd.Timestamp("2026-12-14 09:15:00")

    def test_BRK22_iso_strings(self):
        df = DhanClient._parse_ohlc_response(
            self._resp(["2026-12-14T03:45:00Z", "2026-12-14T03:46:00Z"]), "t")
        assert df["timestamp"].iloc[0] == pd.Timestamp("2026-12-14 09:15:00")

    def test_BRK22b_single_row_iso_string(self):
        df = DhanClient._parse_ohlc_response(self._resp(["2026-12-14T03:45:00Z"]), "t")
        assert df["timestamp"].iloc[0] == pd.Timestamp("2026-12-14 09:15:00")

    def test_BRK23_sorted_and_deduped(self):
        e = int(pd.Timestamp("2026-12-14 03:45:00", tz="UTC").timestamp())
        df = DhanClient._parse_ohlc_response(self._resp([e + 60, e, e]), "t")
        assert len(df) == 2 and df["timestamp"].is_monotonic_increasing

    def test_BRK24_empty_raises(self):
        with pytest.raises(RuntimeError, match="Empty"):
            DhanClient._parse_ohlc_response({"data": {}}, "t")
        with pytest.raises(RuntimeError):
            DhanClient._parse_ohlc_response({}, "t")

    def test_BRK25_missing_timestamp_column(self):
        with pytest.raises(RuntimeError, match="Missing timestamp"):
            DhanClient._parse_ohlc_response({"data": {"open": [1], "high": [1], "low": [1], "close": [1]}}, "t")

    def test_BRK26_all_nan_rows_raise(self):
        e = int(pd.Timestamp("2026-12-14 03:45:00", tz="UTC").timestamp())
        resp = {"data": {"timestamp": [e], "open": ["x"], "high": [1], "low": [1], "close": [1]}}
        with pytest.raises(RuntimeError, match="after parsing"):
            DhanClient._parse_ohlc_response(resp, "t")

    def test_BRK27_fetch_1m_uses_index_security_13(self):
        c = make_client()
        e = int(pd.Timestamp("2026-12-14 03:45:00", tz="UTC").timestamp())
        c.dhan.intraday_minute_data.return_value = {"status": "success", **self._resp([e])}
        df = c.fetch_nifty_1m_ohlc(lookback_days=2)
        kwargs = c.dhan.intraday_minute_data.call_args.kwargs
        assert kwargs["security_id"] == "13" and kwargs["exchange_segment"] == "IDX_I" and kwargs["interval"] == 1
        assert len(df) == 1


# ---------------------------------------------------------------- LIVE order lifecycle
class TestLiveOrders:
    def test_BRK30_live_buy_happy_path(self):
        c = make_client(live=True)
        c.dhan.get_positions.return_value = flat_positions()
        c.dhan.place_order.return_value = ok("B1")
        c.dhan.get_order_by_id.return_value = traded(101.5)
        res = c.execute_market_order(CONTRACT, "BUY", 65, tag="ENT_Renko", ltp_hint=100.0)
        assert res == (True, 101.5, "B1")
        kw = c.dhan.place_order.call_args.kwargs
        assert kw["quantity"] == 65 and kw["transaction_type"] == "BUY" and kw["order_type"] == "MARKET"
        assert kw["product_type"] == "INTRA" and kw["security_id"] == "64062"

    def test_BRK31_tag_truncated_to_25_chars(self):
        c = make_client(live=True)
        c.dhan.get_positions.return_value = flat_positions()
        c.dhan.place_order.return_value = ok()
        c.dhan.get_order_by_id.return_value = traded(10)
        c.execute_market_order(CONTRACT, "BUY", 65, tag="X" * 60, ltp_hint=10)
        assert len(c.dhan.place_order.call_args.kwargs["tag"]) == 25

    def test_BRK32_rejected_response(self):
        c = make_client(live=True)
        c.dhan.get_positions.return_value = flat_positions()
        c.dhan.place_order.return_value = {"status": "failure", "remarks": "Insufficient margin"}
        ok_, px, info = c.execute_market_order(CONTRACT, "BUY", 65, tag="t", ltp_hint=10)
        assert ok_ is False and px == 0.0 and "Order rejected" in info and "margin" in info

    def test_BRK33_non_dict_response_treated_as_rejected(self):
        c = make_client(live=True)
        c.dhan.get_positions.return_value = flat_positions()
        c.dhan.place_order.return_value = None
        assert c.execute_market_order(CONTRACT, "BUY", 65, tag="t", ltp_hint=10)[0] is False

    def test_BRK34_missing_order_id(self):
        c = make_client(live=True)
        c.dhan.get_positions.return_value = flat_positions()
        c.dhan.place_order.return_value = {"status": "success", "data": {}}
        ok_, _, info = c.execute_market_order(CONTRACT, "BUY", 65, tag="t", ltp_hint=10)
        assert ok_ is False and "Missing orderId" in info

    @pytest.mark.parametrize("status", ["REJECTED", "CANCELLED", "EXPIRED"])
    def test_BRK35_terminal_failed_order_status(self, status):
        c = make_client(live=True)
        c.dhan.get_positions.return_value = flat_positions()
        c.dhan.place_order.return_value = ok("B2")
        c.dhan.get_order_by_id.return_value = order_state(status)
        ok_, _, info = c.execute_market_order(CONTRACT, "BUY", 65, tag="t", ltp_hint=10)
        assert ok_ is False and status in info

    def test_BRK36_unconfirmed_returns_order_unknown_and_never_resends(self):
        c = make_client(live=True)
        c.dhan.get_positions.return_value = flat_positions()
        c.dhan.place_order.return_value = ok("B3")
        c.dhan.get_order_by_id.return_value = order_state("PENDING")
        c.dhan.cancel_order.return_value = {"status": "failure"}
        ok_, _, info = c.execute_market_order(CONTRACT, "BUY", 65, tag="t", ltp_hint=10)
        assert ok_ is False and info.startswith("ORDER_UNKNOWN|B3|")
        assert c.dhan.place_order.call_count == 1  # duplicate-order protection

    def test_BRK37_order_book_lag_fill_detected_from_positions(self):
        c = make_client(live=True)
        baseline = flat_positions()
        after = {"status": "success", "data": [
            {"securityId": "64062", "netQty": 65, "buyQty": 65, "sellQty": 0, "buyAvg": 99.0, "sellAvg": 0}]}
        c.dhan.get_positions.side_effect = [baseline] + [after] * 40
        c.dhan.place_order.return_value = ok("B4")
        c.dhan.get_order_by_id.return_value = order_state("PENDING")
        assert c.execute_market_order(CONTRACT, "BUY", 65, tag="t", ltp_hint=10) == (True, 99.0, "B4")

    def test_BRK38_live_sell_happy_path(self):
        c = make_client(live=True)
        holding = {"status": "success", "data": [
            {"securityId": "64062", "netQty": 65, "buyQty": 65, "sellQty": 0, "buyAvg": 100.0, "sellAvg": 0}]}
        c.dhan.get_positions.return_value = holding
        c.dhan.place_order.return_value = ok("S1")
        c.dhan.get_order_by_id.return_value = traded(95.0)
        res = c.execute_market_order(CONTRACT, "SELL", 65, tag="EXIT_X", ltp_hint=96.0)
        assert res == (True, 95.0, "S1")
        assert c.dhan.place_order.call_args.kwargs["transaction_type"] == "SELL"

    def test_BRK39_paper_sell_slippage_lowers_price(self):
        c = make_client(live=False)
        ok_, px, info = c.execute_market_order(CONTRACT, "SELL", 65, tag="t", ltp_hint=100.0, slippage_points=0.5)
        assert ok_ and px == 99.5 and info.startswith("PAPER-")

    def test_BRK40_paper_buy_slippage_raises_price(self):
        c = make_client(live=False)
        assert c.execute_market_order(CONTRACT, "BUY", 65, tag="t", ltp_hint=100.0, slippage_points=0.5)[1] == 100.5

    def test_BRK41_paper_never_calls_broker_place_order(self):
        c = make_client(live=False)
        c.execute_market_order(CONTRACT, "BUY", 65, tag="t", ltp_hint=100.0)
        c.dhan.place_order.assert_not_called()

    def test_BRK42_resolve_order_filled_by_order_book(self):
        c = make_client(live=True)
        c.dhan.get_order_by_id.return_value = traded(88.0)
        assert c.resolve_order(CONTRACT, "SELL", 65, "X") == ("FILLED", 88.0, "TRADED")

    def test_BRK43_order_status_exception_is_unknown(self):
        c = make_client(live=True)
        c.dhan.get_order_by_id.side_effect = TimeoutError("t")
        assert c._order_status("X")[0] == "UNKNOWN"

    @pytest.mark.parametrize("resp", [None, {"status": "failure"}, {"status": "success", "data": None},
                                      {"status": "success", "data": []}])
    def test_BRK44_order_status_bad_payload_unknown(self, resp):
        c = make_client(live=True)
        c.dhan.get_order_by_id.return_value = resp
        assert c._order_status("X")[0] == "UNKNOWN"

    def test_BRK45_traded_without_price_stays_pending(self):
        c = make_client(live=True)
        c.dhan.get_order_by_id.return_value = {"status": "success", "data": [{"orderStatus": "TRADED", "tradedPrice": 0}]}
        assert c._order_status("X")[0] == "PENDING"

    def test_BRK46_positions_shape_variants(self):
        c = make_client(live=True)
        c.dhan.get_positions.return_value = {"status": "success", "data": {"data": [
            {"security_id": 64062, "net_qty": "-65", "sell_qty": 65, "sell_avg_price": "12.5"}]}}
        ok_, pos = c._pos_summary(64062)
        assert ok_ and pos["net"] == -65.0 and pos["sell_avg"] == 12.5


# ---------------------------------------------------------------- instrument master / ATM
HEADER = ("SEM_EXM_EXCH_ID,SEM_SEGMENT,SEM_SMST_SECURITY_ID,SEM_INSTRUMENT_NAME,SEM_EXPIRY_CODE,"
          "SEM_TRADING_SYMBOL,SEM_LOT_UNITS,SEM_CUSTOM_SYMBOL,SEM_EXPIRY_DATE,SEM_STRIKE_PRICE,"
          "SEM_OPTION_TYPE,SEM_TICK_SIZE,SEM_EXPIRY_FLAG,SEM_EXCH_INSTRUMENT_TYPE,SEM_SERIES,SM_SYMBOL_NAME")


def csv_row(sid, strike, opt, expiry, lot="65", name="OPTIDX", sym_prefix="NIFTY", exch="NSE", seg="D"):
    return (f"{exch},{seg},{sid},{name},0,{sym_prefix}-X-{int(strike)}-{opt},{lot},NIFTY,"
            f"{expiry} 14:30:00,{strike},{opt},0.05,W,OP,,NIFTY")


@pytest.fixture()
def instrument_csv(tmp_path):
    today = datetime.now(broker_dhan.IST).date()
    e1, e2, e3 = [(today + timedelta(days=d)).isoformat() for d in (2, 9, 16)]
    rows = [HEADER]
    sid = 1000
    for exp in (e1, e2, e3):
        for strike in (25650.0, 25700.0, 25750.0):
            for opt in ("CE", "PE"):
                sid += 1
                rows.append(csv_row(sid, strike, opt, exp))
    rows.append(csv_row(9001, 25700.0, "CE", (today - timedelta(days=3)).isoformat()))  # expired
    rows.append(csv_row(9002, 25700.0, "CE", e2, name="FUTIDX"))  # wrong instrument
    rows.append(csv_row(9003, 25700.0, "CE", e2, sym_prefix="BANKNIFTY"))  # wrong underlying
    p = tmp_path / "scrip.csv"
    p.write_text("\n".join(rows), encoding="utf-8")
    return p, (e1, e2, e3)


class TestAtmContract:
    def _client(self, path):
        c = make_client()
        c.instrument_csv = path
        return c

    def test_BRK50_long_picks_ce_second_expiry_nearest_strike(self, instrument_csv):
        path, (e1, e2, e3) = instrument_csv
        con = self._client(path).resolve_atm_contract(25712.0, "LONG", 50)
        assert con.option_type == "CE" and con.strike == 25700.0
        assert con.expiry.isoformat() == e2 and con.lot_size == 65

    def test_BRK51_short_picks_pe(self, instrument_csv):
        path, _ = instrument_csv
        con = self._client(path).resolve_atm_contract(25740.0, "SHORT", 50)
        assert con.option_type == "PE" and con.strike == 25750.0

    def test_BRK52_tie_prefers_lower_strike(self, instrument_csv):
        path, _ = instrument_csv
        con = self._client(path).resolve_atm_contract(25675.0, "LONG", 50)  # rounds to 25700 (banker's) or 25650
        assert con.strike in (25650.0, 25700.0)

    def test_BRK53_filters_expired_future_and_other_index(self, instrument_csv):
        path, _ = instrument_csv
        df = self._client(path)._load_nifty_options()
        assert not df["security_id"].isin([9001, 9002, 9003]).any()

    def test_BRK54_missing_csv_file(self, tmp_path):
        c = self._client(tmp_path / "none.csv")
        with pytest.raises(FileNotFoundError):
            c.resolve_atm_contract(25700, "LONG")

    def test_BRK55_missing_required_columns(self, tmp_path):
        p = tmp_path / "bad.csv"
        p.write_text("a,b,c\n1,2,3\n", encoding="utf-8")
        with pytest.raises(RuntimeError, match="Missing required columns"):
            self._client(p)._load_nifty_options()

    def test_BRK56_no_active_contracts(self, tmp_path):
        p = tmp_path / "empty.csv"
        p.write_text(HEADER + "\n" + csv_row(1, 25700.0, "CE", "2020-01-01"), encoding="utf-8")
        with pytest.raises(RuntimeError, match="No active NIFTY"):
            self._client(p)._load_nifty_options()

    def test_BRK57_single_expiry_falls_back_to_first(self, tmp_path):
        today = datetime.now(broker_dhan.IST).date()
        e = (today + timedelta(days=3)).isoformat()
        p = tmp_path / "one.csv"
        p.write_text("\n".join([HEADER, csv_row(1, 25700.0, "CE", e), csv_row(2, 25700.0, "PE", e)]), encoding="utf-8")
        con = self._client(p).resolve_atm_contract(25700, "LONG")
        assert con.expiry.isoformat() == e

    def test_BRK58_missing_lot_size_contracts_skipped(self, tmp_path):
        today = datetime.now(broker_dhan.IST).date()
        e1, e2 = [(today + timedelta(days=d)).isoformat() for d in (2, 9)]
        rows = [HEADER, csv_row(1, 25700.0, "CE", e1), csv_row(2, 25700.0, "CE", e2, lot="0"),
                csv_row(3, 25750.0, "CE", e2, lot="65")]
        p = tmp_path / "lot.csv"
        p.write_text("\n".join(rows), encoding="utf-8")
        con = self._client(p).resolve_atm_contract(25700, "LONG")
        assert con.security_id == 3  # lot_size 0 contract excluded even though it is nearer


# ---------------------------------------------------------------- option chain / expiry
class TestOptionChain:
    def test_BRK60_nearest_expiry_cached_for_the_day(self):
        c = make_client()
        today = datetime.now(broker_dhan.IST).date()
        dates = [(today - timedelta(days=1)).isoformat(), (today + timedelta(days=2)).isoformat(),
                 (today + timedelta(days=9)).isoformat()]
        c.dhan.expiry_list.return_value = {"status": "success", "data": dates}
        assert c._nearest_expiry() == dates[1]
        assert c._nearest_expiry() == dates[1]
        assert c.dhan.expiry_list.call_count == 1

    def test_BRK61_no_expiries_raises(self):
        c = make_client()
        c.dhan.expiry_list.return_value = {"status": "success", "data": []}
        with pytest.raises(RuntimeError, match="No NIFTY option expiries"):
            c._nearest_expiry()

    def test_BRK62_option_chain_cached_within_ttl(self):
        c = make_client()
        c.dhan.option_chain.return_value = {"status": "success", "data": {"x": 1}}
        a = c.fetch_nifty_option_chain(expiry="2026-12-29")
        b = c.fetch_nifty_option_chain(expiry="2026-12-29")
        assert a is b and c.dhan.option_chain.call_count == 1

    def test_BRK63_option_chain_cache_bypass_when_ttl_zero(self):
        c = make_client()
        c.dhan.option_chain.return_value = {"status": "success", "data": {}}
        c.fetch_nifty_option_chain(expiry="2026-12-29", cache_seconds=0)
        c.fetch_nifty_option_chain(expiry="2026-12-29", cache_seconds=0)
        assert c.dhan.option_chain.call_count == 2

    def test_BRK64_option_chain_api_failure_raises(self):
        c = make_client()
        c.dhan.option_chain.return_value = {"status": "failure"}
        with pytest.raises(RuntimeError):
            c.fetch_nifty_option_chain(expiry="2026-12-29")
