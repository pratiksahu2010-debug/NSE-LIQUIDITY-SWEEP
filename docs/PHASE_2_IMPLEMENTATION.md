# Phase 2 — Explicit liquidity levels and 1m sweep detection

## Implemented
- Bounded per-token level engine with confirmed 1m swing highs/lows and equal-high/equal-low clustering.
- Previous trading-session high/low from completed 5m history; opening-range high/low only after every configured opening minute is present and clean.
- 1m sweep/reclaim requires wick penetration beyond a known level followed by a close back across it.
- Qualification requires a complete/good minute, RVOL against prior completed good minutes and correctly signed tick-rule cumulative-volume proxy.
- Two-sided ambiguous sweeps are rejected. Duplicate/out-of-order minutes are ignored. Active sweeps invalidate when the sweep extreme is broken and expire after a bounded interval.
- Events are recorded for Phase 3 MSS; no entry or Telegram alert is generated here.
- Corrected 1m OHLC so every valid price update contributes to OHLC even when cumulative volume does not change. Flow still uses cumulative-volume deltas only.

## Causality
- Swing pivots require completed, consecutive 1m left/right bars; the current candidate bar is excluded.
- RVOL requires the preceding configured number of consecutive good 1m bars. Missing minutes or partial volume history fail closed.
- An active sweep is invalidated if the swept extreme is broken or price closes back through the reclaimed level.
- Equal-level clusters use confirmed pivots from the preceding 60 minutes.
- PDH/PDL use the latest completed prior trading date, never current-day extrema.
- Opening range requires all configured minutes and is unavailable before its completion.
- Levels cannot be swept on or before their observation timestamp.

## Defaults
- Equal-level tolerance: 3 bps, minimum two instrument ticks.
- Sweep penetration: 1 bp, minimum two instrument ticks.
- Opening range: first 15 minutes.
- 1m RVOL: current volume delta versus preceding 20 good minutes.
- Existing liquidity RVOL and signed-flow thresholds are reused.

## Non-actions
- 5m MSS remains Phase 3. No options, Neon, Render, Telegram alerts or orders are changed.
