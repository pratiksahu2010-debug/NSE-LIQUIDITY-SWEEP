"""Deterministic, signal-engine backtest runner for completed 5-minute OHLCV CSVs.

CSV columns: timestamp,open,high,low,close,volume[,symbol].
Timestamps are candle-start times; naive timestamps are interpreted as Asia/Kolkata.
This runner reuses the production Strategy/EntryEngines and trade manager. It does not
simulate broker fills; costs and slippage are configurable conservative estimates.
"""
from __future__ import annotations

import argparse
import csv
import json
import math
from collections import defaultdict
from dataclasses import asdict, dataclass
from datetime import datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

from .config import Config
from .strategy import Exit, Signal, Strategy

IST = ZoneInfo("Asia/Kolkata")
BAR = timedelta(minutes=5)


@dataclass(frozen=True)
class Bar:
    start: datetime
    symbol: str
    values: tuple[float, float, float, float, float]


@dataclass
class ClosedTrade:
    symbol: str
    engine: str
    side: str
    entry_time: str
    exit_time: str
    entry: float
    exit: float
    initial_stop: float
    exit_reason: str
    gross_points: float
    estimated_cost_points: float
    estimated_slippage_points: float
    net_points: float
    r_multiple: float


def _timestamp(raw: str) -> datetime:
    value = datetime.fromisoformat(raw.strip().replace("Z", "+00:00"))
    return value.replace(tzinfo=IST) if value.tzinfo is None else value.astimezone(IST)


def load_bars(path: str | Path) -> dict[str, list[Bar]]:
    grouped: dict[str, list[Bar]] = defaultdict(list)
    with Path(path).open(newline="", encoding="utf-8-sig") as handle:
        reader = csv.DictReader(handle)
        required = {"timestamp", "open", "high", "low", "close", "volume"}
        if not reader.fieldnames or not required.issubset({x.strip().lower() for x in reader.fieldnames}):
            raise ValueError("CSV requires timestamp,open,high,low,close,volume and optional symbol columns")
        names = {x.strip().lower(): x for x in reader.fieldnames}
        for line, row in enumerate(reader, start=2):
            try:
                stamp = _timestamp(row[names["timestamp"]])
                symbol = (row.get(names.get("symbol", "")) or "SYMBOL").strip() or "SYMBOL"
                values = tuple(float(row[names[key]]) for key in ("open", "high", "low", "close", "volume"))
            except (TypeError, ValueError, KeyError) as exc:
                raise ValueError(f"invalid CSV row {line}: {exc}") from exc
            o, h, low, close, volume = values
            if (not all(math.isfinite(x) for x in values) or min(o, h, low, close) <= 0
                    or volume < 0 or h < max(o, close) or low > min(o, close) or low > h):
                raise ValueError(f"invalid OHLCV values on CSV row {line}")
            if stamp.minute % 5 != 0 or stamp.second or stamp.microsecond:
                raise ValueError(f"timestamp on row {line} is not a 5-minute candle start")
            grouped[symbol].append(Bar(stamp, symbol, values))
    if not grouped:
        raise ValueError("CSV contains no bars")
    for symbol, rows in grouped.items():
        rows.sort(key=lambda item: item.start)
        seen: set[datetime] = set()
        for item in rows:
            if item.start in seen:
                raise ValueError(f"duplicate candle timestamp for {symbol}: {item.start.isoformat()}")
            seen.add(item.start)
    return dict(grouped)


def _trade_record(symbol: str, signal: Signal, exit_event: Exit, exit_time: datetime,
                  cost_bps: float, slippage_bps: float) -> ClosedTrade:
    direction = 1.0 if signal.side == "CALL" else -1.0
    gross = (exit_event.price - signal.price) * direction
    cost = (signal.price + exit_event.price) * cost_bps / 10_000
    slip = (signal.price + exit_event.price) * slippage_bps / 10_000
    risk = abs(signal.price - signal.stop)
    net = gross - cost - slip
    return ClosedTrade(
        symbol=symbol, engine=signal.entry_engine, side=signal.side,
        entry_time=signal.snap.start.isoformat(), exit_time=exit_time.isoformat(),
        entry=signal.price, exit=exit_event.price, initial_stop=signal.stop,
        exit_reason=exit_event.reason, gross_points=round(gross, 6),
        estimated_cost_points=round(cost, 6), estimated_slippage_points=round(slip, 6),
        net_points=round(net, 6), r_multiple=round(net / risk, 6) if risk else 0.0,
    )


