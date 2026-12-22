"""Config loader, .env parsing, state manager rules, costs, events, live_pnl script.

Test IDs: CFG-*, STM-*, COST-*, EVT-*, LP-*.
"""
from __future__ import annotations

import json
from datetime import time as dt_time
from pathlib import Path

import pytest

from bot import config as cfgmod
from bot import costs, events, live_pnl
from bot.config import BotConfig, _env_bool, _load_env_file, _parse_hhmm
from bot.state_manager import OpenPosition, StateManager, daily_loss_breached

ENV_KEYS = [
    "DHAN_CLIENT_CODE", "DHAN_ACCESS_TOKEN", "RENKO_MAX_LOSS", "BOLLINGER_MAX_LOSS", "ORB_MAX_LOSS",
    "RENKO_LOTS", "POLL_SECONDS", "OHLC_POLL_SECONDS", "LIVE_TRADING", "SQUARE_OFF_TIME",
    "TRADING_START", "DAILY_TOTAL_MAX_LOSS", "RENKO_REVERSAL_RATIO", "RENKO_ANCHOR", "LOG_MAX_BYTES",
    "PAPER_PF_FILTER_ENABLED", "STATE_FILE", "LOG_FILE", "MAX_BID_ASK_SPREAD",
]


@pytest.fixture()
def clean_env(monkeypatch):
    for k in ENV_KEYS:
        monkeypatch.delenv(k, raising=False)
    monkeypatch.setenv("DHAN_CLIENT_CODE", "C1")
    monkeypatch.setenv("DHAN_ACCESS_TOKEN", "T1")
    return monkeypatch


# ----------------------------------------------------------------- config
class TestConfig:
    def test_CFG01_defaults(self, clean_env):
        c = BotConfig.from_env()
        assert c.live_trading is False
        assert c.renko_lots == 1 and c.renko_max_loss == 3500.0
        assert c.square_off_time == dt_time(15, 15) and c.trading_start == dt_time(9, 20)
        assert c.no_trade_start == dt_time(12, 0) and c.no_trade_end == dt_time(13, 0)
        assert c.daily_total_max_loss == 5000.0

    @pytest.mark.parametrize("missing", ["DHAN_CLIENT_CODE", "DHAN_ACCESS_TOKEN"])
    def test_CFG02_missing_credentials_raise(self, clean_env, missing):
        clean_env.delenv(missing)
        with pytest.raises(ValueError):
            BotConfig.from_env()

    def test_CFG03_blank_credentials_raise(self, clean_env):
        clean_env.setenv("DHAN_ACCESS_TOKEN", "   ")
        with pytest.raises(ValueError):
            BotConfig.from_env()

    @pytest.mark.parametrize("key", ["RENKO_MAX_LOSS", "BOLLINGER_MAX_LOSS"])
    @pytest.mark.parametrize("val", ["0", "-100"])
    def test_CFG04_non_positive_max_loss_rejected(self, clean_env, key, val):
        clean_env.setenv(key, val)
        with pytest.raises(ValueError):
            BotConfig.from_env()

    def test_CFG05_lots_and_poll_clamped(self, clean_env):
        clean_env.setenv("RENKO_LOTS", "0")
        clean_env.setenv("POLL_SECONDS", "0")
        clean_env.setenv("OHLC_POLL_SECONDS", "1")
        clean_env.setenv("RENKO_REVERSAL_RATIO", "0")
        c = BotConfig.from_env()
        assert c.renko_lots == 1 and c.poll_seconds == 1 and c.ohlc_poll_seconds == 5
        assert c.renko_reversal_ratio == 1

    def test_CFG06_non_numeric_value_raises(self, clean_env):
        clean_env.setenv("RENKO_MAX_LOSS", "abc")
        with pytest.raises(ValueError):
            BotConfig.from_env()

    @pytest.mark.parametrize("raw,expected", [("true", True), ("1", True), ("YES", True), ("on", True),
                                              ("false", False), ("0", False), ("no", False), ("off", False), ("", False)])
    def test_CFG07_env_bool(self, clean_env, raw, expected):
        clean_env.setenv("LIVE_TRADING", raw)
        assert _env_bool("LIVE_TRADING") is expected

    def test_CFG07b_env_bool_typo_raises(self, clean_env):
        # Strict since engineering audit 2026-12-19: "maybe"/"ture" must not
        # silently flip a default-True protection to False.
        clean_env.setenv("BROKER_SL_ENABLED", "ture")
        with pytest.raises(ValueError):
            _env_bool("BROKER_SL_ENABLED", True)

    def test_CFG08_env_bool_default_when_unset(self, clean_env):
        assert _env_bool("NOT_SET_ANYWHERE", True) is True

    def test_CFG09_parse_hhmm(self):
        assert _parse_hhmm("09:20", "10:00") == dt_time(9, 20)
        assert _parse_hhmm("", "10:05") == dt_time(10, 5)
        with pytest.raises(ValueError):
            _parse_hhmm("930", "10:00")

    def test_CFG10_relative_paths_resolve_to_project(self, clean_env):
        c = BotConfig.from_env()
        assert c.instrument_master_csv.is_absolute()
        assert c.event_calendar_file.name == "event_calendar.json"

    def test_CFG11_negative_limits_rejected(self, clean_env):
        # Negative used to clamp to 0 = gate disabled; now a sign typo fails
        # at startup. Explicit 0 still disables (documented).
        clean_env.setenv("DAILY_TOTAL_MAX_LOSS", "-50")
        with pytest.raises(ValueError):
            BotConfig.from_env()
        clean_env.setenv("DAILY_TOTAL_MAX_LOSS", "0")
        clean_env.setenv("MAX_BID_ASK_SPREAD", "-1")
        with pytest.raises(ValueError):
            BotConfig.from_env()
        clean_env.setenv("MAX_BID_ASK_SPREAD", "0")
        c = BotConfig.from_env()
        assert c.daily_total_max_loss == 0.0 and c.max_bid_ask_spread == 0.0

    def test_CFG12_env_file_parser(self, tmp_path, monkeypatch):
        f = tmp_path / ".env"
        f.write_text(
            "# comment\n\nA_KEY=plain\nexport B_KEY=\"quoted value\"\nC_KEY='single'\nNOEQUALS\n=novalue\nD_KEY = spaced \n",
            encoding="utf-8",
        )
        for k in ("A_KEY", "B_KEY", "C_KEY", "D_KEY"):
            monkeypatch.delenv(k, raising=False)
        _load_env_file(f)
        import os
        assert os.environ["A_KEY"] == "plain"
        assert os.environ["B_KEY"] == "quoted value"
        assert os.environ["C_KEY"] == "single"
        assert os.environ["D_KEY"] == "spaced"
        for k in ("A_KEY", "B_KEY", "C_KEY", "D_KEY"):
            monkeypatch.delenv(k, raising=False)

    def test_CFG13_env_file_does_not_override_real_env(self, tmp_path, monkeypatch):
        f = tmp_path / ".env"
        f.write_text("PRESET_KEY=from_file\n", encoding="utf-8")
        monkeypatch.setenv("PRESET_KEY", "from_env")
        _load_env_file(f)
        import os
        assert os.environ["PRESET_KEY"] == "from_env"

    def test_CFG14_missing_env_file_is_noop(self, tmp_path):
        _load_env_file(tmp_path / "nope.env")


