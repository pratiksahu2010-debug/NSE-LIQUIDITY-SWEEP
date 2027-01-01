# Deep code audit — Angel F&O WebSocket bot

Audit basis: original `angel-fno-ws-main.zip` compared with the prior
`angel-fno-ws-liquidity-sweep-cvd-mss.zip`, followed by source review, targeted
changes and local tests. This is a static/code-level audit; it is not a live Angel
One, Telegram, Render or market-data certification.

## Phase-by-phase review

| Phase | Files reviewed | Result | Notes / changes |
|---|---|---|---|
| Configuration and deployment | `app/config.py`, `.env.example`, `render.yaml`, `requirements*.txt` | Hardened / caveats | Added range validation for the liquidity engine and corrected CI to install runtime plus development dependencies. Render Free still has ephemeral local storage. |
| Angel One authentication and REST | `app/broker.py` | Reviewed, not live-tested | TOTP, session reuse, token invalidation, history throttling and redaction reviewed. No real credentials or broker requests were used. |
| WebSocket protocol | `app/protocol.py` | Reviewed, not live-tested | QUOTE packet layout is fixed at 123 bytes; decode validates packet size, mode, exchange, token and basic numeric fields. Actual broker packet compatibility remains to be verified against a live session. |
| WebSocket lifecycle | `app/feed.py` | Hardened | Isolated the optional analytics callback so a CVD callback exception cannot block the primary candle pipeline. Reconnect, heartbeat, queue and stale-feed logic reviewed; no live socket test. |
| Candle construction and repair | `app/candles.py`, `app/clock.py` | Reviewed | 5-minute candle finalization, cumulative-volume handling, gaps and history repair reviewed. No lookahead change made here. |
| Instrument master and universe | `app/instruments.py`, `config/universe.txt` | Reviewed / caveat | Universe contains 100 names (4 indices + 96 stocks). Actual expiry/token resolution requires a current Angel One instrument master and was not network-tested. |
| Indicators and legacy trade management | `app/indicators.py`, `app/strategy.py` | Reviewed / retained | Existing 5-minute indicators and exit management retained. Added explicit metadata fields for the new engine and dispatch cooldown enforcement. |
| Liquidity / CVD / MSS | `app/liquidity.py` | Reworked | Added bounded per-token state, completed-bar ordering checks, normalized signed-LTQ flow, pivot confirmation, relative-volume gate, pending MSS timeout, stop-distance rejection, historical structure warm-up and session reset. |
| Service integration | `app/service.py` | Hardened | Historical bars now seed structure without retrospective alerts. A simultaneous new candidate can no longer overwrite an existing trade exit. Hybrid candidates respect the existing post-exit cooldown. |
| Ledger and persistence | `app/ledger.py` | Reviewed / blocker | SQLite transaction and idempotency logic reviewed. It is not Neon PostgreSQL. Render Free filesystem is ephemeral, so restart-safe ledger persistence is not guaranteed. |
| Telegram delivery | `app/telegram.py` | Reviewed, not live-tested | Persistent outbox and ambiguous-send handling reviewed. Actual Telegram delivery, rate limits and command polling were not exercised. |
| HTTP health and keepalive | `app/web.py`, `app/main.py` | Hardened | `/ping` remains silent with HTTP 204. `/health` now returns HTTP 503 when degraded so Render does not treat an unhealthy bot as healthy. |
| Automated tests | `tests/*`, `.github/workflows/ci.yml` | Expanded | Added tick ordering, warm-up, duplicate bars, sweep-to-MSS confirmation, pending expiry, session reset and exit-priority tests. CI now installs both runtime and dev requirements. |

## Verified locally

- Python compilation: passed (`compileall`).
- Unit suite: 67 passed using temporary local import shims for `ijson` and `pyotp` because those two runtime packages were not installed and package download was unavailable in this environment.
- The shims are not part of the project and are not included in the ZIP.
- Ruff was not available locally; CI is configured to run it after installing `requirements-dev.txt`.

## Remaining production blockers

1. **No separate 1-minute sweep stage.** The implemented entry engine uses completed 5-minute bars for sweep/reclaim and 5-minute MSS. It is not the requested 1m-detection / 5m-confirmation hybrid.
2. **CVD is a proxy.** Angel One QUOTE data used here does not provide trade aggressor side. Signed LTQ via the tick rule is an estimate, not true bid/ask CVD.
3. **Persistence is not Render-Free safe.** The ledger is SQLite. A Render Free restart can lose local state. Migrate the ledger to Neon PostgreSQL (or use persistent storage on an eligible paid service) before relying on restart-safe active-trade locks and delivery records.
4. **No actual option-contract selection.** The feed resolves NFO futures for underlying analysis. CALL/PUT means directional option bias; the bot does not yet resolve a liquid option strike/expiry or quote its premium/spread.
5. **No live integration verification.** Angel One authentication, live WebSocket packet behaviour, instrument master refresh, Telegram delivery and Render lifecycle were not exercised.
6. **No performance evidence.** There is no historical out-of-sample backtest, cost/slippage model or paper-trading record. The thresholds and setup score are not proven profitable.
7. **Calendar maintenance.** `config/nse_calendar.json` currently covers 2027 only and must be updated before the next calendar year.

## Release recommendation

Treat this ZIP as a hardened engineering candidate for sandbox/paper testing, **not a production-certified or profitable trading system**. Do not enable live reliance until the remaining blockers are addressed, dependencies are installed in a clean Python 3.12 environment, CI passes without shims, and end-to-end broker/Telegram tests plus historical and paper-trading validation are completed.
