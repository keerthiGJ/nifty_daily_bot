"""End-to-end tests of bot.main.main() with a fake broker, fake clock and scripted strategy engines.

The whole trading day is simulated in milliseconds: time.sleep advances a virtual clock, the broker is an
in-memory fake, strategy engines return scripted decisions. Everything else (state file, journal CSV,
kill-switches, filters, order reconciliation, alerts, square-off) is the REAL production code.

Test IDs: E2E-*.
"""
from __future__ import annotations

import csv
import json
import types
from datetime import date, datetime, timedelta
from pathlib import Path
from unittest import mock
from zoneinfo import ZoneInfo

import pandas as pd
import pytest

from bot import main
from bot.broker_dhan import OptionContract
from bot.costs import net_trade_pnl, paper_fill_price
from bot.state_manager import OpenPosition, StateManager
from bot.strategies import BollingerBandsEngine, ORBEngine, RenkoEngine, TradeDecision

IST = ZoneInfo("Asia/Kolkata")

THU = date(2026, 12, 17)   # Renko day
WED = date(2026, 12, 16)   # Bollinger day
SAT = date(2026, 12, 19)   # weekend


def at(day: date, hh: int, mm: int, ss: int = 0) -> datetime:
    return datetime(day.year, day.month, day.day, hh, mm, ss, tzinfo=IST)


ENTER_LONG = TradeDecision(action="ENTER_LONG", entry_underlying=24000.0, stop_underlying=23990.0)
ENTER_SHORT = TradeDecision(action="ENTER_SHORT", entry_underlying=24000.0, stop_underlying=24010.0)
HOLD = TradeDecision(action="HOLD")


def exit_(reason="SIGNAL_EXIT"):
    return TradeDecision(action="EXIT", exit_reason=reason)


# ------------------------------------------------------------------ virtual world
class Clock:
    def __init__(self, start: datetime, step: float = 30.0):
        self.now = start
        self.mono = 1000.0
        self.step = step
        self.sleeps = 0
        self.now_calls = 0
        self.calls_since_sleep = 0
        self.sleep_hook = None

    def sleep(self, _s):
        self.sleeps += 1
        self.calls_since_sleep = 0
        if self.sleeps > 20000:
            raise AssertionError("runaway loop: too many sleeps")
        self.now += timedelta(seconds=self.step)
        self.mono += self.step
        if self.sleep_hook:
            self.sleep_hook(self)


def fake_datetime_cls(clock: Clock):
    class FakeDT(datetime):
        @classmethod
        def now(cls, tz=None):
            clock.now_calls += 1
            clock.calls_since_sleep += 1
            if clock.calls_since_sleep > 300:
                raise AssertionError("runaway loop: busy-spinning without ever sleeping")
            return clock.now if tz is None else clock.now.astimezone(tz)

    return FakeDT


class FakeBroker:
    def __init__(self, clock: Clock, live: bool = False):
        self.clock = clock
        self.live = live
        self.constructed = 0
        self.spot = 24000.0
        self.opt_ltp = lambda now: 100.0
        self.bid_ask = (100.0, 100.5)
        self.validate_error: Exception | None = None
        self.ohlc_error: Exception | None = None
        self.ohlc_lag_min = 0
        self.exec_script = {"BUY": [], "SELL": []}
        self.resolve_script: list[tuple] = []
        self.cancel_sl_result = ("CANCELLED", 0.0, "")
        self.place_sl_result = (True, "SL-1")
        self.sl_placed: list[dict] = []
        self.sl_cancelled: list[str] = []
        self.orders: list[dict] = []
        self.fetch_times: list[datetime] = []
        self.contract_expiry = date(2026, 12, 29)

    # --- session
    def validate_session(self):
        if self.validate_error:
            raise self.validate_error

    # --- data
    def fetch_nifty_1m_ohlc(self, lookback_days=4):
        self.fetch_times.append(self.clock.now)
        if self.ohlc_error:
            raise self.ohlc_error
        end = self.clock.now.replace(tzinfo=None, second=0, microsecond=0) - timedelta(minutes=self.ohlc_lag_min)
        rows = []
        for i in range(30):
            t = end - timedelta(minutes=29 - i)
            rows.append({"timestamp": t, "open": self.spot, "high": self.spot + 1, "low": self.spot - 1, "close": self.spot})
        return pd.DataFrame(rows)

    def get_ltp(self, segment, security_id):
        if segment == "IDX_I":
            return self.spot
        return self.opt_ltp(self.clock.now)

    def get_bid_ask(self, segment, security_id):
        return self.bid_ask

    def get_positions(self):
        # Default: no open broker positions (flat book).
        return {"status": "success", "data": []}

    def resolve_atm_contract(self, spot, direction, strike_step=50):
        opt = "CE" if direction == "LONG" else "PE"
        return OptionContract(security_id=64062 if opt == "CE" else 64063,
                              trading_symbol=f"NIFTY-Dec2026-24000-{opt}", strike=24000.0,
                              option_type=opt, expiry=self.contract_expiry, lot_size=65)

    # --- orders
    def execute_market_order(self, contract, side, quantity, tag, ltp_hint=0.0, slippage_points=0.0):
        self.orders.append({"side": side, "qty": quantity, "tag": tag, "time": self.clock.now,
                            "symbol": contract.trading_symbol})
        q = self.exec_script[side]
        if q:
            return q.pop(0)
        ltp = ltp_hint if ltp_hint > 0 else self.opt_ltp(self.clock.now)
        if ltp <= 0:
            return False, 0.0, "Paper fill skipped: option LTP unavailable"
        return True, paper_fill_price(ltp, side, slippage_points), f"ORD-{len(self.orders)}"

    def resolve_order(self, contract, side, quantity, order_id, allow_cancel=False):
        if self.resolve_script:
            return self.resolve_script.pop(0)
        return ("UNKNOWN", 0.0, "still unknown")

    def place_protective_sl(self, contract, quantity, trigger_price, tag="SL"):
        self.sl_placed.append({"qty": quantity, "trigger": trigger_price, "tag": tag})
        return self.place_sl_result

    def cancel_protective_sl(self, order_id):
        self.sl_cancelled.append(order_id)
        return self.cancel_sl_result

    def sides(self):
        return [o["side"] for o in self.orders]


