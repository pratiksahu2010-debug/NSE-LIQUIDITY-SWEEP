from datetime import timedelta

from app.candles_1m import MinuteBar
from app.liquidity_levels import LiquidityLevelEngine
from .conftest import at


def bar(start, high, low, close, volume=100, flow=0.0, quality="good", reasons=()):
    return MinuteBar("1001", start, start + timedelta(minutes=1),
                     float(close), float(high), float(low), float(close),
                     volume, int(volume * flow), int(volume * (1 - abs(flow))),
                     flow, 10, 1, quality, tuple(reasons))


def make_engine(**kwargs):
    return LiquidityLevelEngine(
        equal_tolerance_bps=kwargs.get("equal_tolerance_bps", 3.0),
        penetration_bps=kwargs.get("penetration_bps", 1.0),
        opening_range_minutes=kwargs.get("opening_range_minutes", 5),
        rvol_lookback=kwargs.get("rvol_lookback", 5),
        min_rvol=kwargs.get("min_rvol", 1.2),
        min_flow_ratio=kwargs.get("min_flow_ratio", 0.03),
        sweep_expiry_minutes=kwargs.get("sweep_expiry_minutes", 15),
        pivot=2)


def warm(engine, start):
    for i in range(5):
        engine.on_minute(bar(start + timedelta(minutes=i), 101, 99, 100, 100, 0.1))


def test_previous_day_high_sweep_reclaim_with_flow_and_rvol():
    engine = make_engine()
    engine.register("1001", 0.05)
    prior = at(9, 15).replace(year=2026, month=12, day=31)
    engine.on_5m_bar("1001", prior, 110, 90)
    warm(engine, at(9, 15))
    event = engine.on_minute(bar(at(9, 20), 111, 109, 109.5, 300, -0.5))
    assert event and event.side == "PUT"
    assert event.source == "previous_day_high"
    assert event.level == 110


def test_previous_day_low_bullish_sweep_requires_reclaim_and_positive_flow():
    engine = make_engine()
    engine.register("1001", 0.05)
    prior = at(9, 15).replace(year=2026, month=12, day=31)
    engine.on_5m_bar("1001", prior, 110, 90)
    warm(engine, at(9, 15))
    event = engine.on_minute(bar(at(9, 20), 91, 89, 90.5, 300, 0.5))
    assert event and event.side == "CALL"
    assert event.source == "previous_day_low"


def test_opening_range_only_usable_after_all_configured_minutes_are_present():
    engine = make_engine(opening_range_minutes=5)
    engine.register("1001", 0.05)
    engine.on_minute(bar(at(9, 15), 101, 99, 100, 0, 0.0,
                            "partial", ("volume_baseline_unavailable",)))
    for i in range(1, 10):
        engine.on_minute(bar(at(9, 15) + timedelta(minutes=i), 101, 99, 100, 100, 0.1))
    # The clean price-only opening bar remains valid for OR construction, but
    # RVOL still requires five prior good-volume minutes.
    event = engine.on_minute(bar(at(9, 25), 102, 98, 100.5, 300, -0.5))
    assert event is not None
    assert event.side == "PUT"
    assert event.source == "opening_range_high"


def test_feed_gap_or_partial_minute_cannot_create_sweep():
    engine = make_engine()
    engine.register("1001", 0.05)
    warm(engine, at(9, 15))
    partial = bar(at(9, 20), 111, 109, 109.5, 300, -0.5, "partial", ("feed_gap",))
    assert engine.on_minute(partial) is None
    assert engine.stats["ineligible_minute"] == 1


def test_sweep_requires_reclaim_and_signed_flow():
    engine = make_engine()
    engine.register("1001", 0.05)
    prior = at(9, 15).replace(year=2026, month=12, day=31)
    engine.on_5m_bar("1001", prior, 110, 90)
    warm(engine, at(9, 15))
    assert engine.on_minute(bar(at(9, 20), 110, 108, 109, 300, 0.5)) is None
    assert engine.on_minute(bar(at(9, 21), 111, 109, 109.5, 300, 0.5)) is None


def test_active_sweep_invalidates_if_sweep_extreme_breaks():
    engine = make_engine()
    engine.register("1001", 0.05)
    prior = at(9, 15).replace(year=2026, month=12, day=31)
    engine.on_5m_bar("1001", prior, 110, 90)
    warm(engine, at(9, 15))
    event = engine.on_minute(bar(at(9, 20), 91, 89, 90.5, 300, 0.5))
    assert event and engine.active["1001"] == event
    engine.on_minute(bar(at(9, 21), 90, 88, 89, 100, 0.0))
    assert "1001" not in engine.active
    assert engine.stats["sweep_invalidated"] == 1


def test_equal_high_cluster_from_confirmed_pivots():
    engine = make_engine()
    engine.register("1001", 0.05)
    start = at(9, 15)
    values = [(100,99,99.5),(101,99,100),(102,99,101),(101,99,100),
              (100,99,99.5),(101,99,100),(102.01,99,101),(101,99,100),(100,99,99.5)]
    for i, (high, low, close) in enumerate(values):
        engine.on_minute(bar(start + timedelta(minutes=i), high, low, close, 100, 0.1))
    levels = engine._structure_levels(list(engine.tokens["1001"].bars), 0.05)
    assert any(level.source == "equal_highs" for level in levels)


def test_duplicate_or_out_of_order_minute_is_ignored():
    engine = make_engine()
    engine.register("1001", 0.05)
    warm(engine, at(9, 15))
    duplicate = bar(at(9, 19), 101, 99, 100, 100, 0.1)
    assert engine.on_minute(duplicate) is None
    assert engine.stats["duplicate_or_out_of_order_minutes"] == 1


def test_config_phase2_settings_are_validated_and_load_from_environment():
    from app.config import Config
    cfg = Config.from_env({
        "LIQUIDITY_1M_EQUAL_TOLERANCE_BPS": "4.0",
        "LIQUIDITY_1M_SWEEP_PENETRATION_BPS": "1.5",
        "LIQUIDITY_1M_OPENING_RANGE_MINUTES": "10",
        "LIQUIDITY_1M_RVOL_LOOKBACK": "15",
        "LIQUIDITY_1M_SWEEP_EXPIRY_MINUTES": "12",
    })
    assert cfg.liquidity_1m_equal_tolerance_bps == 4.0
    assert cfg.liquidity_1m_sweep_penetration_bps == 1.5
    assert cfg.liquidity_1m_opening_range_minutes == 10
    assert cfg.liquidity_1m_rvol_lookback == 15
    assert cfg.liquidity_1m_sweep_expiry_minutes == 12


def test_active_sweep_invalidates_when_reclaim_level_is_lost():
    engine = make_engine()
    engine.register("1001", 0.05)
    prior = at(9, 15).replace(year=2026, month=12, day=31)
    engine.on_5m_bar("1001", prior, 110, 90)
    warm(engine, at(9, 15))
    event = engine.on_minute(bar(at(9, 20), 91, 89, 90.5, 300, 0.5))
    assert event is not None
    # Close back below the reclaimed PDL without taking out the sweep low.
    engine.on_minute(bar(at(9, 21), 90.4, 89.8, 89.9, 100, -0.1))
    assert "1001" not in engine.active
    assert engine.stats["sweep_reclaim_lost"] == 1
