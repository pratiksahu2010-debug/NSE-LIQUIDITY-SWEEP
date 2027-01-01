# Phase 0 — Baseline Freeze and Source Audit

Repository: pratiksahu2010-debug/NSE-LIQUIDITY-SWEEP
Audited branch/ref: main
Baseline commit: 4be17f7db2661f04441d9506503398ba42f31440
Audit date: 2027-01-01

Scope: static review of application modules, configuration, tests, deployment files and the first GitHub Actions run. No broker credentials, Telegram calls, market-data session, Render deployment or Neon connection were used.

## 1. Baseline status

- Baseline frozen at the commit above for integration work.
- GitHub Actions run 53170868298 completed successfully on this commit.
- The workflow installed requirements.txt and requirements-dev.txt, ran ruff check ., and ran pytest -q; all steps report success.
- A local clone/test run was not possible because direct GitHub network access from the local container was unavailable. The successful GitHub Actions run is the verified test baseline; no test count is inferred from run metadata.
- No production service, Render setting, secret, or deployment was changed.

## 2. Existing architecture confirmed

Angel One REST auth/history/instrument master
→ single Angel One WebSocket owner
→ packet decode, deduplication and bounded queue
→ tick consumer
→ 5m CandleEngine and liquidity tick callback
→ 5m LiquiditySweepEngine
→ pending MSS and signal candidate
→ existing Strategy trade state
→ SQLite ledger and Telegram outbox
→ FastAPI health/symbols/ping endpoints

The single WebSocket owner, feed queue, reconnect logic, 5-minute candle repair, historical warm-up, Telegram sender/outbox and HTTP service are valuable existing components. Retain them unless a specific test proves a change is required.

## 3. Findings and severity

### P0 — Release blockers

| ID | Finding | Evidence / impact | Required treatment |
|---|---|---|---|
| P0-01 | No independent 1-minute sweep stage | Service.on_tick feeds LiquiditySweepEngine.on_tick; LiquiditySweepEngine._bucket groups flow into 5-minute buckets and on_bar consumes completed 5-minute candles. | Phase 1 adds independent 1-minute analytics/candles; Phase 2 moves sweep detection to that stream; Phase 3 retains 5-minute MSS. |
| P0-02 | CVD is only a tick-rule proxy | Decoded QUOTE Tick exposes LTP/LTQ but no explicit aggressor-side classification. First tick has no direction; unchanged-price ticks inherit prior direction. | Label as estimated signed-LTQ/tick-rule flow. Add coverage/quality fields; never label it true CVD. |
| P0-03 | No actual option contract resolution | parse_futures filters only FUTSTK/FUTIDX; service maps direction to CE/PE text without selecting option token, expiry, strike, premium or spread. | Phase 4 adds option-master parsing, selector, market-data subscription and liquidity checks. |
| P0-04 | SQLite is the only durable ledger | SignalLedger uses a local SQLite path; Render Free filesystem is not durable across restarts. | Phase 5 adds Neon PostgreSQL, migrations, transactions, idempotency and restart recovery. |
| P0-05 | No strategy performance evidence | CI proves software checks only; no OOS backtest, option spread/slippage model or paper-trading evidence exists in the repository. | Phase 7 adds realistic historical validation and live paper-trading acceptance gates. |

### P1 — Correctness, safety and reliability

| ID | Finding | Evidence / impact | Required treatment |
|---|---|---|---|
| P1-01 | Market-session close is inconsistent with the current F&O schedule | Config/calendar tests use 15:40. Current NSE schedule states 15:45 for stock derivatives and most index derivatives, with expiring index derivatives ending at 15:30. The bot's session model ends at 15:40. | Correct in Phase 1 after confirming official current NSE circular; model instrument-specific expiry cutoff rather than one global close. |
| P1-02 | Liquidity references are incomplete | Current engine derives strict swing pivots. It does not explicitly implement equal-high/low clustering, previous-day high/low or opening-range levels. Strict pivot comparisons do not identify equal highs/lows. | Phase 2 adds explicit, time-safe level providers and tests each level family. |
| P1-03 | MSS reference is not a separately confirmed minor structure pivot | Pending setup stores the sweep candle high/low as mss_level; subsequent 5m close must break that level. This differs from confirming a distinct latest minor swing level. | Phase 3 defines and tests the MSS reference precisely; do not silently change the threshold. |
| P1-04 | Configuration validation is incomplete | Config.__post_init__ validates liquidity and basic feed settings, but not all entry, volume, regime, exit and session thresholds. | Add complete finite/range/cross-field validation before enabling new settings. |
| P1-05 | Health/readiness semantics are mixed | /health is Render healthCheckPath; Service.errors only checks WebSocket state during session and does not explicitly expose all startup/worker readiness states. A healthy response outside session can precede successful mapping/warm-up. | Phase 6 separates liveness from readiness and exposes component state; /ping remains quiet HTTP 204. |
| P1-06 | Broker errors are over-classified during login | Broker.session wraps broad exceptions as AuthError, including possible transport/HTTP/JSON failures rather than invalid credentials. | Distinguish auth rejection, transient transport failure and malformed response while retaining redaction. |
| P1-07 | Protocol validation is narrow | protocol.decode checks packet size, mode, exchange, token, LTP, timestamp, volume and LTQ, but does not fully validate sequence/ATP/OHLC consistency. | Add malformed-packet tests; validate only fields whose semantics are confirmed from protocol documentation/live fixtures. |
| P1-08 | Service and ledger are synchronously coupled | Service calls SQLite methods inline; moving to async Neon cannot be done by swapping the connection without changing call ordering and transaction boundaries. | Phase 5 introduces a repository interface and explicit async transaction flow; update service and Telegram outbox callers together. |
| P1-09 | Contract refresh can prune state | refresh_mapping calls strategy.retain and ledger.retain; a token absent from a refreshed master can have in-memory and persisted active-trade state removed. | Define contract-roll/reconciliation policy; never silently discard an open signal lifecycle. |
| P1-10 | Calendar is year-bounded | nse_calendar.json lists only 2027; uncovered years are treated as closed and health-degraded. | Add annual calendar update process and fail-safe tests. |