def scripted(base, queue=(), default=HOLD, hook=None):
    class S(base):
        calls: list = []

        def evaluate(self, ohlc_1m, **kw):
            S.calls.append(dict(kw))
            if hook:
                hook(len(S.calls), kw, self)
            return S.queue.pop(0) if S.queue else S.default

    S.calls = []
    S.queue = list(queue)
    S.default = default
    return S


class Harness:
    def __init__(self, tmp_path: Path, monkeypatch):
        self.tmp = tmp_path
        self.mp = monkeypatch
        self.state_path = tmp_path / "state.json"
        self.journal = tmp_path / "journal.csv"
        self.alerts: list[tuple[str, str]] = []
        self.stop_on: set[str] = set()
        self.clock = Clock(at(THU, 9, 30))
        self.broker = FakeBroker(self.clock)
        self.engines = {}
        for k, v in {
            "STATE_FILE": str(self.state_path),
            "POLL_SECONDS": "2",
            "OHLC_POLL_SECONDS": "5",
            "PAPER_PF_FILTER_ENABLED": "false",
            "PAPER_OI_FILTER_ENABLED": "false",
            "EVENT_CALENDAR_FILE": str(tmp_path / "no_events.json"),
            "LIVE_TRADING": "false",
            "BROKER_SL_ENABLED": "false",
            "RENKO_MAX_LOSS": "5500", "BOLLINGER_MAX_LOSS": "3500", "ORB_MAX_LOSS": "3500",
            "DAILY_TOTAL_MAX_LOSS": "3000",
            "RENKO_LOTS": "1", "BOLLINGER_LOTS": "1", "ORB_LOTS": "1",
        }.items():
            monkeypatch.setenv(k, v)
        monkeypatch.setattr(main, "TRADE_JOURNAL_FILE", self.journal)
        monkeypatch.setattr(main, "STOP_FLAG_FILE", tmp_path / "stop.flag")
        monkeypatch.setattr(main, "LOCK_FILE", tmp_path / "bot.lock")
        monkeypatch.setattr(main, "STOP_REQUESTED", False)
        monkeypatch.setattr(main, "STRATEGY_MODE", "RENKO_BB")
        monkeypatch.setattr(main, "_acquire_instance_lock", lambda: True)
        monkeypatch.setattr(main, "send_alert", self._alert)
        monkeypatch.setattr(main, "signal", types.SimpleNamespace(signal=lambda *a, **k: None, SIGINT=2, SIGTERM=15))

    def _alert(self, title, body=""):
        self.alerts.append((title, body))
        if title in self.stop_on:
            main.STOP_REQUESTED = True

    # -- configuration helpers
    def env(self, **kw):
        for k, v in kw.items():
            self.mp.setenv(k, str(v))

    def start(self, day: date, hh: int, mm: int, ss: int = 0):
        self.clock.now = at(day, hh, mm, ss)

    def live(self):
        # Arm all three live-gate factors (config.resolve_live_trading):
        # env + exact confirm phrase + today's confirmation file.
        from datetime import datetime as _dt
        from zoneinfo import ZoneInfo as _ZI
        flag = self.tmp / "live_trading_enabled.flag"
        flag.write_text(
            f"ENABLE_LIVE_TRADING {_dt.now(_ZI('Asia/Kolkata')).date().isoformat()}\n",
            encoding="utf-8",
        )
        self.env(LIVE_TRADING="true",
                 LIVE_TRADING_CONFIRM="I_UNDERSTAND_REAL_MONEY",
                 LIVE_CONFIRMATION_FILE=str(flag))
        self.broker.live = True

    def renko(self, queue=(), default=HOLD, hook=None):
        self.engines["RenkoEngine"] = scripted(RenkoEngine, queue, default, hook)
        return self.engines["RenkoEngine"]

    def bb(self, queue=(), default=HOLD, hook=None):
        self.engines["BollingerBandsEngine"] = scripted(BollingerBandsEngine, queue, default, hook)
        return self.engines["BollingerBandsEngine"]

    def orb(self, queue=(), default=HOLD, hook=None):
        self.engines["ORBEngine"] = scripted(ORBEngine, queue, default, hook)
        return self.engines["ORBEngine"]

    def seed(self, day=THU, *, position: OpenPosition | None = None, realized=0.0, halted="", trades=0, engine_state=None):
        sm = StateManager(self.state_path, day.isoformat())
        sm.state.realized_pnl = realized
        sm.state.halted_reason = halted
        sm.state.trades_completed = trades
        if engine_state:
            sm.state.engine_state = engine_state
        sm._save(sm.state)
        if position is not None:
            sm.set_open_position(position)

    def run(self):
        FakeDT = fake_datetime_cls(self.clock)
        fake_time = types.SimpleNamespace(sleep=self.clock.sleep, monotonic=lambda: self.clock.mono)

        def factory(**kw):
            self.broker.constructed += 1
            return self.broker

        patches = [
            mock.patch.object(main, "datetime", FakeDT),
            mock.patch.object(main, "time", fake_time),
            mock.patch.object(main, "DhanClient", factory),
        ]
        for name, cls in self.engines.items():
            patches.append(mock.patch.object(main, name, cls))
        for p in patches:
            p.start()
        try:
            main.main()
        finally:
            for p in reversed(patches):
                p.stop()

    # -- result helpers
    def state(self) -> dict:
        return json.loads(self.state_path.read_text(encoding="utf-8"))

    def trades(self) -> list[dict]:
        if not self.journal.is_file():
            return []
        with self.journal.open(newline="", encoding="utf-8") as fh:
            return list(csv.DictReader(fh))

    def alert_titles(self) -> list[str]:
        return [t for t, _ in self.alerts]


