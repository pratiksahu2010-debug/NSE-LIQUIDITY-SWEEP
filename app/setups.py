"""Closed 5-minute Squeeze Breakout and Volume Impulse entry engines."""
from __future__ import annotations

from dataclasses import dataclass
from datetime import timedelta
from math import isfinite


@dataclass(frozen=True, slots=True)
class EntryCandidate:
    side: str
    engine: str
    relative_volume: float
    volume_classification: str
    quality_score: float
    details: dict[str, float | str]


def _valid(value) -> bool:
    try:
        return value is not None and isfinite(float(value))
    except (TypeError, ValueError, OverflowError):
        return False


def _shape(snap):
    opening, high, low, close = map(
        float, (snap.open, snap.high, snap.low, snap.close)
    )
    span = high - low
    if span <= 0 or high < max(opening, close) or low > min(opening, close):
        return None
    return abs(close - opening) / span, (close - low) / span, span


def _rvol(prior_bars, current_volume, lookback):
    if len(prior_bars) < lookback:
        return None
    try:
        volumes = [float(bar[4]) for bar in prior_bars[-lookback:]]
        current = float(current_volume)
    except (TypeError, ValueError, IndexError, OverflowError):
        return None
    if not all(isfinite(value) and value >= 0 for value in volumes):
        return None
    if not isfinite(current) or current < 0:
        return None
    average = sum(volumes) / lookback
    return current / average if average > 0 else None


def _consecutive(snaps, count):
    if len(snaps) < count:
        return False
    recent = snaps[-count:]
    return all(
        recent[index].start - recent[index - 1].start == timedelta(minutes=5)
        for index in range(1, len(recent))
    )


def _choppy(snap, prior_bars, cfg):
    if not cfg.chop_filter_enabled:
        return False
    lookback = cfg.chop_lookback_bars
    if len(prior_bars) < lookback - 1 or not _valid(snap.atr) or snap.atr <= 0:
        return True
    closes = [
        float(bar[3]) for bar in prior_bars[-(lookback - 1):]
    ] + [float(snap.close)]
    if not all(isfinite(value) and value > 0 for value in closes):
        return True
    path = sum(
        abs(closes[index] - closes[index - 1])
        for index in range(1, len(closes))
    )
    efficiency = abs(closes[-1] - closes[0]) / path if path else 0.0
    ema_gap = abs(float(snap.ema9) - float(snap.ema21)) / float(snap.atr)
    return (
        efficiency < cfg.chop_sideways_efficiency_max
        and ema_gap < cfg.chop_sideways_ema_gap_atr_max
    )


def _common_valid(snap, prior_bars, cfg):
    if snap is None or not snap.ready or snap.open is None:
        return False
    fields = (
        snap.open, snap.high, snap.low, snap.close, snap.atr, snap.vwap,
        snap.adx, snap.pdi, snap.mdi, getattr(snap, "ema9", None),
        getattr(snap, "ema21", None), getattr(snap, "ema50", None),
        getattr(snap, "ema200", None), getattr(snap, "bb_upper", None),
        getattr(snap, "bb_lower", None),
    )
    if not all(_valid(value) for value in fields):
        return False
    if snap.atr <= 0 or snap.close <= 0 or snap.high < snap.low:
        return False
    required = max(
        cfg.setup_volume_lookback,
        cfg.impulse_lookback_bars,
        cfg.chop_lookback_bars - 1,
    )
    return (
        len(prior_bars) >= required
        and not _choppy(snap, prior_bars, cfg)
    )


def _classify_volume(relative_volume):
    if relative_volume >= 2.5:
        return "very_high"
    if relative_volume >= 1.8:
        return "strong"
    if relative_volume >= 1.3:
        return "good"
    return "normal"


