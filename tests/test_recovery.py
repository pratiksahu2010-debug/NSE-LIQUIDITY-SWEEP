from datetime import date, timedelta

import pytest

from app.indicators import Snap
from app.instruments import Contract
from app.service import Service
from app.ledger import SignalLedger
from app.strategy import Signal, Strategy

from .conftest import at


def _signal(token="T1", start=None):
    stamp = start or at(10, 0)
    snap = Snap(stamp, 100, 101, 99, 100, 99, 99, 60, 2, 30, 10, 25, 200)
    return Signal(token, "CALL", 100.0, 97.0, snap)


def test_historical_rebuild_never_exits_restored_trade(cfg):
    strategy = Strategy(cfg)
    entry = _signal()
    strategy.open(entry, at(10, 5))

    # A historical candle that crosses the stop is data repair, not a live exit.
    start = entry.snap.start + timedelta(minutes=5)
    candle = (95.0, 96.0, 94.0, 95.0, 100)
    result = strategy.add("T1", [(start, candle)], start + timedelta(minutes=5, seconds=10),
                          eligible=False, manage_trade=False)

    assert result is None
    assert "T1" in strategy.trades
    assert strategy.trades["T1"].stop == 97.0


def test_retiring_contract_does_not_delete_open_trade(cfg):
    strategy = Strategy(cfg)
    strategy.open(_signal(), at(10, 5))
    strategy.retain({"NEW_TOKEN"})
    assert "T1" in strategy.trades


def test_prior_session_trade_is_archived_not_silently_discarded(tmp_path):
    ledger = SignalLedger(str(tmp_path / "ledger.sqlite3"))
    entry = _signal()
    key = ledger.reserve_entry(entry, at(10, 5), "CALL entry", 300)
    assert key is not None

    # A later trading day must not pretend that yesterday's position was closed.
    rows = ledger.active_trades(at(10, 10).date() + timedelta(days=1))
    assert rows == []
    assert ledger.recovery_count() == 1
    archived = ledger.recovery_records()
    assert archived[0]["token"] == "T1"
    assert archived[0]["reason"] == "process did not confirm prior-session square-off"
    ledger.close()


def test_ledger_retain_never_deletes_active_trade(tmp_path):
    ledger = SignalLedger(str(tmp_path / "ledger.sqlite3"))
    assert ledger.reserve_entry(_signal(), at(10, 5), "CALL entry", 300)
    ledger.retain({"NEW_TOKEN"})
    assert len(ledger.active_trades(at(10, 10).date())) == 1
    ledger.close()



def test_config_rejects_non_boolean_environment_values():
    import pytest
    from app.config import Config

    with pytest.raises(ValueError, match="must be a boolean"):
        Config.from_env({"SQUEEZE_ENABLED": "sometimes"})


def test_config_rejects_invalid_cross_field_risk_and_session_values():
    import pytest
    from app.config import Config

    with pytest.raises(ValueError, match="MAX_STOP_ATR"):
        Config(stop_atr=3.0, max_stop_atr=2.5)
    with pytest.raises(ValueError, match="ordered"):
        Config(entry_to="15:20", square_off="15:15")



def test_mapping_refresh_keeps_open_old_contract_subscribed(cfg, monkeypatch):
    class Broker:
        failures = 0

        async def master(self):
            return b""

    class Telegram:
        error = None

        def send(self, *args, **kwargs):
            return None

    service = Service(cfg, broker=Broker(), telegram=Telegram())
    service.universe = ["U001"]
    old = Contract("U001", "old", "U001JANFUT", "NFO", date(2027, 1, 25), 50, 0.05)
    new = Contract("U001", "new", "U001FEBFUT", "NFO", date(2027, 2, 25), 50, 0.05)
    service.names = {"old": old}
    service.strategy.open(_signal("old"), at(10, 5))

    monkeypatch.setattr("app.service.parse_futures", lambda raw: [{"token": "old"}])
    monkeypatch.setattr("app.service.resolve", lambda rows, universe, today, rollover: ({"U001": new}, {}))

    import asyncio
    asyncio.run(service.refresh_mapping())

    assert service.contracts["U001"].token == "new"
    assert set(service.names) == {"old", "new"}
    assert set(service.feed.subs) == {"old", "new"}
    assert "old" in service.strategy.trades
    service.ledger.close()


def test_readiness_is_degraded_until_mapping_and_warmup(cfg):
    from app.instruments import Contract
    from app.service import Service
    from .conftest import clock_at

    class Broker:
        failures = 0
        last_error = None

    class Telegram:
        error = None

    service = Service(cfg, clock=clock_at(at(10, 0)), broker=Broker(), telegram=Telegram())
    assert any("instrument mapping not initialized" in item for item in service.errors())

    contract = Contract("U001", "T1", "U001FUT", "NFO", date(2027, 1, 25), 50, 0.05)
    service.contracts = {"U001": contract}
    service.names = {"T1": contract}
    errors = service.errors()
    assert any("warm-up incomplete: 0/1" in item for item in errors)
    service.ledger.close()



@pytest.mark.asyncio
async def test_history_auth_failure_backs_off_once_for_all_symbols(cfg, monkeypatch):
    from datetime import timedelta
    import pytest
    from app.broker import AuthError
    from app.service import Service
    from .conftest import clock_at

    class Broker:
        failures = 1
        last_error = "login rejected"

        @staticmethod
        def redact(value):
            return value

    class Telegram:
        error = None

    service = Service(cfg, clock=clock_at(at(10, 0)), broker=Broker(), telegram=Telegram())
    service.names = {"A": object(), "B": object(), "C": object()}
    attempts = []

    async def failed_load(token):
        attempts.append(token)
        raise AuthError("login rejected")

    class StopLoop(Exception):
        pass

    async def stop_sleep(_):
        raise StopLoop

    monkeypatch.setattr(service, "load", failed_load)
    monkeypatch.setattr("app.service.asyncio.sleep", stop_sleep)
    with pytest.raises(StopLoop):
        await service.history_loop()

    assert attempts == ["A"]
    assert service.history_auth_retry_at == service.clock.now() + timedelta(seconds=30)
    service.ledger.close()


def test_health_classifier_recognizes_current_history_and_recovery_messages():
    from app.web import _error_item

    assert _error_item("history RELIANCE: timeout")["code"] == "HISTORY_ERROR"
    assert _error_item("instrument master: download failed")["code"] == "INSTRUMENT_MASTER_ERROR"
    assert _error_item("unverified prior-session trades archived: 1")["code"] == (
        "UNVERIFIED_PRIOR_SESSION_TRADES"
    )
