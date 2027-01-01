# Phase 1 — 1-minute live analytics foundation

## Scope
- Reuses the existing Angel One WebSocket owner, packet validation, bounded feed queue and tick consumer.
- Adds an independent per-token 1-minute analytics builder. It does not replace or alter the 5-minute CandleEngine or the current sweep/MSS path.
- Tracks exchange-time minute OHLC, cumulative-volume deltas, tick-rule signed-volume proxy, neutral volume, tick/trade-update counts, data-quality reasons and a bounded rolling history.
- Handles duplicate packets, out-of-order exchange timestamps, cumulative-volume resets, pre-open volume baselines, reconnect/queue-gap flags and late ticks.
- Uses cumulative day-volume deltas rather than summing LTQ: QUOTE updates can repeat the last-trade quantity, so summing LTQ risks counting the same trade repeatedly.
- The signed flow field is an estimated tick-rule proxy, not aggressor-side CVD.

## Session handling
- General F&O session is 09:15–15:45.
- An expiring FUTIDX contract stops at 15:30 on its expiry date.
- FUTSTK and non-expiring FUTIDX contracts retain the general 15:45 cutoff.
- The feed remains connected through the general close so stock derivatives continue receiving data. Each candle/analytics engine applies the mapped contract's own cutoff.

## Phase 1 acceptance
- Existing 5-minute tests and candle pipeline remain unchanged in their tick input and processing order.
- New deterministic replay tests cover cumulative-volume delta, tick-rule direction, duplicate suppression, repeated zero-volume quote updates, out-of-order ticks, volume resets, feed gaps and index expiry cutoff.
- No new runtime dependency.
- No Render deployment, secret change, broker login, Telegram send or order execution.
