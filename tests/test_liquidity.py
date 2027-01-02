from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

from app.liquidity import LiquiditySweepEngine

IST = ZoneInfo("Asia/Kolkata")
START = datetime(2027, 1, 4, 9, 15, tzinfo=IST)


def test_tick_rule_cvd_uses_ltq_and_price_direction():
    engine = LiquiditySweepEngine()
    engine.on_tick("x", START, 100.0, 10)  # first print has no direction
    engine.on_tick("x", START + timedelta(seconds=1), 101.0, 5)
    engine.on_tick("x", START + timedelta(seconds=2), 101.0, 7)  # zero tick inherits uptick
    engine.on_tick("x", START + timedelta(seconds=3), 100.0, 4)
    assert engine.delta[("x", START)] == 8
    assert engine.quantity[("x", START)] == 16


def test_tick_engine_ignores_out_of_order_and_invalid_ticks():
    engine = LiquiditySweepEngine()
    engine.on_tick("x", START + timedelta(seconds=2), 100.0, 10)
    engine.on_tick("x", START + timedelta(seconds=1), 101.0, 20)
    engine.on_tick("x", START + timedelta(seconds=3), -1.0, 20)
    assert engine.stats["out_of_order_ticks"] == 1
    assert engine.stats["invalid_ticks"] == 1
    assert engine.quantity[("x", START)] == 0


def test_engine_requires_warmup_before_evaluation():
    engine = LiquiditySweepEngine()
    for i in range(7):
        start = START + timedelta(minutes=5 * i)
        assert engine.on_bar("x", (start, 100, 102, 99, 101, 100, 1)) is None


def test_completed_bar_is_not_processed_twice_or_out_of_order():
    engine = LiquiditySweepEngine()
    bar = (START, 100, 102, 99, 101, 100, 1)
    engine.on_bar("x", bar)
    assert engine.on_bar("x", bar) is None
    assert engine.stats["duplicate_or_out_of_order_bars"] == 1


def test_pending_sweep_confirms_only_on_later_completed_mss_bar():
    engine = LiquiditySweepEngine(lookback=8, pivot=1, min_rvol=1.0,
                                  min_cvd_ratio=0.03, sweep_atr=0.10,
                                  mss_buffer_atr=0.05, max_wait=3)
    bars = [
        (100, 105, 95, 100),
        (101, 110, 100, 106),  # confirmed swing high
        (102, 108, 98, 104),
        (100, 107, 90, 99),    # confirmed swing low
        (99, 104, 94, 100),
        (100, 103, 96, 101),
        (101, 106, 97, 102),
        (99, 99, 88, 92),      # sweep below 90 and reclaim above 90
    ]
    for i, (o, h, low, close) in enumerate(bars):
        start = START + timedelta(minutes=5 * i)
        # Produce positive signed-LTQ proxy after the prior swing low.
        engine.on_tick("x", start + timedelta(seconds=1), 100 + i, 10)
        engine.on_tick("x", start + timedelta(seconds=2), 101 + i, 100)
        result = engine.on_bar("x", (start, o, h, low, close, 150 if i == 7 else 100, 5))
        assert result is None
    assert "x" in engine.pending

    next_start = START + timedelta(minutes=40)
    result = engine.on_bar("x", (next_start, 92, 102, 91, 100, 150, 5))
    assert result is not None
    assert result.side == "CALL"
    assert result.mss_level == 99
    assert result.price == 100
    assert result.stop < 88
    assert engine.stats["mss_confirmed"] == 1


def test_pending_setup_expires_after_max_wait():
    engine = LiquiditySweepEngine(max_wait=2)
    engine.pending["x"] = {"side": "CALL", "created": START, "age": 0,
                           "mss_level": 110, "extreme": 90, "atr": 5,
                           "cvd": 20, "cvd_ratio": 0.1, "sweep_level": 95,
                           "relative_volume": 1.5, "score": 7.0}
    for i in range(1, 4):
        row = (START + timedelta(minutes=5 * i), 100, 105, 95, 100, 100, 20, 50)
        assert engine._advance_pending("x", row, 5) is None
    assert "x" not in engine.pending
    assert engine.stats["mss_expired"] == 1


def test_session_reset_clears_intraday_flow_and_pending_state():
    engine = LiquiditySweepEngine()
    engine.on_tick("x", START, 100, 10)
    engine.pending["x"] = {"created": START}
    engine.reset_session()
    assert not engine.ticks and not engine.delta and not engine.quantity and not engine.pending


def test_historical_warmup_seeds_structure_without_retroactive_signals():
    engine = LiquiditySweepEngine(lookback=8, pivot=1)
    bars = []
    for i in range(12):
        start = START + timedelta(minutes=5 * i)
        bars.append((start, 100, 103 + (i % 3), 97 - (i % 2), 101, 100))
    engine.warmup("x", bars)
    assert len(engine.bars["x"]) == 12
    assert engine.last_bar["x"] == bars[-1][0]
    assert "x" not in engine.pending
    # Historical buckets are already consumed; a replay cannot generate a signal.
    assert engine.on_bar("x", (bars[-1][0], 100, 103, 97, 101, 100, 2)) is None
    assert engine.stats["duplicate_or_out_of_order_bars"] == 1


def test_simultaneous_candidate_never_overwrites_existing_trade_exit(cfg):
    from types import SimpleNamespace

    from app.indicators import Snap
    from app.service import Service
    from app.strategy import Exit

    sent = []

    class TelegramStub:
        error = None

        def send(self, text, ttl=300, key=None):
            sent.append(text)

    service = Service(cfg, telegram=TelegramStub())
    service.names["1"] = SimpleNamespace(underlying="TEST", symbol="TESTFUT")
    service.warmed.add("1")
    start = START
    snap = Snap(start, 100, 102, 98, 99, 99, 100, 45, 2, 10, 30, 25, 100, 101)
    service.strategy.series["1"] = SimpleNamespace(cur=snap)
    service.strategy.add = lambda *args, **kwargs: Exit("1", "CALL", 98, 100, "stop hit", 5)

    def unexpected_candidate(*args, **kwargs):
        raise AssertionError("entry engine must not replace an existing trade exit")

    service.strategy.entry_engines.evaluate = unexpected_candidate
    service.on_bars("1", [(start, (10000, 10200, 9800, 9900, 1000))], live=True)
    assert len(sent) == 1
    assert sent[0].startswith("⚪ EXIT CALL TEST")
    service.ledger.close()