def long_pos(**kw) -> OpenPosition:
    d = dict(strategy="Renko", direction="LONG", option_type="CE", trading_symbol="NIFTY-Dec2026-24000-CE",
             security_id=64062, strike=24000.0, expiry="2026-12-29", lots=1, lot_size=65, quantity=65,
             entry_option_price=100.0, entry_underlying=24000.0, stop_underlying=23990.0, target_underlying=0.0,
             entry_time="09:25:00", order_id="PAPER-1")
    d.update(kw)
    return OpenPosition(**d)


@pytest.fixture()
def h(tmp_path, monkeypatch):
    return Harness(tmp_path, monkeypatch)


# ====================================================================== day lifecycle
class TestDayLifecycle:
    def test_E2E01_weekend_exits_without_connecting(self, h):
        h.start(SAT, 9, 30)
        h.run()
        assert h.broker.constructed == 0 and h.broker.orders == [] and h.trades() == []

    def test_E2E02_full_winning_trade_entry_to_exit(self, h):
        h.broker.opt_ltp = lambda now: 100.0 if now < at(THU, 9, 31) else 110.0
        eng = h.renko([ENTER_LONG, HOLD, exit_("SIGNAL_EXIT")])
        h.run()

        assert h.broker.sides() == ["BUY", "SELL"]
        assert [o["qty"] for o in h.broker.orders] == [65, 65]
        t = h.trades()
        assert len(t) == 1
        row = t[0]
        gross, charges, net = net_trade_pnl(100.5, 109.5, 65)
        assert row["strategy"] == "Renko" and row["direction"] == "LONG"
        assert float(row["entry_option_price"]) == 100.5 and float(row["exit_option_price"]) == 109.5
        assert float(row["gross_pnl"]) == gross and float(row["charges"]) == charges and float(row["pnl"]) == net
        assert row["exit_reason"] == "SIGNAL_EXIT" and row["session_date"] == "2026-12-17"
        st = h.state()
        assert st["open_position"] is None and st["trades_completed"] == 1 and st["realized_pnl"] == net
        assert st["engine_state"]["renko"]["previous_trade_direction"] == "LONG"
        titles = h.alert_titles()
        for want in ("Bot started", "Trade entered", "Trade exited", "EOD summary"):
            assert want in titles
        assert eng.calls[0]["is_open"] is False and eng.calls[1]["is_open"] is True

    def test_E2E03_losing_trade_records_negative_net_and_charges(self, h):
        h.broker.opt_ltp = lambda now: 100.0 if now < at(THU, 9, 31) else 90.0
        h.renko([ENTER_LONG, HOLD, exit_("STOP")])
        h.run()
        row = h.trades()[0]
        assert float(row["pnl"]) < float(row["gross_pnl"]) < 0 and row["exit_reason"] == "STOP"

    def test_E2E04_position_entry_fields_persisted(self, h):
        h.renko([ENTER_LONG])
        # Entry cutoffs must precede the (simulated early) square-off:
        # config now rejects last-entry after square-off at startup.
        h.env(SQUARE_OFF_TIME="09:31", LAST_ENTRY_TIME="09:31", PAPER_LAST_ENTRY_TIME="09:31")
        h.run()  # EOD flatten closes it; verify what was stored through the order tags + journal
        assert h.broker.orders[0]["tag"].startswith("ENT_Renko")
        assert h.broker.orders[0]["symbol"].endswith("-CE")
        assert h.trades()[0]["trading_symbol"] == "NIFTY-Dec2026-24000-CE"

    def test_E2E05_open_position_fields_in_state_while_open(self, h):
        seen = {}

        def hook(n, kw, eng):
            if n == 2:
                seen.update(h.state()["open_position"])
                main.STOP_REQUESTED = True

        h.renko([ENTER_LONG], hook=hook)
        h.run()
        assert seen["direction"] == "LONG" and seen["option_type"] == "CE" and seen["quantity"] == 65
        assert seen["entry_option_price"] == 100.5 and seen["stop_underlying"] == 23990.0
        assert seen["strategy"] == "Renko" and seen["expiry"] == "2026-12-29"

    def test_E2E06_lots_multiply_quantity(self, h):
        h.env(RENKO_LOTS=3)
        h.renko([ENTER_LONG, HOLD, exit_()])
        h.run()
        assert [o["qty"] for o in h.broker.orders] == [195, 195]

    def test_E2E07_waits_for_trading_start(self, h):
        h.start(THU, 9, 0)
        h.renko([ENTER_LONG, HOLD, exit_()])
        h.run()
        assert h.broker.fetch_times and min(h.broker.fetch_times) >= at(THU, 9, 20)
        assert h.broker.orders[0]["time"] >= at(THU, 9, 20)

    def test_E2E08_wednesday_uses_bollinger_engine(self, h):
        h.start(WED, 9, 30)
        h.env(BOLLINGER_LOTS=2)
        bb = h.bb([ENTER_LONG, HOLD, exit_("TARGET")])
        rk = h.renko([ENTER_LONG])
        h.run()
        assert rk.calls == [] and len(bb.calls) >= 3
        assert h.broker.orders[0]["qty"] == 130 and h.broker.orders[0]["tag"].startswith("ENT_Bollin")
        row = h.trades()[0]
        assert row["strategy"] == "BollingerBands" and row["exit_reason"] == "TARGET"
        assert h.state()["engine_state"]["bb"] is not None

    def test_E2E09_orb_sched_mode_runs_orb_and_skips_wednesday(self, h, monkeypatch):
        monkeypatch.setattr(main, "STRATEGY_MODE", "ORB_SCHED")
        h.start(WED, 9, 30)
        h.run()
        assert h.broker.constructed == 0  # NO_TRADE_DAY

        h2_clock = h.clock
        h2_clock.now = at(THU, 10, 0)
        orb = h.orb([ENTER_LONG, HOLD, exit_("TARGET")])
        h.run()
        assert len(orb.calls) >= 3 and h.trades()[0]["strategy"] == "ORB"

    def test_E2E10_rr_armed_update_is_persisted(self, h):
        armed = TradeDecision(action="HOLD", rr_armed=True)
        seen = {}

        def hook(n, kw, eng):
            if n == 3:
                seen["rr"] = h.state()["open_position"]["rr_armed"]
                main.STOP_REQUESTED = True

        h.renko([ENTER_LONG, armed, HOLD], hook=hook)
        h.run()
        assert seen["rr"] is True

    def test_E2E11_paper_mirrors_live_second_trade_blocked(self, h):
        # Paper limits mirror live (audit P1/P2): 1 completed trade/day.
        h.renko([ENTER_LONG, exit_(), ENTER_LONG, exit_()], default=ENTER_LONG)
        h.run()
        assert len(h.trades()) == 1 and h.broker.sides() == ["BUY", "SELL"]

    def test_E2E12_live_mode_blocks_second_trade(self, h):
        h.live()
        h.broker.exec_script["BUY"] = [(True, 100.0, "B1"), (True, 100.0, "B2")]
        h.broker.exec_script["SELL"] = [(True, 105.0, "S1"), (True, 105.0, "S2")]
        h.renko([ENTER_LONG, exit_()], default=ENTER_LONG)
        h.run()
        assert h.broker.sides() == ["BUY", "SELL"] and len(h.trades()) == 1


