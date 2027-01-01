from datetime import date

from app.candles_1m import MinuteEngine
from app.clock import ROOT, Calendar

from .conftest import at, tick


def make_engine(cal, instrument_type="FUTSTK", expiry=date(2027, 1, 25)):
    engine = MinuteEngine(cal, grace_s=5)
    engine.register("1001", instrument_type, expiry)
    return engine


def test_minute_bar_uses_cumulative_volume_delta_and_tick_rule(cal):
    engine = make_engine(cal)
    engine.on_tick(tick(at(9, 14, 59), 10000, 100, seq=1))  # pre-open baseline
    engine.on_tick(tick(at(9, 15, 2), 10000, 100, seq=2))
    engine.on_tick(tick(at(9, 15, 10), 10100, 110, seq=3))
    engine.on_tick(tick(at(9, 15, 20), 10100, 115, seq=4))  # unchanged price inherits + tick
    out = engine.flush(at(9, 16, 6))
    assert len(out) == 1
    bar = out[0]
    assert (bar.open, bar.high, bar.low, bar.close) == (10100, 10100, 10100, 10100)
    assert bar.volume_delta == 15
    assert bar.signed_volume == 15 and bar.neutral_volume == 0
    assert bar.cvd_proxy_ratio == 1.0
    assert bar.flow_quality == "good"
    assert bar.trade_updates == 2


def test_repeated_quote_ltq_does_not_inflate_volume_and_duplicate_is_ignored(cal):
    engine = make_engine(cal)
    engine.on_tick(tick(at(9, 14, 59), 10000, 100, seq=1))
    update = tick(at(9, 15, 5), 10000, 100, seq=2)
    engine.on_tick(update)
    engine.on_tick(update)
    engine.on_tick(tick(at(9, 15, 10), 10000, 100, seq=3))
    out = engine.flush(at(9, 16, 6))
    assert len(out) == 1
    assert out[0].open is None and out[0].volume_delta == 0
    assert out[0].flow_quality == "no_trade"
    assert engine.stats["duplicates"] == 1


def test_out_of_order_and_volume_reset_are_marked_partial(cal):
    engine = make_engine(cal)
    engine.on_tick(tick(at(9, 14, 59), 10000, 100, seq=1))
    engine.on_tick(tick(at(9, 15, 10), 10100, 110, seq=2))
    engine.on_tick(tick(at(9, 15, 8), 9900, 105, seq=3))
    engine.on_tick(tick(at(9, 15, 20), 10000, 5, seq=4))
    out = engine.flush(at(9, 16, 6))
    assert len(out) == 1
    assert out[0].flow_quality == "partial"
    assert "out_of_order" in out[0].reasons
    assert "volume_reset" in out[0].reasons
    assert engine.stats["out_of_order"] == 1
    assert engine.stats["volume_reset"] == 1


def test_feed_gap_marks_current_and_next_minute_partial(cal):
    engine = make_engine(cal)
    engine.on_tick(tick(at(9, 14, 59), 10000, 100, seq=1))
    engine.on_tick(tick(at(9, 15, 10), 10100, 110, seq=2))
    engine.mark_gap(int(at(9, 15, 30).timestamp() * 1000))
    engine.on_tick(tick(at(9, 16, 5), 10200, 120, seq=3))
    out = engine.flush(at(9, 17, 6))
    assert [bar.flow_quality for bar in out] == ["partial", "partial"]
    assert all("feed_gap" in bar.reasons for bar in out)


def test_index_expiry_minute_stream_stops_at_1530(cal):
    engine = make_engine(cal, "FUTIDX", date(2027, 1, 4))
    engine.on_tick(tick(at(15, 29, 10), 10000, 100, seq=1))
    engine.on_tick(tick(at(15, 30, 1), 10100, 110, seq=2))
    assert engine.stats["out_of_session"] == 1
    out = engine.flush(at(15, 30, 6))
    assert len(out) == 1 and out[0].start == at(15, 29)
