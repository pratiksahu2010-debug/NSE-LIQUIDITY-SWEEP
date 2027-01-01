"""Causal 1-minute liquidity levels and sweep/reclaim detection.

Emits structural events only. Completed-5m MSS remains a separate confirmation
stage; this module never creates entry signals.
"""
from __future__ import annotations

from collections import Counter, deque
from dataclasses import dataclass
from datetime import date, datetime, time, timedelta
from math import isfinite

from .candles_1m import MinuteBar
from .clock import IST


@dataclass(frozen=True, slots=True)
class LiquidityLevel:
    side: str
    source: str
    price: float
    observed_at: datetime


@dataclass(frozen=True, slots=True)
class SweepEvent:
    token: str
    side: str
    source: str
    level: float
    extreme: float
    close: float
    bar_start: datetime
    relative_volume: float
    flow_ratio: float


@dataclass
class _TokenState:
    tick_size: float
    bars: deque
    last_event_key: tuple | None = None


class LiquidityLevelEngine:
    """Per-token bounded level book and 1m sweep/reclaim state machine."""

    def __init__(self, *, equal_tolerance_bps=3.0, penetration_bps=1.0,
                 opening_range_minutes=15, rvol_lookback=20, min_rvol=1.2,
                 min_flow_ratio=0.03, sweep_expiry_minutes=15, pivot=2):
        if not 0 < equal_tolerance_bps <= 25 or not 0 < penetration_bps <= 25:
            raise ValueError("invalid equal-level tolerance or sweep penetration")
        if not 5 <= opening_range_minutes <= 60 or not 5 <= rvol_lookback <= 60:
            raise ValueError("invalid opening-range or RVOL lookback")
        if not 5 <= sweep_expiry_minutes <= 30 or pivot < 1:
            raise ValueError("invalid sweep expiry or pivot")
        if min_rvol <= 0 or not 0 <= min_flow_ratio < 1:
            raise ValueError("invalid sweep flow thresholds")
        self.equal_bps, self.penetration_bps = equal_tolerance_bps, penetration_bps
        self.opening_minutes, self.rvol_lookback = opening_range_minutes, rvol_lookback
        self.min_rvol, self.min_flow = min_rvol, min_flow_ratio
        self.expiry, self.pivot = sweep_expiry_minutes, pivot
        self.tokens: dict[str, _TokenState] = {}
        self.daily: dict[str, dict[date, tuple[float, float]]] = {}
        self.active: dict[str, SweepEvent] = {}
        self.stats: Counter = Counter()

    def register(self, token: str, tick_size: float):
        tick = float(tick_size)
        if not token or not isfinite(tick) or tick <= 0:
            raise ValueError("token and positive tick size are required")
        old = self.tokens.get(token)
        if old is None or old.tick_size != tick:
            self.tokens[token] = _TokenState(tick, deque(maxlen=180))

    def retain(self, tokens: set[str]):
        for token in set(self.tokens) - tokens:
            self.tokens.pop(token, None)
            self.daily.pop(token, None)
            self.active.pop(token, None)

    def reset_session(self):
        for state in self.tokens.values():
            state.bars.clear()
            state.last_event_key = None
        self.active.clear()

    def on_5m_bar(self, token: str, start: datetime, high: float, low: float):
        if token not in self.tokens or not isinstance(start, datetime) or start.tzinfo is None:
            return
        if not all(isfinite(float(x)) for x in (high, low)) or high < low:
            self.stats["invalid_daily_bar"] += 1
            return
        days = self.daily.setdefault(token, {})
        prior = days.get(start.date())
        days[start.date()] = (max(high, prior[0]) if prior else high,
                              min(low, prior[1]) if prior else low)
        for old in sorted(days)[:-15]:
            days.pop(old, None)

    def warmup(self, token: str, bars: list[tuple]):
        for item in sorted(bars, key=lambda x: x[0]):
            if len(item) < 5:
                self.stats["invalid_warmup_bars"] += 1
                continue
            start, _o, high, low, _close = item[:5]
            self.on_5m_bar(token, start, float(high), float(low))

    def _daily_levels(self, token: str, day: date) -> list[LiquidityLevel]:
        prior_days = [d for d in self.daily.get(token, {}) if d < day]
        if not prior_days:
            return []
        previous = max(prior_days)
        high, low = self.daily[token][previous]
        at = datetime.combine(previous, time(15, 30), IST)
        return [LiquidityLevel("resistance", "previous_day_high", high, at),
                LiquidityLevel("support", "previous_day_low", low, at)]

    def _opening_levels(self, rows: list[MinuteBar]) -> list[LiquidityLevel]:
        if not rows:
            return []
        day = rows[-1].start.date()
        start = datetime.combine(day, time(9, 15), IST)
        expected = [start + timedelta(minutes=i) for i in range(self.opening_minutes)]
        expected_set = set(expected)
        opening = [b for b in rows if b.start in expected_set]
        if len(opening) != self.opening_minutes:
            return []
        # Opening-range price structure does not require a volume baseline,
        # but any known feed/order/volume-reset gap makes the range unreliable.
        unsafe = {"feed_gap", "out_of_order", "volume_reset"}
        if any(b.high is None or b.low is None or unsafe.intersection(b.reasons)
               for b in opening):
            return []
        if rows[-1].start < expected[-1]:
            return []
        high = max(float(b.high) for b in opening)
        low = min(float(b.low) for b in opening)
        observed = expected[-1] + timedelta(minutes=1)
        return [LiquidityLevel("resistance", "opening_range_high", high, observed),
                LiquidityLevel("support", "opening_range_low", low, observed)]

    def _confirmed_pivots(self, rows: list[MinuteBar]):
        highs, lows, n = [], [], self.pivot
        for i in range(n, len(rows) - n):
            window = rows[i-n:i+n+1]
            if any(window[j+1].start - window[j].start != timedelta(minutes=1)
                   for j in range(len(window)-1)):
                continue
            left, right = rows[i-n:i], rows[i+1:i+n+1]
            if any(b.high is None or b.low is None for b in (*left, *right)):
                continue
            high, low = float(rows[i].high), float(rows[i].low)
            lh, rh = [float(b.high) for b in left], [float(b.high) for b in right]
            ll, rl = [float(b.low) for b in left], [float(b.low) for b in right]
            if high >= max(lh + rh) and high > min(lh) and high > min(rh):
                highs.append((i, high, rows[i].start))
            if low <= min(ll + rl) and low < max(ll) and low < max(rl):
                lows.append((i, low, rows[i].start))
        return highs, lows

    def _structure_levels(self, rows: list[MinuteBar], tick: float) -> list[LiquidityLevel]:
        highs, lows = self._confirmed_pivots(rows)
        levels = []
        if highs:
            _, price, observed = highs[-1]
            levels.append(LiquidityLevel("resistance", "swing_high", price, observed))
        if lows:
            _, price, observed = lows[-1]
            levels.append(LiquidityLevel("support", "swing_low", price, observed))
        close = float(rows[-1].close or 0)
        tolerance = max(tick * 2, close * self.equal_bps / 10_000)
        for side, pivots, source in (
            ("resistance", highs, "equal_highs"), ("support", lows, "equal_lows")
        ):
            recent = [p for p in pivots if rows[-1].start - p[2] <= timedelta(minutes=60)]
            if len(recent) >= 2:
                cluster = [recent[-1]]
                for pivot in reversed(recent[:-1]):
                    if abs(pivot[1] - cluster[-1][1]) <= tolerance:
                        cluster.append(pivot)
                if len(cluster) >= 2:
                    levels.append(LiquidityLevel(
                        side, source, sum(p[1] for p in cluster) / len(cluster), cluster[-1][2]))
        return levels

    def _invalidate_active(self, token: str, bar: MinuteBar, tick: float):
        event = self.active.get(token)
        if not event or bar.start <= event.bar_start:
            return
        age = (bar.start - event.bar_start).total_seconds() / 60
        broken = ((bar.low is not None and bar.low < event.extreme - 2*tick)
                  if event.side == "CALL" else
                  (bar.high is not None and bar.high > event.extreme + 2*tick))
        reclaim_lost = ((bar.close is not None and bar.close <= event.level)
                        if event.side == "CALL" else
                        (bar.close is not None and bar.close >= event.level))
        if broken:
            self.active.pop(token, None)
            self.stats["sweep_invalidated"] += 1
        elif reclaim_lost:
            self.active.pop(token, None)
            self.stats["sweep_reclaim_lost"] += 1
        elif age > self.expiry:
            self.active.pop(token, None)
            self.stats["sweep_expired"] += 1

    def on_minute(self, bar: MinuteBar) -> SweepEvent | None:
        state = self.tokens.get(bar.token)
        if state is None:
            self.stats["unknown_token"] += 1
            return None
        unsafe = {"feed_gap", "out_of_order", "volume_reset"}
        if (bar.start.tzinfo is None or bar.end != bar.start + timedelta(minutes=1)
                or bar.high is None or bar.low is None or bar.close is None
                or unsafe.intersection(bar.reasons)):
            self.stats["ineligible_minute"] += 1
            return None
        rows = state.bars
        if rows and bar.start <= rows[-1].start:
            self.stats["duplicate_or_out_of_order_minutes"] += 1
            return None
        # Keep clean price-only minutes for pivots/opening range even if the
        # volume baseline was unavailable. They can never qualify as a sweep.
        rows.append(bar)
        self._invalidate_active(bar.token, bar, state.tick_size)
        if (bar.flow_quality != "good" or bar.volume_delta <= 0
                or bar.cvd_proxy_ratio is None):
            self.stats["ineligible_minute"] += 1
            return None
        if len(rows) < self.rvol_lookback + 1:
            self.stats["sweep_history_warming"] += 1
            return None
        prior_bars = list(rows)[:-1][-self.rvol_lookback:]
        if (len(prior_bars) < self.rvol_lookback
                or any(b.flow_quality != "good" for b in prior_bars)
                or any(prior_bars[i+1].start - prior_bars[i].start != timedelta(minutes=1)
                       for i in range(len(prior_bars)-1))):
            self.stats["sweep_volume_history_incomplete"] += 1
            return None
        prior_volumes = [b.volume_delta for b in prior_bars]
        average = sum(prior_volumes) / len(prior_volumes)
        relative_volume = bar.volume_delta / average if average > 0 else 0.0
        if relative_volume < self.min_rvol:
            self.stats["sweep_low_relative_volume"] += 1
            return None
        flow = float(bar.cvd_proxy_ratio)
        if not isfinite(flow):
            self.stats["sweep_invalid_flow"] += 1
            return None

        levels = self._daily_levels(bar.token, bar.start.date())
        levels.extend(self._opening_levels(list(rows)))
        levels.extend(self._structure_levels(list(rows), state.tick_size))
        penetration = max(state.tick_size * 2,
                          float(bar.close) * self.penetration_bps / 10_000)
        bullish, bearish = [], []
        for level in levels:
            if level.observed_at > bar.start:
                continue
            if (level.side == "support" and float(bar.low) < level.price - penetration
                    and float(bar.close) > level.price and flow >= self.min_flow):
                bullish.append(level)
            elif (level.side == "resistance" and float(bar.high) > level.price + penetration
                    and float(bar.close) < level.price and flow <= -self.min_flow):
                bearish.append(level)
        if bullish and bearish:
            self.stats["ambiguous_two_sided_sweep"] += 1
            return None
        if not bullish and not bearish:
            self.stats["no_sweep"] += 1
            return None
        side, candidates = ("CALL", bullish) if bullish else ("PUT", bearish)
        level = min(candidates, key=lambda item: abs(float(bar.close) - item.price))
        key = (bar.start, side, level.source, round(level.price / state.tick_size))
        if state.last_event_key == key:
            self.stats["sweep_duplicate_suppressed"] += 1
            return None
        state.last_event_key = key
        event = SweepEvent(bar.token, side, level.source, level.price,
                           float(bar.low if side == "CALL" else bar.high),
                           float(bar.close), bar.start, relative_volume, flow)
        self.active[bar.token] = event
        self.stats["sweeps_detected"] += 1
        self.stats[f"sweeps_{side.lower()}"] += 1
        self.stats[f"sweeps_from_{level.source}"] += 1
        return event