# ====================================================================== square-off / restart / shutdown
class TestSquareOffRestartShutdown:
    def test_E2E20_eod_squareoff_closes_open_position_at_1515(self, h):
        h.start(THU, 14, 0)
        h.seed(position=long_pos())
        h.broker.opt_ltp = lambda now: 105.0
        h.renko()
        h.run()
        sells = [o for o in h.broker.orders if o["side"] == "SELL"]
        assert len(sells) == 1 and sells[0]["time"] >= at(THU, 15, 15)
        assert [o for o in h.broker.orders if o["side"] == "BUY"] == []
        row = h.trades()[0]
        assert row["exit_reason"] == "EOD_SQUARE_OFF"
        st = h.state()
        assert st["open_position"] is None and st["halted_reason"] == "EOD_SQUARE_OFF"

    def test_E2E21_restart_recovers_open_position_and_exits_on_signal(self, h):
        h.start(THU, 11, 0)
        h.seed(position=long_pos(rr_armed=True), trades=0)
        eng = h.renko([exit_("RR_RED_CANDLE")])
        h.run()
        first = eng.calls[0]
        assert first["is_open"] is True and first["direction"] == "LONG" and first["rr_armed"] is True
        assert first["stop_underlying"] == 23990.0
        assert h.trades()[0]["exit_reason"] == "RR_RED_CANDLE"
        assert "BUY" not in h.broker.sides()  # recovered position must not be re-bought

    def test_E2E22_restart_restores_engine_state(self, h):
        h.start(THU, 11, 0)
        h.seed(engine_state={"renko": {"ce_pullback_ema9": True, "ce_pullback_ema21": False,
                                       "pe_pullback_ema9": False, "pe_pullback_ema21": True,
                                       "previous_trade_direction": "SHORT"},
                             "bb": {"entry_bar_ts": "2026-12-17 10:55:00", "exit_bar_ts": ""}})
        seen = {}

        def hook(n, kw, eng):
            if n == 1:
                s = eng._signal_state
                seen.update(prev=s.previous_trade_direction, ce9=s.ce_pullback_ema9, pe21=s.pe_pullback_ema21)

        h.renko(hook=hook)
        h.run()
        assert seen == {"prev": "SHORT", "ce9": True, "pe21": True}

    def test_E2E23_other_day_state_is_discarded(self, h):
        h.seed(day=THU - timedelta(days=1), position=long_pos(), realized=-9999.0, halted="DAILY_MAX_LOSS", trades=5)
        h.renko([ENTER_LONG, exit_()])
        h.run()
        assert h.state()["trades_completed"] == 1 and len(h.trades()) == 1  # fresh day, not halted

    def test_E2E24_shutdown_signal_flattens_open_position(self, h):
        def hook(n, kw, eng):
            if n == 2:
                main.STOP_REQUESTED = True

        h.renko([ENTER_LONG], hook=hook)
        h.run()
        assert h.broker.sides() == ["BUY", "SELL"]
        assert h.trades()[0]["exit_reason"] == "PROCESS_SHUTDOWN"
        assert h.state()["halted_reason"] == "PROCESS_SHUTDOWN"
        assert "EOD summary" in h.alert_titles()

    def test_E2E25_stop_flag_file_stops_loop(self, h):
        def hook(n, kw, eng):
            if n == 2:
                (h.tmp / "stop.flag").write_text("1")

        h.renko([ENTER_LONG], hook=hook)
        h.run()
        assert h.trades()[0]["exit_reason"] == "PROCESS_SHUTDOWN"
        assert not (h.tmp / "stop.flag").exists()  # consumed

    def test_E2E26_clean_day_without_trades_still_sends_summary(self, h):
        h.renko()
        h.run()
        assert h.trades() == [] and h.alert_titles()[-1] == "EOD summary"
        assert "trades=0" in h.alerts[-1][1] and "PAPER" in h.alerts[-1][1]


