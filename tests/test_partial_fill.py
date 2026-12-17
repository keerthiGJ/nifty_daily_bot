"""Partial-fill handling tests (P0). Broker mocked; no network/real orders."""

from __future__ import annotations

from pathlib import Path
from unittest import mock

import pytest

from bot import broker_dhan
from bot.broker_dhan import DhanClient, OptionContract
from bot.order_state import OrderRecord, OrderState, parse_partial_info
from tests.test_broker import CONTRACT, make_client

pytestmark = pytest.mark.usefixtures()


@pytest.fixture(autouse=True)
def no_sleep(monkeypatch):
    monkeypatch.setattr(broker_dhan.time, "sleep", lambda s: None)


def _flat_positions():
    return {"status": "success", "data": []}


# ---- order_state unit tests ----
def test_order_state_partial_transition():
    rec = OrderRecord(order_id="O1", side="BUY", trading_symbol="NIFTY", security_id=1,
                      requested_qty=65)
    assert rec.state == OrderState.CREATED
    rec.transition(OrderState.SUBMITTED)
    rec.apply_fill(30, 100.0)
    assert rec.state == OrderState.PARTIALLY_FILLED
    assert rec.filled_qty == 30
    assert rec.remaining_qty == 35
    rec.apply_fill(65, 101.0)
    assert rec.state == OrderState.FILLED
    assert rec.remaining_qty == 0


def test_parse_partial_info():
    assert parse_partial_info("PARTIAL|OID7|30") == ("OID7", 30)
    assert parse_partial_info("PAPER-1") is None
    assert parse_partial_info("ORDER_UNKNOWN|X|y") is None


# ---- broker partial fill detection ----
def test_broker_partial_buy_detected():
    c = make_client(live=True)
    c.dhan.get_positions.return_value = _flat_positions()
    c.dhan.place_order.return_value = {"status": "success", "data": {"orderId": "OID1"}}
    # order status returns TRADED with full price; get_order_by_id returns partial tradedQty
    c.dhan.get_order_by_id.return_value = {
        "status": "success", "data": [{"orderStatus": "TRADED", "tradedPrice": 100.0,
                                        "tradedQty": 30, "quantity": 65}]}
    ok, px, info = c.execute_market_order(CONTRACT, side="BUY", quantity=65, tag="ENT")
    assert ok is True
    assert info.startswith("PARTIAL|OID1|30")
    assert px == 100.0


def test_order_filled_qty_parser():
    c = make_client(live=True)
    c.dhan.get_order_by_id.return_value = {
        "status": "success", "data": [{"orderStatus": "TRADED", "tradedPrice": 100.0,
                                       "tradedQty": 40, "quantity": 65}]}
    filled, req = c._order_filled_qty("OIDX")
    assert filled == 40 and req == 65


def test_order_filled_qty_bad_response():
    c = make_client(live=True)
    c.dhan.get_order_by_id.return_value = {"status": "failure"}
    assert c._order_filled_qty("OIDX") == (0, 0)
