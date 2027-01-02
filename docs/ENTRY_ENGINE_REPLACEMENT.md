# Replacement entry engine implementation notes

## Runtime path

Angel One QUOTE feed -> existing 5-minute CandleEngine -> incremental Indicators ->
EntryEngines -> existing candidate batching/ranking -> existing ledger/Telegram outbox.

Only finalized 5-minute candles are passed to the entry engines. The previous 5-minute
liquidity-sweep/CVD entry path and the separate 1-minute analytics subscription are no
longer part of the active service path. Tick callbacks remain accepted by Feed but do not
make entry decisions.

## Indicator contract

Indicators adds EMA50, EMA200, Bollinger(20,2) mid/upper/lower/width. Existing EMA9/21,
session VWAP and Wilder RSI/ATR/DMI/ADX remain incremental. Shared Snap.ready keeps its
previous meaning for existing trade-management and tests; EntryEngines independently
requires every indicator it consumes.

## Entry qualification

Setup 1 Squeeze Breakout:
- Five or more consecutive BB-width contraction bars.
- The contraction run must end within the latest three completed candles before breakout.
- Each squeeze bar has BB width / BB mid <= SQUEEZE_WIDTH_MAX_PCT and width <=
  SQUEEZE_WIDTH_MEDIAN_RATIO times the median of the configured preceding width sample.
- Breakout close crosses beyond BB(20,2), with the prior close at/inside its prior band.
- RVOL >= 2.0x, VWAP and EMA200 alignment, DI direction, close in the outer 25%,
  and range <= 2 ATR; each confirmation gate is separately configurable.

Setup 3 Volume Impulse:
- Break above/below the prior 20 completed 5-minute candles' high/low.
- Body/range >= 60%, RVOL >= 1.8x, VWAP alignment, EMA9/21/50 stack,
  ADX(14) > 20 and greater than its value three completed candles earlier,
  directional DI, and range <= 2 ATR.
- Each confirmation gate is separately configurable. OI is not used because the current
  Angel One history adapter does not expose a validated OI stream.

Shared chop filter:
- Reject only if 20-bar directional efficiency and EMA9/EMA21 gap normalized by ATR
  are both below their configured thresholds. It can be disabled independently.

## Readiness and lifecycle

At least 600 completed 5-minute candles are required before entries are enabled. Service
requests 28 calendar days of history per contract and remains warming/degraded if fewer
than the configured minimum are returned. Historical bars seed indicators but are passed
with live=False, so they cannot enqueue retrospective entries.

The active trade manager and hybrid stop code were not modified: initial ATR/swing stop,
trailing logic, EMA/DI/time/square-off exits, active-trade guard, cooldown, ledger, candidate
batching and Telegram outbox remain the existing implementation.

## Validation boundaries

Unit tests cover indicator readiness, squeeze and impulse qualification, filter switches,
and Strategy integration metadata. GitHub Actions must still pass the complete Ruff and
pytest suite. This is not evidence of strategy profitability or live broker compatibility;
out-of-sample backtesting, cost/slippage modeling and paper trading remain necessary.
