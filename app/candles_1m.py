"""Independent one-minute tick analytics; does not alter the 5m candle pipeline.

Flow is estimated from positive changes in Angel One's cumulative day volume.
The sign is a tick-rule price-direction proxy, not aggressor-side CVD. LTQ is
not summed because QUOTE updates may repeat the last-trade quantity.
"""
from __future__ import annotations

from collections import Counter, deque
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta

from .clock import IST, MINUTE, Calendar
from .protocol import Tick


@dataclass(frozen=True, slots=True)
class MinuteBar:
    token: str
    start: datetime
    end: datetime
    open: int | None
    high: int | None
    low: int | None
    close: int | None
    volume_delta: int
    signed_volume: int
    neutral_volume: int
    cvd_proxy_ratio: float | None
    tick_count: int
    trade_updates: int
    flow_quality: str
    reasons: tuple[str, ...]


@dataclass
class _Minute:
    start: datetime
    open: int | None = None
    high: int | None = None
    low: int | None = None
    close: int | None = None
    first_ts: int = 0
    last_ts: int = 0
    volume_delta: int = 0
    signed_volume: int = 0
    neutral_volume: int = 0
    tick_count: int = 0
    trade_updates: int = 0
    reasons: set[str] = field(default_factory=set)


@dataclass
class _Token:
    instrument_type: str
    expiry: date
    day: date | None = None
    last_ts: int = 0
    last_volume: int | None = None
    last_price: int | None = None
    direction: int = 0
    gap_pending: bool = False
    buckets: dict[datetime, _Minute] = field(default_factory=dict)
    recent: deque = field(default_factory=lambda: deque(maxlen=256))
    recent_set: set = field(default_factory=set)
    last_finalized_end: datetime | None = None


