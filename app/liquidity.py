"""Causal liquidity-sweep, tick-rule CVD-proxy and 5m MSS signal engine.

CVD is estimated from signed last-traded quantity (LTQ) using the tick rule.
Angel One QUOTE packets do not expose trade aggressor side, so this is not true
bid/ask CVD. All structural decisions use completed bars only; no future bars are
read and an MSS can only confirm after the sweep candle has closed.
"""
from __future__ import annotations

from collections import defaultdict, deque
from dataclasses import dataclass
from datetime import datetime
from math import isfinite
from typing import Deque


@dataclass(frozen=True, slots=True)
class SweepSignal:
    side: str
    price: float
    stop: float
    sweep_level: float
    cvd_delta: float
    cvd_ratio: float
    mss_level: float
    bar_start: datetime
    relative_volume: float
    sweep_atr: float
    setup_score: float


class LiquiditySweepEngine:
    """Per-token, bounded state machine for sweep -> flow divergence -> MSS."""

    def __init__(self, lookback: int = 20, pivot: int = 2, sweep_atr: float = 0.10,
                 mss_buffer_atr: float = 0.05, max_wait: int = 3,
                 min_rvol: float = 1.20, min_cvd_ratio: float = 0.03,
                 max_stop_atr: float = 2.50, stop_buffer_atr: float = 0.10):
        if lookback < 8:
            raise ValueError("liquidity lookback must be >= 8")
        if pivot < 1 or pivot * 2 + 3 > lookback:
            raise ValueError("liquidity pivot must fit inside lookback")
        if not 0 < sweep_atr <= 1:
            raise ValueError("liquidity sweep ATR must be in (0, 1]")
        if not 0 <= mss_buffer_atr <= 1 or not 1 <= max_wait <= 10:
            raise ValueError("invalid MSS buffer or wait")
        if min_rvol <= 0 or not 0 <= min_cvd_ratio < 1:
            raise ValueError("invalid volume/CVD thresholds")
        if max_stop_atr <= 0 or stop_buffer_atr < 0:
            raise ValueError("invalid stop settings")

        self.lookback, self.pivot = lookback, pivot
        self.sweep_atr, self.mss_buffer_atr = sweep_atr, mss_buffer_atr
        self.max_wait, self.min_rvol = max_wait, min_rvol
        self.min_cvd_ratio, self.max_stop_atr = min_cvd_ratio, max_stop_atr
        self.stop_buffer_atr = stop_buffer_atr
        self.ticks: dict[str, tuple[datetime, float, int]] = {}
        self.delta: dict[tuple[str, datetime], float] = defaultdict(float)
        self.quantity: dict[tuple[str, datetime], int] = defaultdict(int)
        self.bars: dict[str, Deque[tuple]] = defaultdict(lambda: deque(maxlen=lookback + 2 * pivot + 10))
        self.pending: dict[str, dict] = {}
        self.last_bar: dict[str, datetime] = {}
        self.last_signal: dict[str, datetime] = {}
        self.stats: dict[str, int] = defaultdict(int)

    @staticmethod
    def _bucket(ts: datetime) -> datetime:
        return ts.replace(second=0, microsecond=0, minute=(ts.minute // 5) * 5)

    def on_tick(self, token: str, ts: datetime, price: float, qty: int) -> None:
        """Accumulate tick-rule signed LTQ; reject stale/out-of-order ticks."""
        if not token or ts.tzinfo is None or not isfinite(float(price)) or price <= 0:
            self.stats["invalid_ticks"] += 1
            return
        try:
            quantity = int(qty)
        except (TypeError, ValueError, OverflowError):
            self.stats["invalid_ticks"] += 1
            return
        if quantity <= 0:
            return

        prev = self.ticks.get(token)
        if prev is not None and (ts.date() != prev[0].date()):
            prev = None
        if prev is not None and ts < prev[0]:
            self.stats["out_of_order_ticks"] += 1
            return
        direction = 0 if prev is None else (1 if price > prev[1] else -1 if price < prev[1] else prev[2])
        self.ticks[token] = (ts, float(price), direction)
        if direction:
            key = (token, self._bucket(ts))
            self.delta[key] += quantity * direction
            self.quantity[key] += quantity

    def reset_session(self) -> None:
        """Discard intraday flow and unfinished setups at the NSE session boundary."""
        self.ticks.clear()
        self.delta.clear()
        self.quantity.clear()
        self.pending.clear()
        self.last_bar.clear()
        self.last_signal.clear()

    def warmup(self, token: str, bars: list[tuple]) -> None:
        """Seed price structure from completed historical bars without emitting signals.

        Each item is (start, open, high, low, close, volume). Historical flow is
        unavailable from the QUOTE stream, so warm-up CVD is deliberately zero.
        """
        hist = self.bars[token]
        for item in sorted(bars, key=lambda x: x[0]):
            if len(item) != 6:
                self.stats["invalid_warmup_bars"] += 1
                continue
            start, o, high, low, close, volume = item
            previous = self.last_bar.get(token)
            if previous is not None and start <= previous:
                continue
            try:
                values = tuple(map(float, (o, high, low, close, volume)))
            except (TypeError, ValueError, OverflowError):
                self.stats["invalid_warmup_bars"] += 1
                continue
            o, high, low, close, volume = values
            if (not isinstance(start, datetime) or start.tzinfo is None or
                    not all(isfinite(x) for x in values) or min(o, high, low, close) <= 0 or
                    volume < 0 or high < max(o, low, close) or low > min(o, high, close)):
                self.stats["invalid_warmup_bars"] += 1
                continue
            hist.append((start, o, high, low, close, volume, 0.0, 0))
            self.last_bar[token] = start
            key = (token, start)
            self.delta.pop(key, None)
            self.quantity.pop(key, None)

    def _confirmed_pivots(self, rows: list[tuple]) -> tuple[list[tuple[int, float]], list[tuple[int, float]]]:
        """Return pivots whose right-hand confirmation bars already exist."""
        highs, lows, n = [], [], self.pivot
        # Exclude the current bar and the last n bars from being pivots.
        for i in range(n, len(rows) - n - 1):
            high, low = rows[i][2], rows[i][3]
            neighbors = [j for j in range(i - n, i + n + 1) if j != i]
            if all(high > rows[j][2] for j in neighbors):
                highs.append((i, high))
            if all(low < rows[j][3] for j in neighbors):
                lows.append((i, low))
        return highs, lows

    def on_bar(self, token: str, bar: tuple) -> SweepSignal | None:
        """Consume one completed 5m bar: (start, open, high, low, close, volume, ATR)."""
        if len(bar) != 7:
            self.stats["invalid_bars"] += 1
            return None
        start, o, h, low, close, volume, atr = bar
        try:
            o, h, low, close, volume, atr = map(float, (o, h, low, close, volume, atr))
        except (TypeError, ValueError, OverflowError):
            self.stats["invalid_bars"] += 1
            return None
        if (not isinstance(start, datetime) or start.tzinfo is None or
                not all(isfinite(x) for x in (o, h, low, close, volume, atr)) or
                min(o, h, low, close) <= 0 or volume < 0 or atr <= 0 or
                h < max(o, low, close) or low > min(o, h, close)):
            self.stats["invalid_bars"] += 1
            return None
        previous_start = self.last_bar.get(token)
        if previous_start is not None and start <= previous_start:
            self.stats["duplicate_or_out_of_order_bars"] += 1
            return None
        self.last_bar[token] = start

        key = (token, start)
        cvd = self.delta.pop(key, 0.0)
        qty = self.quantity.pop(key, 0)
        hist = self.bars[token]
        hist.append((start, o, h, low, close, volume, cvd, qty))
        if len(hist) < max(8, self.pivot * 2 + 4):
            return None

        rows = list(hist)
        prior = rows[:-1]
        highs, lows = self._confirmed_pivots(rows)
        if not highs or not lows:
            self.stats["no_confirmed_structure"] += 1
            return self._advance_pending(token, rows[-1], atr)

        avg_volume = sum(x[5] for x in prior[-self.lookback:]) / min(self.lookback, len(prior))
        relative_volume = volume / avg_volume if avg_volume > 0 else 0.0
        if relative_volume < self.min_rvol:
            self.stats["low_relative_volume"] += 1
            return self._advance_pending(token, rows[-1], atr)

        low_idx, support = lows[-1]
        high_idx, resistance = highs[-1]
        # Compare signed flow accumulated after the prior pivot with the total
        # traded quantity over the same leg. This is a normalized tick-rule proxy.
        bull_flow = sum(x[6] for x in rows[low_idx + 1:])
        bull_qty = sum(x[7] for x in rows[low_idx + 1:])
        bear_flow = sum(x[6] for x in rows[high_idx + 1:])
        bear_qty = sum(x[7] for x in rows[high_idx + 1:])
        bull_ratio = bull_flow / bull_qty if bull_qty else 0.0
        bear_ratio = bear_flow / bear_qty if bear_qty else 0.0

        # Advance an older setup before considering a fresh sweep on this bar.
        confirmed = self._advance_pending(token, rows[-1], atr)
        if confirmed:
            return confirmed

        bullish = (low < support - self.sweep_atr * atr and close > support and
                   low < rows[low_idx][3] and bull_ratio >= self.min_cvd_ratio)
        bearish = (h > resistance + self.sweep_atr * atr and close < resistance and
                   h > rows[high_idx][2] and bear_ratio <= -self.min_cvd_ratio)
        if not (bullish or bearish):
            return None

        side = "CALL" if bullish else "PUT"
        extreme = low if bullish else h
        mss_level = h if bullish else low
        risk = close - (extreme - self.stop_buffer_atr * atr) if bullish else (extreme + self.stop_buffer_atr * atr) - close
        if risk <= 0 or risk > self.max_stop_atr * atr:
            self.stats["stop_distance_rejected"] += 1
            return None
        cvd_ratio = bull_ratio if bullish else bear_ratio
        # Transparent ranking only; not a calibrated probability or win-rate score.
        score = min(10.0, 4.0 + min(2.0, relative_volume - 1.0) * 1.5 + min(2.0, abs(cvd_ratio) * 10.0))
        self.pending[token] = {
            "side": side, "mss_level": mss_level, "extreme": extreme,
            "atr": atr, "cvd": bull_flow if bullish else bear_flow,
            "cvd_ratio": cvd_ratio, "age": 0, "sweep_level": support if bullish else resistance,
            "created": start, "relative_volume": relative_volume, "score": score,
        }
        self.stats["sweeps_detected"] += 1
        return None

    def _advance_pending(self, token: str, row: tuple, current_atr: float) -> SweepSignal | None:
        pending = self.pending.get(token)
        if not pending or pending["created"] == row[0]:
            return None
        pending["age"] += 1
        if pending["age"] > self.max_wait:
            self.pending.pop(token, None)
            self.stats["mss_expired"] += 1
            return None
        # Use ATR captured on the sweep candle so the threshold cannot drift.
        buffer = self.mss_buffer_atr * pending["atr"]
        close = row[4]
        if pending["side"] == "CALL" and close > pending["mss_level"] + buffer:
            stop = pending["extreme"] - self.stop_buffer_atr * pending["atr"]
        elif pending["side"] == "PUT" and close < pending["mss_level"] - buffer:
            stop = pending["extreme"] + self.stop_buffer_atr * pending["atr"]
        else:
            return None
        signal = SweepSignal(
            pending["side"], close, stop, pending["sweep_level"], pending["cvd"],
            pending["cvd_ratio"], pending["mss_level"], row[0],
            pending["relative_volume"], pending["atr"], pending["score"])
        self.pending.pop(token, None)
        self.last_signal[token] = row[0]
        self.stats["mss_confirmed"] += 1
        return signal