# ====================================================================== kill switches
class TestRiskKillSwitches:
    def test_E2E30_strategy_max_loss_flattens_and_halts(self, h):
        h.start(THU, 10, 0)
        h.env(DAILY_TOTAL_MAX_LOSS=100000)
        h.seed(position=long_pos())
        h.broker.opt_ltp = lambda now: 100.0 if now < at(THU, 10, 30) else 10.0  # -5850
        h.renko(default=ENTER_LONG)
        h.run()
        assert h.broker.sides() == ["SELL"]  # exactly one exit, never re-enters afterwards
        assert h.trades()[0]["exit_reason"] == "DAILY_MAX_LOSS"
        assert h.state()["halted_reason"] == "DAILY_MAX_LOSS"

    def test_E2E31_max_loss_not_triggered_just_inside_limit(self, h):
        h.start(THU, 10, 0)
        h.env(DAILY_TOTAL_MAX_LOSS=100000)
        h.seed(position=long_pos())
        h.broker.opt_ltp = lambda now: 100.0 - 5499.0 / 65  # -5499
        h.renko()
        h.run()
        assert [t["exit_reason"] for t in h.trades()] == ["EOD_SQUARE_OFF"]

    def test_E2E32_daily_total_loss_breaker_flattens_open_position(self, h):
        h.start(THU, 10, 0)
        h.env(RENKO_MAX_LOSS=100000)
        h.stop_on = {"Daily total loss limit hit"}  # end the day once the halt alert fires (see E2E35 for the spin bug)
        h.seed(position=long_pos())
        h.broker.opt_ltp = lambda now: 100.0 if now < at(THU, 10, 30) else 50.0  # -3250
        h.renko(default=ENTER_LONG)
        h.run()
        assert h.broker.sides() == ["SELL"]
        assert h.trades()[0]["exit_reason"] == "DAILY_TOTAL_MAX_LOSS"
        assert h.state()["halted_reason"] == "DAILY_TOTAL_MAX_LOSS"

    def test_E2E33_total_loss_includes_realized_pnl(self, h):
        h.start(THU, 10, 0)
        h.env(RENKO_MAX_LOSS=100000)
        h.stop_on = {"Daily total loss limit hit"}
        h.seed(position=long_pos(), realized=-2500.0, trades=1)
        h.broker.opt_ltp = lambda now: 100.0 if now < at(THU, 10, 30) else 92.0  # unrealized -520 -> total -3020
        h.renko()
        h.run()
        assert h.trades()[0]["exit_reason"] == "DAILY_TOTAL_MAX_LOSS"

    def test_E2E34_breaker_disabled_when_limit_zero(self, h):
        h.start(THU, 10, 0)
        h.env(RENKO_MAX_LOSS=100000, DAILY_TOTAL_MAX_LOSS=0)
        h.seed(position=long_pos())
        h.broker.opt_ltp = lambda now: 100.0 if now < at(THU, 10, 30) else 10.0
        h.renko()
        h.run()
        assert [t["exit_reason"] for t in h.trades()] == ["EOD_SQUARE_OFF"]

    def test_E2E35_realized_loss_halt_must_not_spin(self, h):
        h.start(THU, 10, 0)
        h.seed(realized=-3500.0, trades=1)
        h.renko(default=ENTER_LONG)
        h.run()
        assert h.alert_titles().count("Daily total loss limit hit") == 1
        assert h.broker.orders == []

    def test_E2E35b_default_limits_max_loss_exit_must_not_spin(self, h):
        h.start(THU, 10, 0)
        h.seed(position=long_pos())
        h.broker.opt_ltp = lambda now: 100.0 if now < at(THU, 10, 30) else 10.0
        h.renko()
        h.run()
        assert h.alert_titles().count("Daily total loss limit hit") <= 1

    def test_E2E36_after_halt_no_new_entries_paper(self, h):
        h.start(THU, 10, 0)
        h.seed(halted="DAILY_MAX_LOSS", trades=1)
        h.renko(default=ENTER_LONG)
        h.run()
        assert h.broker.orders == []

    def test_E2E37_ltp_outage_skips_mtm_and_alerts_after_5_min(self, h):
        h.start(THU, 10, 0)
        h.seed(position=long_pos())
        h.broker.opt_ltp = lambda now: 0.0 if now < at(THU, 10, 20) else 100.0
        h.renko()
        h.run()
        assert "LTP unavailable" in h.alert_titles()
        assert h.alert_titles().count("LTP unavailable") == 1  # alert is not repeated every loop
        assert [t["exit_reason"] for t in h.trades()] == ["EOD_SQUARE_OFF"]

    def test_E2E38_strategy_specific_loss_caps(self, h):
        # Bollinger position uses BOLLINGER_MAX_LOSS (3500), not RENKO_MAX_LOSS (huge here)
        h.start(WED, 10, 0)
        h.env(RENKO_MAX_LOSS=100000, DAILY_TOTAL_MAX_LOSS=100000, BOLLINGER_MAX_LOSS=3500)
        h.seed(day=WED, position=long_pos(strategy="BollingerBands"))
        h.broker.opt_ltp = lambda now: 100.0 if now < at(WED, 10, 30) else 40.0  # -3900
        h.bb()
        h.run()
        assert h.trades()[0]["exit_reason"] == "DAILY_MAX_LOSS"


