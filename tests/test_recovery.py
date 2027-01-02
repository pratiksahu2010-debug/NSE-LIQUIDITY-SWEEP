from datetime import timedelta

from app.indicators import Snap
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