def _squeeze_recent(prior_snaps, cfg):
    """Require a consecutive squeeze run ending in the latest N prior bars."""
    minimum = cfg.squeeze_min_bars
    recent_window = cfg.squeeze_recent_bars
    if len(prior_snaps) < minimum:
        return False

    offset = max(0, len(prior_snaps) - (minimum + recent_window))
    flags = []
    for index in range(offset, len(prior_snaps)):
        snap = prior_snaps[index]
        width = getattr(snap, "bb_width", None)
        mid = getattr(snap, "bb_mid", None)
        if not _valid(width) or not _valid(mid) or not mid:
            flags.append(False)
            continue

        history = [
            float(item.bb_width)
            for item in prior_snaps[:index]
            if _valid(getattr(item, "bb_width", None))
        ][-cfg.squeeze_width_reference_bars:]
        if len(history) < cfg.squeeze_width_reference_bars:
            flags.append(False)
            continue

        history.sort()
        median_width = history[len(history) // 2]
        width_pct = float(width) / float(mid)
        flags.append(
            width_pct <= cfg.squeeze_width_max_pct
            and float(width) <= median_width * cfg.squeeze_width_median_ratio
        )

    # The final qualifying squeeze candle must be among the latest completed
    # candles before the breakout, and all candles in the run must be adjacent.
    first_allowed_end = max(0, len(flags) - recent_window)
    for end in range(len(flags) - 1, first_allowed_end - 1, -1):
        run = 0
        index = end
        while index >= 0 and flags[index]:
            run += 1
            if (
                index > 0
                and prior_snaps[offset + index].start
                - prior_snaps[offset + index - 1].start != timedelta(minutes=5)
            ):
                break
            index -= 1
        if run >= minimum:
            return True
    return False


def _squeeze_breakout(snap, previous_snap, prior_bars, prior_snaps, current_bar, cfg):
    if not cfg.squeeze_enabled or previous_snap is None:
        return None
    if cfg.squeeze_require_recent and not _squeeze_recent(prior_snaps, cfg):
        return None

    shape = _shape(snap)
    if shape is None:
        return None
    _, close_position, candle_range = shape
    relative_volume = _rvol(
        prior_bars, current_bar[4], cfg.setup_volume_lookback
    )
    if relative_volume is None:
        return None

    if snap.close > snap.bb_upper and previous_snap.close <= previous_snap.bb_upper:
        side = "CALL"
    elif snap.close < snap.bb_lower and previous_snap.close >= previous_snap.bb_lower:
        side = "PUT"
    else:
        return None

    checks = (
        (
            cfg.squeeze_filter_volume,
            relative_volume >= cfg.squeeze_volume_multiple,
        ),
        (
            cfg.squeeze_filter_vwap,
            snap.close > snap.vwap if side == "CALL" else snap.close < snap.vwap,
        ),
        (
            cfg.squeeze_filter_ema200,
            _valid(snap.ema200)
            and (snap.close > snap.ema200 if side == "CALL" else snap.close < snap.ema200),
        ),
        (
            cfg.squeeze_filter_di,
            snap.pdi > snap.mdi if side == "CALL" else snap.mdi > snap.pdi,
        ),
        (
            cfg.squeeze_filter_close_position,
            close_position >= 0.75 if side == "CALL" else close_position <= 0.25,
        ),
        (
            cfg.squeeze_filter_range,
            candle_range <= cfg.setup_max_range_atr * snap.atr,
        ),
    )
    if any(enabled and not passed for enabled, passed in checks):
        return None

    return EntryCandidate(
        side=side,
        engine="squeeze_breakout",
        relative_volume=relative_volume,
        volume_classification=_classify_volume(relative_volume),
        quality_score=min(10.0, 6.0 + min(relative_volume, 4.0) * 0.5),
        details={
            "rvol": round(relative_volume, 3),
            "bb_upper": float(snap.bb_upper),
            "bb_lower": float(snap.bb_lower),
            "squeeze": "confirmed",
        },
    )


def _volume_impulse(snap, prior_bars, prior_snaps, current_bar, cfg):
    lookback = cfg.impulse_lookback_bars
    if not cfg.volume_impulse_enabled or len(prior_bars) < lookback:
        return None
    if not _consecutive(prior_snaps, lookback):
        return None

    shape = _shape(snap)
    if shape is None:
        return None
    body_ratio, _close_position, candle_range = shape

    previous_highs = [float(bar[1]) for bar in prior_bars[-lookback:]]
    previous_lows = [float(bar[2]) for bar in prior_bars[-lookback:]]
    if not all(isfinite(value) for value in previous_highs + previous_lows):
        return None

    if snap.close > max(previous_highs):
        side = "CALL"
    elif snap.close < min(previous_lows):
        side = "PUT"
    else:
        return None

    if cfg.impulse_filter_candle and (
        body_ratio < cfg.impulse_min_body_ratio
        or (side == "CALL" and snap.close <= snap.open)
        or (side == "PUT" and snap.close >= snap.open)
    ):
        return None

    relative_volume = _rvol(
        prior_bars, current_bar[4], cfg.impulse_volume_lookback
    )
    if relative_volume is None:
        return None
    if (
        cfg.impulse_filter_volume
        and relative_volume < cfg.impulse_volume_multiple
    ):
        return None
    if cfg.impulse_filter_vwap and not (
        snap.close > snap.vwap if side == "CALL" else snap.close < snap.vwap
    ):
        return None

    if cfg.impulse_filter_ema_stack:
        emas = (snap.ema9, snap.ema21, snap.ema50)
        if not all(_valid(value) for value in emas):
            return None
        aligned = (
            snap.close > emas[0] > emas[1] > emas[2]
            if side == "CALL"
            else snap.close < emas[0] < emas[1] < emas[2]
        )
        if not aligned:
            return None

    if cfg.impulse_filter_adx:
        if (
            not _valid(snap.adx)
            or snap.adx <= cfg.impulse_adx_min
            or len(prior_snaps) < 3
        ):
            return None
        prior_adx = prior_snaps[-3].adx
        if not _valid(prior_adx) or snap.adx <= prior_adx:
            return None

    if cfg.impulse_filter_di and not (
        snap.pdi > snap.mdi if side == "CALL" else snap.mdi > snap.pdi
    ):
        return None
    if (
        cfg.impulse_filter_range
        and candle_range > cfg.setup_max_range_atr * snap.atr
    ):
        return None

    return EntryCandidate(
        side=side,
        engine="volume_impulse",
        relative_volume=relative_volume,
        volume_classification=_classify_volume(relative_volume),
        quality_score=min(10.0, 6.0 + min(relative_volume, 4.0) * 0.5),
        details={
            "rvol": round(relative_volume, 3),
            "body_ratio": round(body_ratio, 3),
            "breakout_lookback": lookback,
            "adx": round(float(snap.adx), 2),
        },
    )


class EntryEngines:
    """Evaluate the two selected engines; return at most one candidate per candle."""

    def __init__(self, cfg):
        self.cfg = cfg
        self.stats = {}

    def evaluate(self, snap, previous_snap, prior_bars, prior_snaps, current_bar):
        if not self.cfg.entry_engines_enabled:
            return None
        if not _common_valid(snap, prior_bars, self.cfg):
            return None

        candidate = _squeeze_breakout(
            snap, previous_snap, prior_bars, prior_snaps, current_bar, self.cfg
        )
        if candidate is None:
            candidate = _volume_impulse(
                snap, prior_bars, prior_snaps, current_bar, self.cfg
            )
        if candidate is not None:
            self.stats[candidate.engine] = self.stats.get(candidate.engine, 0) + 1
        return candidate