# ====================================================================== entry filters
class TestEntryFilters:
    def test_E2E40_no_trade_window_blocks_entries_until_1300(self, h):
        h.start(THU, 12, 5)
        h.renko(default=ENTER_LONG)
        h.run()
        buys = [o for o in h.broker.orders if o["side"] == "BUY"]
        assert buys and buys[0]["time"] >= at(THU, 13, 0)

    def test_E2E41_late_entry_cutoff_blocks_entries(self, h):
        h.start(THU, 13, 35)
        h.renko(default=ENTER_LONG)
        h.run()
        assert h.broker.orders == []

    def test_E2E42_event_day_blocks_fresh_entries_and_alerts(self, h):
        cal = h.tmp / "events.json"
        cal.write_text(json.dumps({"2026-12-17": "RBI Policy"}), encoding="utf-8")
        h.env(EVENT_CALENDAR_FILE=cal)
        h.renko(default=ENTER_LONG)
        h.run()
        assert h.broker.orders == [] and "Event day skip" in h.alert_titles()

    def test_E2E43_event_day_does_not_block_exit_of_open_position(self, h):
        cal = h.tmp / "events.json"
        cal.write_text(json.dumps({"2026-12-17": "RBI Policy"}), encoding="utf-8")
        h.env(EVENT_CALENDAR_FILE=cal)
        h.start(THU, 11, 0)
        h.seed(position=long_pos())
        h.renko([exit_("SIGNAL_EXIT")])
        h.run()
        assert h.trades()[0]["exit_reason"] == "SIGNAL_EXIT"

    def test_E2E44_event_skip_can_be_disabled(self, h):
        cal = h.tmp / "events.json"
        cal.write_text(json.dumps({"2026-12-17": "RBI Policy"}), encoding="utf-8")
        h.env(EVENT_CALENDAR_FILE=cal, SKIP_EVENT_DAYS="false")
        h.renko([ENTER_LONG])
        h.run()
        assert "BUY" in h.broker.sides()

    def test_E2E45_wide_bid_ask_spread_skips_entry(self, h):
        h.broker.bid_ask = (100.0, 105.0)
        h.renko(default=ENTER_LONG)
        h.run()
        assert h.broker.orders == [] and "Entry skipped" in h.alert_titles()

    def test_E2E46_missing_quote_blocks_entry_paper_like_live(self, h):
        h.broker.bid_ask = (0.0, 0.0)
        h.renko(default=ENTER_LONG)
        h.run()
        assert h.broker.orders == []

    def test_E2E47_spread_guard_disabled_with_zero(self, h):
        h.env(MAX_BID_ASK_SPREAD=0)
        h.broker.bid_ask = (100.0, 500.0)
        h.renko([ENTER_LONG])
        h.run()
        assert "BUY" in h.broker.sides()

    def test_E2E48_paper_pf_filter_blocks_when_daily_data_unavailable(self, h):
        h.env(PAPER_PF_FILTER_ENABLED="true")
        h.broker.fetch_nifty_daily_ohlc = lambda days=60: (_ for _ in ()).throw(RuntimeError("api down"))
        h.renko(default=ENTER_LONG)
        h.run()
        assert h.broker.orders == [] and "PAPER PF filter skip" in h.alert_titles()

    def test_E2E49_paper_pf_filter_tightens_cutoff_to_0945(self, h):
        h.env(PAPER_PF_FILTER_ENABLED="true")
        # calm prior days -> filter allows trading
        days = pd.date_range(end=datetime(2026, 12, 16), periods=30, freq="B")
        daily = pd.DataFrame({"timestamp": days, "open": 24000.0, "high": 24050.0, "low": 23950.0, "close": 24000.0})
        h.broker.fetch_nifty_daily_ohlc = lambda days=60: daily
        h.start(THU, 9, 50)
        h.renko(default=ENTER_LONG)
        h.run()
        assert h.broker.orders == []  # 09:50 is past the 09:45 PAPER cutoff

    def test_E2E50_oi_filter_blocks_entry_when_chain_fetch_fails(self, h):
        h.env(PAPER_OI_FILTER_ENABLED="true")

        def boom():
            raise RuntimeError("chain down")

        h.broker.fetch_nifty_option_chain = boom
        h.renko(default=ENTER_LONG)
        h.run()
        assert h.broker.orders == [] and "PAPER OI filter skip" in h.alert_titles()

    def test_E2E51_vix_filter_blocks_entry_when_vix_high(self, h):
        h.env(VIX_FILTER_ENABLED="true", VIX_MAX="10", VIX_SECURITY_ID="13")
        h.renko(default=ENTER_LONG)
        h.run()
        assert h.broker.orders == [] and "VIX filter" in h.alert_titles()