### P2 — Maintainability and operations

| ID | Finding | Required treatment |
|---|---|---|
| P2-01 | Existing tests focus on 5m flow; no deterministic 1m replay suite exists. | Phase 1 creates replay fixtures for exchange-time ordering, duplicates, gaps, reconnects and zero-LTQ updates. |
| P2-02 | Symbol coverage reports 5m evaluation, not 1m sweep/MSS/option readiness. | Extend /symbols after each engine state exists. |
| P2-03 | Telegram text contains futures price/stop and CE/PE direction, not an actual option contract. | Phase 4/6 update message schema; keep underlying structural stop distinct from option premium risk. |
| P2-04 | CI is green but no dependency vulnerability/SBOM or Python patch-matrix check exists. | Keep dependencies minimal; run clean Python 3.12 CI and dependency audit when adding packages. |
| P2-05 | Instrument master response is fully read before streaming JSON parsing. | Measure memory before changing; if needed, stream HTTP response into parser with bounded memory. |

## 4. Cross-phase dependencies

1. Tick model → 1m aggregation → sweep detector. The 1m builder consumes the same validated tick stream; it must not create a second WebSocket owner.
2. 5m candles → structure history → MSS. MSS uses completed bars only; history seeds structure without retrospective signals.
3. Futures mapping → option master → option subscriptions. Underlying analysis and selected option instruments remain distinct.
4. Signal lifecycle → persistence repository → Telegram outbox. Signal reservation, active-trade state and outbox insertion remain atomic. Preserve duplicate and ambiguous-send semantics.
5. Session calendar → aggregation boundaries → expiry cutoff → exits. One global close time is insufficient for all derivatives under the current schedule.
6. Config validation → runtime health. Validate all new settings at startup without leaking secrets.
7. Render resource limits → feed queue and database pool. Keep bounded queues and a small pool; do not add a worker service without evidence.

## 5. Phase-wise acceptance gates

| Phase | Deliverable | Acceptance gate |
|---|---|---|
| 0 | Baseline and source audit | Baseline SHA fixed; existing CI green; risks and dependencies documented |
| 1 | 1m analytics/candles and corrected session model | Deterministic tick replay; no change to existing 5m outputs; correct instrument-specific session cutoffs |
| 2 | Explicit liquidity levels and 1m sweep state machine | Tests for swing/equal highs-lows/PDH/PDL/opening range, sweep/reclaim, invalidation and deduplication |
| 3 | 5m MSS confirmation and risk validation | Completed bars only, correct event ordering, timeout, no lookahead, bounded stop distance |
| 4 | Actual option selection | Valid master row, expiry/strike/lot/token, fresh quote, spread and liquidity checks; fail closed |
| 5 | Neon PostgreSQL repository | Migration, transaction, restart recovery, idempotency and outbox tests |
| 6 | Telegram and monitoring | Traceable alert schema; health/readiness semantics; /ping remains HTTP 204 empty |
| 7 | Historical/OOS and paper validation | Costs/slippage included; pre-agreed risk and expectancy criteria; no profitability claims before evidence |

## 6. Phase 0 exit decision

Baseline audit complete; implementation baseline is acceptable to proceed, but not production-ready. The successful CI run is a green software baseline, not live broker certification.

Phase 1 should first resolve exchange session semantics, 1-minute aggregation design, tick timestamp/quantity invariants, bounded memory and regression tests proving original 5-minute candle output is unchanged. Phase 2 must not begin until these checks pass.

## 7. Explicit non-actions

- No Render deployment, restart, service setting or environment variable was changed.
- No GitHub default-branch code was changed.
- No broker login, market-data connection, Telegram message or order was sent.
- No trading performance or profitability is claimed.
