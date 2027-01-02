from datetime import datetime, timedelta
from types import SimpleNamespace

from app.config import Config
from app.indicators import Indicators
from app.setups import EntryEngines


def test_incremental_indicators_include_ema50_ema200_and_bollinger():
    ind = Indicators()
    start = datetime(2026, 1, 5, 9, 15)
    snap = None
    for i in range(240):
        close = 100 + i * 0.03
        snap = ind.update(start + timedelta(minutes=5 * i), close, close + 0.4,
                          close - 0.3, close + 0.1, 1000 + i)
    assert snap.ema50 is not None
    assert snap.ema200 is not None
    assert snap.bb_mid is not None
    assert snap.bb_upper > snap.bb_mid > snap.bb_lower
    assert snap.bb_width > 0
    assert snap.ready


def _snap(**overrides):
    values = dict(
        start=datetime(2026, 1, 5, 12, 10), open=101.0, high=102.3, low=100.8,
        close=102.2, ema9=101.8, ema21=101.4, ema50=101.0, ema200=100.0,
        vwap=100.5, rsi=65.0, atr=1.0, pdi=35.0, mdi=10.0, adx=25.0,
        bb_mid=100.0, bb_upper=101.8, bb_lower=98.2, bb_width=3.6, ready=True,
    )
    values.update(overrides)
    return SimpleNamespace(**values)


def _history(n=40):
    start = datetime(2026, 1, 5, 9, 15)
    bars = []
    snaps = []
    for i in range(n):
        close = 100.0 + i * 0.05
        bars.append((close - 0.1, close + 0.2, close - 0.2, close, 100.0))
        snaps.append(_snap(
            start=start + timedelta(minutes=5 * i), close=close,
            open=close - 0.1, high=close + 0.2, low=close - 0.2,
            bb_mid=100.0, bb_upper=101.5, bb_lower=98.5, bb_width=1.0,
            adx=20.0,
        ))
    return bars, snaps


def test_squeeze_breakout_requires_recent_five_bar_squeeze_and_all_gates():
    cfg = Config()
    bars, snaps = _history()
    for s in snaps[-5:]:
        s.bb_width = 0.5
    prev = snaps[-1]
    prev.bb_upper = 102.0
    current = _snap(
        start=prev.start + timedelta(minutes=5), open=101.0, high=102.4,
        low=100.8, close=102.2, bb_upper=101.8, bb_lower=98.2,
        bb_mid=100.0, bb_width=3.6,
    )
    candidate = EntryEngines(cfg).evaluate(current, prev, bars, snaps, (101.0, 102.4, 100.8, 102.2, 250.0))
    assert candidate is not None
    assert candidate.engine == "squeeze_breakout"
    assert candidate.side == "CALL"
    assert candidate.relative_volume >= 2.0


def test_volume_impulse_uses_prior_twenty_breakout_and_rising_adx():
    cfg = Config(squeeze_enabled=False)
    bars, snaps = _history()
    for s in snaps:
        s.adx = 20.0
    snaps[-3].adx = 19.0
    current = _snap(
        open=100.9, high=102.6, low=100.8, close=102.5,
        ema9=102.0, ema21=101.5, ema50=101.0, vwap=101.2,
        adx=25.0, pdi=32.0, mdi=9.0, atr=1.0,
    )
    candidate = EntryEngines(cfg).evaluate(current, snaps[-1], bars, snaps,
                                           (100.9, 102.6, 100.8, 102.5, 200.0))
    assert candidate is not None
    assert candidate.engine == "volume_impulse"
    assert candidate.side == "CALL"
    assert candidate.relative_volume >= 1.8


def test_each_engine_can_be_disabled_independently():
    cfg = Config(entry_engines_enabled=True, squeeze_enabled=False,
                 volume_impulse_enabled=False)
    bars, snaps = _history()
    current = _snap()
    assert EntryEngines(cfg).evaluate(current, snaps[-1], bars, snaps,
                                      (101, 102, 100, 101.8, 300)) is None


def test_choppy_market_filter_can_be_disabled():
    cfg = Config(chop_filter_enabled=False)
    assert cfg.chop_filter_enabled is False