# ----------------------------------------------------------------- state manager
def pos(**kw):
    d = dict(strategy="Renko", direction="LONG", option_type="CE", trading_symbol="X", security_id=1,
             strike=100.0, expiry="2026-12-29", lots=1, lot_size=65, quantity=65,
             entry_option_price=100.0, entry_underlying=1.0, stop_underlying=0.5, target_underlying=2.0)
    d.update(kw)
    return OpenPosition(**d)


class TestStateRules:
    def test_STM01_new_day_resets_state(self, tmp_path):
        p = tmp_path / "s.json"
        sm = StateManager(p, "2026-12-15")
        sm.record_closed_trade(-500.0)
        sm2 = StateManager(p, "2026-12-16")
        assert sm2.state.trades_completed == 0 and sm2.state.realized_pnl == 0.0

    def test_STM02_same_day_reload_keeps_state(self, tmp_path):
        p = tmp_path / "s.json"
        sm = StateManager(p, "2026-12-16")
        sm.set_open_position(pos())
        sm.record_closed_trade(123.456)
        sm.set_engine_state({"bb": {"entry_bar_ts": "x"}})
        sm2 = StateManager(p, "2026-12-16")
        assert sm2.state.trades_completed == 1 and sm2.state.realized_pnl == 123.46
        assert sm2.get_engine_state() == {"bb": {"entry_bar_ts": "x"}}
        assert sm2.get_open_position() is None

    def test_STM03_open_position_round_trip(self, tmp_path):
        p = tmp_path / "s.json"
        sm = StateManager(p, "2026-12-16")
        sm.set_open_position(pos(rr_armed=True, sl_order_id="SL9"))
        got = StateManager(p, "2026-12-16").get_open_position()
        assert got.rr_armed is True and got.sl_order_id == "SL9" and got.quantity == 65

    def test_STM04_corrupt_state_and_no_backup_starts_fresh(self, tmp_path):
        p = tmp_path / "s.json"
        p.write_text("{not json", encoding="utf-8")
        sm = StateManager(p, "2026-12-16")
        assert sm.state.trades_completed == 0
        assert json.loads(p.read_text())["session_date"] == "2026-12-16"

    def test_STM05_paper_mirrors_live_one_trade_per_day(self, tmp_path, monkeypatch):
        monkeypatch.setenv("LIVE_TRADING", "false")
        sm = StateManager(tmp_path / "s.json", "2026-12-16")
        sm.record_closed_trade(-10.0)
        ok, why = sm.can_open_new_trade()
        assert ok is False and "max 1 trade" in why
        sm.set_halt("DAILY_MAX_LOSS")
        ok, why = sm.can_open_new_trade()
        assert ok is False and "DAILY_MAX_LOSS" in why

    def test_STM06_paper_any_halt_blocks_like_live(self, tmp_path, monkeypatch):
        monkeypatch.setenv("LIVE_TRADING", "false")
        sm = StateManager(tmp_path / "s.json", "2026-12-16")
        sm.set_halt("EOD_SQUARE_OFF")
        assert sm.can_open_new_trade()[0] is False

    def test_STM07_live_one_trade_per_day(self, tmp_path, monkeypatch):
        monkeypatch.setenv("LIVE_TRADING", "true")
        sm = StateManager(tmp_path / "s.json", "2026-12-16", live_trading=True)
        sm.record_closed_trade(50.0)
        ok, why = sm.can_open_new_trade()
        assert ok is False and "max 1 trade" in why

    def test_STM08_live_any_halt_blocks(self, tmp_path, monkeypatch):
        monkeypatch.setenv("LIVE_TRADING", "true")
        sm = StateManager(tmp_path / "s.json", "2026-12-16", live_trading=True)
        sm.set_halt("anything")
        assert sm.can_open_new_trade()[0] is False

    def test_STM09_open_position_blocks_new_trade(self, tmp_path):
        sm = StateManager(tmp_path / "s.json", "2026-12-16")
        sm.set_open_position(pos())
        assert sm.can_open_new_trade() == (False, "Position already open")

    @pytest.mark.parametrize(
        "realized,unreal,limit,expected",
        [(-1000, -2000, 3000, True), (-1000, -1999.99, 3000, False), (500, -3500, 3000, True),
         (-5000, 0, 0, False), (-5000, 0, -1, False), ("bad", 0, 3000, False), (0, 0, "x", False),
         (2000, -4999, 3000, False)],
    )
    def test_STM10_daily_loss_breaker(self, realized, unreal, limit, expected):
        assert daily_loss_breached(realized, unreal, limit) is expected


