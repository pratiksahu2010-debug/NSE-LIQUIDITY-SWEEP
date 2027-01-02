"""Incremental 5-minute indicators: EMA 9/21, session VWAP, Wilder RSI/ATR/DMI/ADX. O(1) per bar."""
from __future__ import annotations

from dataclasses import dataclass
from collections import deque
from math import sqrt


@dataclass(frozen=True, slots=True)
class Snap:
    start: object
    close: float
    high: float
    low: float
    ema9: float | None
    ema21: float | None
    vwap: float | None
    rsi: float | None
    atr: float | None
    pdi: float | None
    mdi: float | None
    adx: float | None
    count: int
    open: float | None = None
    ema50: float | None = None
    ema200: float | None = None
    bb_mid: float | None = None
    bb_upper: float | None = None
    bb_lower: float | None = None
    bb_width: float | None = None

    @property
    def ready(self) -> bool:
        return None not in (self.ema21, self.ema50, self.ema200, self.vwap, self.rsi, self.atr, self.adx, self.bb_upper, self.bb_lower)


class _Smooth:
    """Seeded with the mean of the first n values, then avg += alpha * (x - avg)."""

    def __init__(self, n: int, alpha: float):
        self.n, self.alpha = n, alpha
        self.seed: list[float] = []
        self.value: float | None = None

    def add(self, x: float) -> float | None:
        if self.value is None:
            self.seed.append(x)
            if len(self.seed) == self.n:
                self.value = sum(self.seed) / self.n
        else:
            self.value += self.alpha * (x - self.value)
        return self.value


class Indicators:
    def __init__(self, n: int = 14):
        self.ema9, self.ema21 = _Smooth(9, 2 / 10), _Smooth(21, 2 / 22)
        self.ema50, self.ema200 = _Smooth(50, 2 / 51), _Smooth(200, 2 / 201)
        self.closes = deque(maxlen=20)
        self.gain, self.loss, self.tr, self.pdm, self.mdm, self.adx = (
            _Smooth(n, 1 / n) for _ in range(6))
        self.prev: tuple[float, float, float] | None = None  # high, low, close
        self.day = None
        self.pv = self.vol = 0.0
        self.count = 0

    def update(self, start, o, h, low, c, v) -> Snap:
        if start.date() != self.day:
            self.day, self.pv, self.vol = start.date(), 0.0, 0.0
        self.pv += (h + low + c) / 3 * v
        self.vol += v
        self.count += 1
        rsi = atr = pdi = mdi = adx = None
        e9, e21 = self.ema9.add(c), self.ema21.add(c)
        e50, e200 = self.ema50.add(c), self.ema200.add(c)
        self.closes.append(float(c))
        bb_mid = bb_upper = bb_lower = bb_width = None
        if len(self.closes) == 20:
            bb_mid = sum(self.closes) / 20
            variance = sum((x - bb_mid) ** 2 for x in self.closes) / 20
            deviation = 2 * sqrt(variance)
            bb_upper, bb_lower = bb_mid + deviation, bb_mid - deviation
            bb_width = bb_upper - bb_lower
        if self.prev:
            ph, pl, pc = self.prev
            up, down = h - ph, pl - low
            g, ls = self.gain.add(max(c - pc, 0)), self.loss.add(max(pc - c, 0))
            atr = self.tr.add(max(h - low, abs(h - pc), abs(low - pc)))
            p = self.pdm.add(up if up > down and up > 0 else 0)
            m = self.mdm.add(down if down > up and down > 0 else 0)
            if g is not None:
                rsi = 100 * g / (g + ls) if g + ls else 50.0
            if atr:
                pdi, mdi = 100 * p / atr, 100 * m / atr
                adx = self.adx.add(100 * abs(pdi - mdi) / (pdi + mdi) if pdi + mdi else 0)
        self.prev = (h, low, c)
        return Snap(start, c, h, low, e9, e21, self.pv / self.vol if self.vol else None,
                    rsi, atr, pdi, mdi, adx, self.count, o, e50, e200,
                    bb_mid, bb_upper, bb_lower, bb_width)