class MinuteEngine:
    """Bounded, synchronous 1m builder fed from the existing validated tick stream."""

    def __init__(self, calendar: Calendar, grace_s: float = 5.0):
        self.cal = calendar
        self.grace = max(0.0, float(grace_s))
        self.tokens: dict[str, _Token] = {}
        self.stats: Counter = Counter()

    def register(self, token: str, instrument_type: str, expiry: date):
        current = self.tokens.get(token)
        if current is None or current.expiry != expiry or current.instrument_type != instrument_type:
            self.tokens[token] = _Token(instrument_type, expiry)

    def retain(self, tokens: set[str]):
        for token in set(self.tokens) - tokens:
            del self.tokens[token]

    def mark_gap(self, since_ms: int):
        since = datetime.fromtimestamp(since_ms / 1000, IST)
        for state in self.tokens.values():
            for bucket in state.buckets.values():
                if bucket.start + MINUTE > since:
                    bucket.reasons.add("feed_gap")
            state.gap_pending = True

    @staticmethod
    def _add_price(bucket: _Minute, tick: Tick):
        if bucket.open is None or tick.exch_ts < bucket.first_ts:
            bucket.open, bucket.first_ts = tick.ltp, tick.exch_ts
        if bucket.close is None or tick.exch_ts >= bucket.last_ts:
            bucket.close, bucket.last_ts = tick.ltp, tick.exch_ts
        bucket.high = tick.ltp if bucket.high is None else max(bucket.high, tick.ltp)
        bucket.low = tick.ltp if bucket.low is None else min(bucket.low, tick.ltp)

    def on_tick(self, tick: Tick) -> None:
        state = self.tokens.get(tick.token)
        if state is None:
            self.stats["unknown_token"] += 1
            return
        if tick.exch_ts <= 0 or tick.ltp <= 0 or tick.volume < 0:
            self.stats["invalid_tick"] += 1
            return
        if tick.exch_ts > tick.recv_ts + 60_000:
            self.stats["future_timestamp"] += 1
            return
        key = (tick.seq, tick.exch_ts, tick.volume, tick.ltp, tick.ltq)
        if key in state.recent_set:
            self.stats["duplicates"] += 1
            return
        if len(state.recent) == state.recent.maxlen:
            state.recent_set.discard(state.recent[0])
        state.recent.append(key)
        state.recent_set.add(key)

        ts = datetime.fromtimestamp(tick.exch_ts / 1000, IST)
        session = self.cal.session(ts.date(), state.instrument_type, state.expiry)
        if not session:
            self.stats["out_of_session"] += 1
            return
        if state.day != ts.date():
            state.day = ts.date()
            state.last_ts = 0
            state.last_volume = None
            state.last_price = None
            state.direction = 0
            state.gap_pending = False
            state.buckets.clear()
            state.last_finalized_end = None

        # Pre-open QUOTE packets establish the cumulative-volume baseline.
        if ts < session[0]:
            if tick.exch_ts >= state.last_ts:
                state.last_ts, state.last_volume, state.last_price = (
                    tick.exch_ts, tick.volume, tick.ltp)
            return
        if ts >= session[1]:
            self.stats["out_of_session"] += 1
            return

        start = session[0] + ((ts - session[0]) // MINUTE) * MINUTE
        if state.last_finalized_end is not None and start + MINUTE <= state.last_finalized_end:
            self.stats["late_after_close"] += 1
            return
        bucket = state.buckets.setdefault(start, _Minute(start))
        bucket.tick_count += 1
        if state.gap_pending:
            bucket.reasons.add("feed_gap")
            state.gap_pending = False

        if state.last_ts and tick.exch_ts < state.last_ts:
            bucket.reasons.add("out_of_order")
            self.stats["out_of_order"] += 1
            return

        # Price OHLC includes every valid exchange-time price update; cumulative
        # volume deltas are tracked independently for flow estimation.
        self._add_price(bucket, tick)
        if state.last_volume is None:
            bucket.reasons.add("volume_baseline_unavailable")
            self.stats["baseline_unavailable"] += 1
        elif tick.volume < state.last_volume:
            bucket.reasons.add("volume_reset")
            self.stats["volume_reset"] += 1
            state.direction = 0
        else:
            delta = tick.volume - state.last_volume
            if state.last_price is not None:
                if tick.ltp > state.last_price:
                    state.direction = 1
                elif tick.ltp < state.last_price:
                    state.direction = -1
            if delta > 0:
                self._add_price(bucket, tick)
                bucket.volume_delta += delta
                bucket.trade_updates += 1
                if state.direction > 0:
                    bucket.signed_volume += delta
                elif state.direction < 0:
                    bucket.signed_volume -= delta
                else:
                    bucket.neutral_volume += delta
        state.last_ts = tick.exch_ts
        state.last_volume = tick.volume
        state.last_price = tick.ltp

        # Retain only a small live window; a quiet/illiquid token cannot grow memory.
        cutoff = start - timedelta(minutes=3)
        for old in [key for key in state.buckets if key < cutoff]:
            state.buckets.pop(old, None)
            self.stats["unflushed_bucket_evicted"] += 1

    def flush(self, now: datetime) -> list[MinuteBar]:
        out: list[MinuteBar] = []
        for token, state in self.tokens.items():
            if state.day != now.date():
                continue
            for start in sorted(list(state.buckets)):
                end = start + MINUTE
                if now < end + timedelta(seconds=self.grace):
                    continue
                bucket = state.buckets.pop(start)
                if bucket.volume_delta <= 0 or bucket.open is None:
                    quality = "no_trade"
                elif bucket.reasons:
                    quality = "partial"
                else:
                    quality = "good"
                ratio = (bucket.signed_volume / bucket.volume_delta
                         if bucket.volume_delta > 0 else None)
                out.append(MinuteBar(
                    token, start, end, bucket.open, bucket.high, bucket.low, bucket.close,
                    bucket.volume_delta, bucket.signed_volume, bucket.neutral_volume,
                    ratio, bucket.tick_count, bucket.trade_updates, quality,
                    tuple(sorted(bucket.reasons))))
                state.last_finalized_end = max(state.last_finalized_end or end, end)
                self.stats[f"bars_{quality}"] += 1
        return out