# ====================================================================== data quality
class TestDataQuality:
    def test_E2E60_stale_market_data_never_evaluates_strategy(self, h):
        h.broker.ohlc_lag_min = 10
        eng = h.renko(default=ENTER_LONG)
        h.run()
        assert eng.calls == [] and h.broker.orders == []

    def test_E2E61_ohlc_api_outage_is_survived(self, h):
        h.broker.ohlc_error = TimeoutError("read timeout")
        eng = h.renko(default=ENTER_LONG)
        h.run()
        assert eng.calls == [] and h.broker.orders == [] and "EOD summary" in h.alert_titles()

    def test_E2E62_ohlc_recovers_after_outage(self, h):
        state = {"n": 0}
        real = h.broker.fetch_nifty_1m_ohlc

        def flaky(lookback_days=4):
            state["n"] += 1
            if state["n"] <= 5:
                raise TimeoutError("t")
            return real(lookback_days)

        h.broker.fetch_nifty_1m_ohlc = flaky
        h.renko([ENTER_LONG])
        h.run()
        assert "BUY" in h.broker.sides()

    def test_E2E63_open_position_exit_works_with_stale_data_blocked_but_eod_still_exits(self, h):
        h.start(THU, 14, 0)
        h.broker.ohlc_lag_min = 30
        h.seed(position=long_pos())
        eng = h.renko([exit_()])
        h.run()
        assert eng.calls == []  # strategy never ran on stale bars
        assert h.trades()[0]["exit_reason"] == "EOD_SQUARE_OFF"  # but the hard square-off still fired

    def test_E2E64_max_loss_check_runs_even_when_ohlc_api_is_down(self, h):
        h.start(THU, 10, 0)
        h.env(DAILY_TOTAL_MAX_LOSS=100000)
        h.broker.ohlc_error = TimeoutError("down")
        h.seed(position=long_pos())
        h.broker.opt_ltp = lambda now: 100.0 if now < at(THU, 10, 15) else 10.0
        h.renko()
        h.run()
        assert h.trades()[0]["exit_reason"] == "DAILY_MAX_LOSS"

    def test_E2E65_forming_bar_is_never_passed_to_strategy(self, h):
        seen = {}

        def hook(n, kw, eng):
            pass

        class Spy(RenkoEngine):
            def evaluate(self, ohlc_1m, **kw):
                seen.setdefault("last", ohlc_1m["timestamp"].max())
                seen.setdefault("now", h.clock.now)
                main.STOP_REQUESTED = True
                return HOLD

        h.engines["RenkoEngine"] = Spy
        h.run()
        assert seen["last"] <= seen["now"].replace(tzinfo=None, second=0) - timedelta(minutes=1)


# ====================================================================== order failures
class TestOrderFailures:
    def test_E2E70_entry_rejected_leaves_no_position_and_alerts(self, h):
        h.broker.exec_script["BUY"] = [(False, 0.0, "Order rejected: margin")] * 3
        h.renko([ENTER_LONG, ENTER_LONG, ENTER_LONG, HOLD])
        h.run()
        # Alert is rate-limited to once per 60s to avoid Telegram spam.
        assert h.alert_titles().count("Entry failed") == 1
        assert h.state()["open_position"] is None and h.trades() == []

    def test_E2E71_entry_retries_next_loop_after_failure(self, h):
        h.broker.exec_script["BUY"] = [(False, 0.0, "Order rejected")]
        h.renko([ENTER_LONG, ENTER_LONG, HOLD, exit_()])
        h.run()
        assert h.broker.sides() == ["BUY", "BUY", "SELL"] and len(h.trades()) == 1

    def test_E2E72_unknown_entry_resolved_filled_records_position(self, h):
        h.live()
        h.broker.exec_script["BUY"] = [(False, 0.0, "ORDER_UNKNOWN|OID7|unconfirmed")]
        h.broker.resolve_script = [("UNKNOWN", 0.0, "x"), ("FILLED", 101.0, "reconciled")]
        h.broker.exec_script["SELL"] = [(True, 103.0, "S1")]
        h.renko([ENTER_LONG, exit_()])
        h.run()
        assert h.broker.sides() == ["BUY", "SELL"]
        row = h.trades()[0]
        assert float(row["entry_option_price"]) == 101.0

    def test_E2E73_unknown_entry_resolved_failed_no_position(self, h):
        h.live()
        h.broker.exec_script["BUY"] = [(False, 0.0, "ORDER_UNKNOWN|OID8|unconfirmed")]
        h.broker.resolve_script = [("FAILED", 0.0, "cancelled")]
        h.renko([ENTER_LONG, HOLD])
        h.run()
        assert h.state()["open_position"] is None and "Entry failed" in h.alert_titles()

    def test_E2E74_unconfirmed_entry_forever_halts_bot_with_error(self, h):
        h.live()
        h.broker.exec_script["BUY"] = [(False, 0.0, "ORDER_UNKNOWN|OID9|unconfirmed")]
        h.renko([ENTER_LONG])
        with pytest.raises(RuntimeError, match="Unconfirmed entry order"):
            h.run()
        assert h.broker.sides() == ["BUY"]  # never re-sent while state unknown

    def test_E2E75_exit_retried_after_transient_failure(self, h):
        h.broker.exec_script["SELL"] = [(False, 0.0, "net error"), (False, 0.0, "net error")]
        h.renko([ENTER_LONG, exit_()])
        h.run()
        assert h.broker.sides() == ["BUY", "SELL", "SELL", "SELL"]
        assert len(h.trades()) == 1 and h.state()["open_position"] is None

    def test_E2E76_exit_keeps_failing_position_stays_recorded(self, h):
        h.start(THU, 14, 0)
        h.seed(position=long_pos())
        h.broker.exec_script["SELL"] = [(False, 0.0, "down")] * 20
        h.renko()
        h.run()
        assert h.state()["open_position"] is not None and h.trades() == []

    def test_E2E77_unknown_exit_resolved_filled(self, h):
        h.live()
        h.start(THU, 11, 0)
        h.seed(position=long_pos())
        h.broker.exec_script["SELL"] = [(False, 0.0, "ORDER_UNKNOWN|X1|state unknown")]
        h.broker.resolve_script = [("UNKNOWN", 0.0, "."), ("FILLED", 98.0, "recon")]
        h.renko([exit_("SIGNAL_EXIT")])
        h.run()
        assert h.broker.sides() == ["SELL"]  # exactly one SELL, reconciled not re-sent
        assert float(h.trades()[0]["exit_option_price"]) == 98.0

    def test_E2E78_unknown_exit_never_confirmed_raises_and_keeps_position(self, h):
        h.live()
        h.start(THU, 11, 0)
        h.seed(position=long_pos())
        h.broker.exec_script["SELL"] = [(False, 0.0, "ORDER_UNKNOWN|X2|state unknown")]
        h.renko([exit_()])
        with pytest.raises(RuntimeError, match="Unconfirmed exit order"):
            h.run()
        assert h.state()["open_position"] is not None and h.broker.sides() == ["SELL"]

    def test_E2E79_contract_resolution_failure_is_survived(self, h):
        calls = {"n": 0}
        real = h.broker.resolve_atm_contract

        def flaky(*a, **k):
            calls["n"] += 1
            if calls["n"] == 1:
                raise RuntimeError("instrument csv missing")
            return real(*a, **k)

        h.broker.resolve_atm_contract = flaky
        h.renko([ENTER_LONG, ENTER_LONG, HOLD, exit_()])
        h.run()
        assert h.broker.sides() == ["BUY", "SELL"]

    def test_E2E80_startup_session_validation_failure_alerts_and_raises(self, h):
        h.broker.validate_error = RuntimeError("invalid token")
        with pytest.raises(RuntimeError, match="invalid token"):
            h.run()
        assert "Bot startup failed" in h.alert_titles() and h.broker.orders == []


