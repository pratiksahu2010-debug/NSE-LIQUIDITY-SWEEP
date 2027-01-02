# Current code audit — 5-minute Squeeze Breakout + Volume Impulse

Applied to `main`.
Base architecture: 5-minute-only Squeeze Breakout + Volume Impulse.
Scope: static review of the current source, service lifecycle, feed, candle builder, strategy,
ledger, broker history adapter, configuration, tests and Render manifest.

This is a code audit, not a live Angel One, Telegram or Render certification. No broker
credentials, orders or real trade signals were used.

## Current architecture

Angel One REST authentication and instrument master
→ one SmartAPI WebSocket owner
→ packet validation, de-duplication and bounded queue
→ tick consumer
→ completed 5-minute candle construction and gap repair
→ incremental EMA/BB/VWAP/RSI/ATR/DMI/ADX indicators
→ Squeeze Breakout and Volume Impulse entry engines
→ stop validation, per-candle ranking, cooldown and deduplication
→ SQLite signal/active-trade ledger and Telegram outbox
→ live LTP stop/square-off monitoring
→ HTTP /ping, /health and /symbols endpoints.

There is no 1-minute or 15-minute entry/context pipeline. Entry evaluation is based on
finalized 5-minute candles. The bot is signal-only and does not place broker orders.

## Fixes applied to main

| Area | Change |
|---|---|
| Historical warm-up and repair | Strategy.add now has an explicit live-management gate. Historical bars rebuild indicator state but cannot trigger active-trade exits. Only live finalized candles can manage candle-close exits. |
| Futures rollover | Mapping refresh keeps a retired contract subscribed while it has an active trade, reconstructing its contract metadata from the instrument master where possible. |
| Active-trade state | Strategy cleanup no longer deletes an active trade merely because its token is absent from the latest mapping. Ledger retention no longer deletes active-trade rows. |
| Retired-contract cleanup | After an explicit exit, an old contract subscription and its candle/indicator state are released when the current mapped contract differs. |
| Prior-session recovery | Active rows left from a prior date are archived in `trade_recovery` with their entry, stop, contract and reason before the active lock is cleared. They are surfaced as a health warning rather than silently deleted. |
| Broker history parsing | Naive Angel One candle timestamps are interpreted as IST. Malformed rows are skipped individually; timestamps, OHLC and volume are validated before ingestion. |
| History authentication recovery | HTTP 401 and Angel One JSON authentication error codes now propagate as AuthError, invalidating the shared session and pausing the history worker once instead of retrying each symbol and repeatedly attempting login. |
| Health diagnostics | Current instrument-master, per-symbol history and trade-recovery messages now map to explicit health components/codes. |
| Alert content | Removed obsolete sweep/MSS/CVD fields from current Squeeze/Volume Impulse alerts. |
| Configuration | Added finite-value, positive-range, cross-field, session-time, stop, volume, regime and boolean environment validation. |
| Dispatch and readiness | Missing contract metadata is handled without crashing dispatch. Symbol readiness reports the currently mapped contract rather than an old contract retained for trade management. /health remains degraded until mapping and all current contracts are warmed; Render uses /ping as liveness. |
| Live exit pricing | Duplicate, stale, out-of-order-old and excessively future-dated exchange packets are rejected before candle ingestion; they cannot refresh the per-symbol quote age or overwrite its LTP. Cached LTP is ignored for stop/square-off management after the configured stale-feed threshold. Candle finalization uses each contract's own accepted quote freshness, so another symbol's live ticks cannot certify a stalled symbol's partial candle. |

Regression tests cover historical-exit suppression, active-trade retention, prior-session archival,
contract rollover subscription, configuration validation, history-authentication backoff, health
classification, duplicate/stale/out-of-order/future quote handling, and per-symbol candle freshness.

## Important limitations still requiring user-side setup or live verification

1. **Render Free persistence:** SQLite on the default project filesystem is ephemeral. Restart-safe state requires a persistent disk on an eligible service or migration to a managed database. This branch does not invent a database URL or credentials.
2. **Historical trade recovery:** A trade still recorded as active from a previous date is archived as unverified. The bot deliberately does not fabricate an exit price or claim the position was squared off. The operator must reconcile it.
3. **Missing old-contract metadata:** If the broker instrument master no longer contains an active trade's token and the process has no previous in-memory contract metadata, the service preserves the trade state and raises a health warning, but cannot subscribe to a contract whose metadata is unavailable.
4. **NSE calendar:** The committed calendar is year-bounded. Add each new year's official holidays/special sessions before that year begins; an unknown year fails closed. The 2027 F&O holiday list is present. Muhurat trading on 29 October 2027 remains disabled until NSE publishes the special-session timings and they are added to `special_sessions`.
5. **Actual option selection:** CALL/PUT is directional bias on the futures contract. There is no option strike/expiry/premium/spread selector.
6. **External integrations:** Angel One authentication, current instrument-master schema, live WebSocket packet compatibility, Telegram delivery and Render lifecycle still require controlled live verification.
7. **Trading performance:** CI and code correctness do not establish profitability. Backtesting and paper validation are intentionally left to the user.

## Verification status

The latest main-branch CI run after the feed-integrity and history-authentication fixes passed
Ruff and **82 tests**. This verifies the automated suite, not a live broker/Telegram session.
A static source review cannot substitute for a clean deployment or live feed test.

## Release position

The merged changes address the lifecycle/data-integrity defects identified in the audit. Do not
describe the service as production-certified until branch CI passes, durable ledger storage is
configured, the calendar is current, and controlled broker/Telegram integration checks succeed.