# ----------------------------------------------------------------- costs
class TestCosts:
    def test_COST01_long_profit_net_less_than_gross(self):
        g, c, n = costs.net_trade_pnl(100.0, 110.0, 65)
        assert g == 650.0 and c > 40.0 and n == round(g - c, 2)

    def test_COST02_short_sign(self):
        g, _, _ = costs.net_trade_pnl(100.0, 90.0, 65)
        assert g == -650.0

    def test_COST03_charges_disabled(self):
        assert costs.net_trade_pnl(100, 90, 65, charges_enabled=False) == (-650.0, 0.0, -650.0)

    def test_COST04_loss_makes_net_worse_than_gross(self):
        g, c, n = costs.net_trade_pnl(100, 90, 65)
        assert n < g < 0

    def test_COST05_zero_quantity_only_brokerage(self):
        g, c, n = costs.net_trade_pnl(100, 110, 0)
        assert g == 0.0 and c == pytest.approx(47.2, abs=0.01)  # 2 x Rs20 + 18% GST

    def test_COST06_stt_only_on_sell_side(self):
        ch = costs.estimate_option_charges(10000, 20000, 0)
        assert ch["stt"] == 20.0 and ch["brokerage"] == 0.0 and ch["stamp"] == 0.3

    def test_COST07_negative_inputs_clamped(self):
        assert costs.estimate_option_charges(-5, -5, -5)["total"] == 0.0

    def test_COST08_paper_fill_slippage(self):
        assert costs.paper_fill_price(100, "BUY", 0.5) == 100.5
        assert costs.paper_fill_price(100, "SELL", 0.5) == 99.5
        assert costs.paper_fill_price(0.1, "SELL", 5) == 0.05  # floor
        assert costs.paper_fill_price(100, "BUY", -3) == 100.0  # negative slippage ignored