# ====================================================================== live protective SL
class TestLiveProtectiveSL:
    def _live_entry(self, h, **sl):
        h.live()
        h.env(BROKER_SL_ENABLED="true")
        h.broker.exec_script["BUY"] = [(True, 100.0, "B1")]

    def test_E2E90_protective_sl_placed_at_fill_minus_maxloss_per_qty(self, h):
        self._live_entry(h)
        h.broker.exec_script["SELL"] = [(True, 105.0, "S1")]
        h.renko([ENTER_LONG, HOLD, exit_()])
        h.run()
        assert h.broker.sl_placed == [{"qty": 65, "trigger": round(100.0 - 5500.0 / 65, 2), "tag": "SL_ENTRY"}]

    def test_E2E91_sl_cancelled_before_market_exit(self, h):
        self._live_entry(h)
        h.broker.exec_script["SELL"] = [(True, 105.0, "S1")]
        h.renko([ENTER_LONG, HOLD, exit_()])
        h.run()
        assert h.broker.sl_cancelled == ["SL-1"] and h.broker.sides() == ["BUY", "SELL"]
        assert h.trades()[0]["exit_reason"] == "SIGNAL_EXIT"

    def test_E2E92_sl_already_filled_booked_as_broker_sl_no_extra_sell(self, h):
        self._live_entry(h)
        h.env(DAILY_TOTAL_MAX_LOSS=100000)
        h.broker.cancel_sl_result = ("FILLED", 16.0, "TRADED")
        h.renko([ENTER_LONG, HOLD, exit_()])
        h.run()
        assert h.broker.sides() == ["BUY"]  # no second SELL -> no accidental short
        row = h.trades()[0]
        assert row["exit_reason"] == "BROKER_SL" and float(row["exit_option_price"]) == 16.0

    def test_E2E93_sl_pending_never_sends_second_sell(self, h):
        self._live_entry(h)
        h.broker.cancel_sl_result = ("PENDING", 0.0, "cancel not confirmed")
        h.renko([ENTER_LONG, HOLD, exit_()])
        h.run()
        assert h.broker.sides() == ["BUY"] and h.state()["open_position"] is not None

    def test_E2E94_sl_place_failure_alerts_and_trade_continues(self, h):
        self._live_entry(h)
        h.broker.place_sl_result = (False, "")
        h.broker.exec_script["SELL"] = [(True, 105.0, "S1")]
        h.renko([ENTER_LONG, HOLD, exit_()])
        h.run()
        assert "Protective SL failed" in h.alert_titles() and len(h.trades()) == 1
        assert h.broker.sl_cancelled == []

    def test_E2E95_paper_mode_never_places_broker_sl(self, h):
        h.env(BROKER_SL_ENABLED="true")
        h.renko([ENTER_LONG, HOLD, exit_()])
        h.run()
        assert h.broker.sl_placed == [] and h.broker.sl_cancelled == []


# ====================================================================== known pnl-sign defect
class TestPnlSemantics:
    def test_E2E100_short_signal_pnl_matches_bought_put_economics(self, h):
        h.broker.opt_ltp = lambda now: 100.0 if now < at(THU, 9, 31) else 90.0  # put premium FELL
        h.renko([ENTER_SHORT, HOLD, exit_()])
        h.run()
        assert h.broker.orders[0]["side"] == "BUY"  # confirms put is bought, not sold
        assert float(h.trades()[0]["gross_pnl"]) < 0

    def test_E2E101_max_loss_fires_for_losing_short_signal_position(self, h):
        h.start(THU, 10, 0)
        h.env(DAILY_TOTAL_MAX_LOSS=100000)
        h.seed(position=long_pos(direction="SHORT", option_type="PE", trading_symbol="NIFTY-Dec2026-24000-PE",
                                 security_id=64063))
        h.broker.opt_ltp = lambda now: 100.0 if now < at(THU, 10, 30) else 10.0  # premium collapsed = real loss
        h.renko()
        h.run()
        assert h.trades()[0]["exit_reason"] == "DAILY_MAX_LOSS"