def run_backtest(groups: dict[str, list[Bar]], cfg: Config, cost_bps: float = 3.0,
                 slippage_bps: float = 2.0) -> dict:
    if cost_bps < 0 or slippage_bps < 0:
        raise ValueError("cost and slippage bps must be non-negative")
    strategy = Strategy(cfg)
    closed: list[ClosedTrade] = []
    pending: dict[str, tuple[Signal, datetime]] = {}
    latest: dict[str, Bar] = {}

    timeline = sorted((bar.start, symbol, bar) for symbol, rows in groups.items() for bar in rows)
    last_bar_of_day = {(symbol, bar.start.date()): bar.start
                       for symbol, rows in groups.items() for bar in rows}
    current_day = None
    for stamp, symbol, bar in timeline:
        if current_day is not None and stamp.date() != current_day:
            # Match the production daily cooldown/stat reset after all symbols' prior-day
            # last available candles have been processed and positions have been closed.
            strategy.new_day()
        current_day = stamp.date()
        token = symbol
        now = stamp + BAR + timedelta(seconds=6)
        latest[token] = bar
        signal_or_exit = strategy.add(token, [(stamp, bar.values)], now, eligible=True)
        if isinstance(signal_or_exit, Signal):
            strategy.open(signal_or_exit, now)
            pending[token] = (signal_or_exit, now)
        elif isinstance(signal_or_exit, Exit):
            item = pending.pop(token, None)
            if item:
                closed.append(_trade_record(symbol, item[0], signal_or_exit, now, cost_bps, slippage_bps))
        # Model the end-of-session square-off from the completed candle close.
        if token in pending:
            exit_event = strategy.on_price(token, bar.values[3], now)
            if exit_event:
                item = pending.pop(token)
                closed.append(_trade_record(symbol, item[0], exit_event, now, cost_bps, slippage_bps))
        # Never carry a simulated position across a missing overnight session close.
        if token in pending and last_bar_of_day[(token, stamp.date())] == stamp:
            item = pending.pop(token)
            strategy.trades.pop(token, None)
            signal = item[0]
            exit_event = Exit(token, signal.side, bar.values[3], signal.price,
                              "session_end_last_available_close",
                              int((now - item[1]).total_seconds() // 60),
                              exit_source="last_available_session_close")
            closed.append(_trade_record(symbol, signal, exit_event, now, cost_bps, slippage_bps))

    for token, (signal, opened_at) in list(pending.items()):
        bar = latest[token]
        end_time = bar.start + BAR + timedelta(seconds=6)
        exit_event = Exit(token, signal.side, bar.values[3], signal.price,
                          "end_of_dataset", int((end_time - opened_at).total_seconds() // 60),
                          exit_source="last_available_close")
        closed.append(_trade_record(token, signal, exit_event, end_time, cost_bps, slippage_bps))

    net_values = [trade.net_points for trade in closed]
    wins = [x for x in net_values if x > 0]
    losses = [x for x in net_values if x < 0]
    gross_profit, gross_loss = sum(wins), abs(sum(losses))
    cumulative = peak = max_drawdown = 0.0
    for value in net_values:
        cumulative += value
        peak = max(peak, cumulative)
        max_drawdown = max(max_drawdown, peak - cumulative)
    by_engine: dict[str, list[ClosedTrade]] = defaultdict(list)
    for trade in closed:
        by_engine[trade.engine].append(trade)

    def stats(rows: list[ClosedTrade]) -> dict:
        values = [x.net_points for x in rows]
        winners = sum(x > 0 for x in values)
        losers = sum(x < 0 for x in values)
        pos, neg = sum(x for x in values if x > 0), abs(sum(x for x in values if x < 0))
        return {
            "trades": len(rows), "wins": winners, "losses": losers,
            "win_rate_pct": round(100 * winners / len(rows), 2) if rows else 0.0,
            "net_points_per_unit": round(sum(values), 4),
            "average_net_points": round(sum(values) / len(rows), 4) if rows else 0.0,
            "expectancy_r": round(sum(x.r_multiple for x in rows) / len(rows), 4) if rows else 0.0,
            "profit_factor": round(pos / neg, 4) if neg else (None if pos == 0 else "inf"),
        }

    return {
        "data": {"symbols": len(groups), "bars": len(timeline),
                 "first_bar": timeline[0][0].isoformat(), "last_bar": timeline[-1][0].isoformat()},
        "assumptions": {"timeframe": "5m", "entry_fill": "signal candle close",
                        "exit_fill": "existing production trade manager OHLC close/stop estimate",
                        "cost_bps_per_side": cost_bps, "slippage_bps_per_side": slippage_bps,
                        "position_size": "1 underlying unit; points, not lot-adjusted INR",
                        "signals_only": True},
        "overall": {**stats(closed), "max_drawdown_points": round(max_drawdown, 4),
                    "gross_profit_factor": round(gross_profit / gross_loss, 4) if gross_loss else (
                        None if gross_profit == 0 else "inf")},
        "by_engine": {name: stats(rows) for name, rows in sorted(by_engine.items())},
        "trades": [asdict(item) for item in closed],
    }


def main() -> None:
    parser = argparse.ArgumentParser(description="Backtest the production 5-minute entry engines from OHLCV CSV")
    parser.add_argument("csv", help="5-minute OHLCV CSV with timestamp,open,high,low,close,volume[,symbol]")
    parser.add_argument("--output", default="backtest-report.json")
    parser.add_argument("--cost-bps", type=float, default=3.0, help="estimated transaction cost per side")
    parser.add_argument("--slippage-bps", type=float, default=2.0, help="estimated slippage per side")
    args = parser.parse_args()
    groups = load_bars(args.csv)
    cfg = Config.from_env()
    report = run_backtest(groups, cfg, args.cost_bps, args.slippage_bps)
    Path(args.output).write_text(json.dumps(report, indent=2, allow_nan=False), encoding="utf-8")
    print(json.dumps({key: report[key] for key in ("data", "assumptions", "overall", "by_engine")}, indent=2))


if __name__ == "__main__":
    main()