# ----------------------------------------------------------------- events
class TestEvents:
    def test_EVT01_known_and_unknown_day(self, tmp_path):
        f = tmp_path / "e.json"
        f.write_text(json.dumps({"2026-12-18": "RBI Policy"}), encoding="utf-8")
        assert events.event_for_date(f, "2026-12-18") == "RBI Policy"
        assert events.event_for_date(f, "2026-12-19") == ""

    def test_EVT02_datetime_style_keys_and_values(self, tmp_path):
        f = tmp_path / "e.json"
        f.write_text(json.dumps({"2026-12-18 00:00:00": None}), encoding="utf-8")
        assert events.event_for_date(f, "2026-12-18") == "Event"

    @pytest.mark.parametrize("content", ["{bad", "[1,2]", ""])
    def test_EVT03_bad_file_is_ignored(self, tmp_path, content):
        f = tmp_path / "e.json"
        f.write_text(content, encoding="utf-8")
        assert events.load_event_calendar(f) == {}

    def test_EVT04_missing_or_none_path(self, tmp_path):
        assert events.load_event_calendar(tmp_path / "missing.json") == {}
        assert events.load_event_calendar(None) == {}

    def test_EVT05_shipped_calendar_is_valid(self):
        root = Path(__file__).resolve().parent.parent
        cal = events.load_event_calendar(root / "data" / "event_calendar.json")
        assert isinstance(cal, dict)
        for k in cal:
            assert len(k) == 10 and k[4] == "-" and k[7] == "-"


# ----------------------------------------------------------------- live_pnl script
class FakeClient:
    def __init__(self, seq):
        self.seq = list(seq)
        self.calls = 0

    def get_ltp(self, segment, security_id):
        self.calls += 1
        return self.seq.pop(0) if self.seq else 0.0


class TestLivePnl:
    def test_LP01_fetch_ltp_retries_then_succeeds(self, monkeypatch):
        monkeypatch.setattr(live_pnl.time, "sleep", lambda s: None)
        c = FakeClient([0.0, 0.0, 55.0])
        assert live_pnl.fetch_ltp(c, "NSE_FNO", 1) == 55.0 and c.calls == 3

    def test_LP02_fetch_ltp_gives_up_returns_zero(self, monkeypatch):
        monkeypatch.setattr(live_pnl.time, "sleep", lambda s: None)
        c = FakeClient([0.0, 0.0, 0.0])
        assert live_pnl.fetch_ltp(c, "NSE_FNO", 1) == 0.0 and c.calls == 3

    def _run(self, tmp_path, monkeypatch, capsys, state, ltp):
        if state is not None:
            (tmp_path / "bot_state.json").write_text(json.dumps(state), encoding="utf-8")
        monkeypatch.setattr(live_pnl, "BASE_DIR", tmp_path)
        monkeypatch.setattr(live_pnl, "fetch_ltp", lambda *a, **k: ltp)
        monkeypatch.setattr(live_pnl, "DhanClient", lambda *a, **k: object())
        monkeypatch.setattr(live_pnl.BotConfig, "from_env", classmethod(
            lambda cls: type("C", (), dict(dhan_client_code="c", dhan_access_token="t",
                                           instrument_master_csv=Path("x"), live_trading=False))()))
        live_pnl.main()
        return capsys.readouterr().out

    def test_LP03_no_state_file(self, tmp_path, monkeypatch, capsys):
        assert "bot_state.json illa" in self._run(tmp_path, monkeypatch, capsys, None, 0.0)

    def test_LP04_no_open_position_prints_summary(self, tmp_path, monkeypatch, capsys):
        out = self._run(tmp_path, monkeypatch, capsys,
                        {"session_date": "2026-12-16", "trades_completed": 2, "realized_pnl": -125.5,
                         "halted_reason": "DAILY_MAX_LOSS"}, 0.0)
        assert "Open position illa" in out and "-125.50" in out and "DAILY_MAX_LOSS" in out

    def test_LP05_long_unrealized_pnl(self, tmp_path, monkeypatch, capsys):
        st = {"open_position": {"security_id": 1, "entry_option_price": 100.0, "quantity": 65, "direction": "LONG",
                                "trading_symbol": "SYM", "stop_underlying": 10, "target_underlying": 20}}
        out = self._run(tmp_path, monkeypatch, capsys, st, 110.0)
        assert "+650.00" in out and "+10.00%" in out

    def test_LP06_short_unrealized_pnl(self, tmp_path, monkeypatch, capsys):
        st = {"open_position": {"security_id": 1, "entry_option_price": 100.0, "quantity": 65, "direction": "SHORT"}}
        out = self._run(tmp_path, monkeypatch, capsys, st, 110.0)
        assert "+650.00" in out

    def test_LP07_ltp_unavailable_message(self, tmp_path, monkeypatch, capsys):
        st = {"open_position": {"security_id": 1, "entry_option_price": 100.0, "quantity": 65}}
        out = self._run(tmp_path, monkeypatch, capsys, st, 0.0)
        assert "kidaikkavillai" in out and "Unrealized" not in out
