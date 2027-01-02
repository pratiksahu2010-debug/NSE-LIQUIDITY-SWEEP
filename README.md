# Angel One F&O signal bot — 5-minute Squeeze Breakout + Volume Impulse

Signal-only NSE F&O futures scanner. It does not place broker orders. Both entry engines
use finalized 5-minute candles exclusively. Open-trade stop and exit management is retained
from the existing strategy module.

This is an engineering build, not a profitability claim. The new rules have not yet been
validated with out-of-sample backtests, realistic costs, or live paper trading.

## Selected entry engines

### Setup 1 — Squeeze Breakout

A completed breakout candle is eligible only when a squeeze has formed for at least five
consecutive completed candles, with the squeeze ending within the latest three completed
candles before breakout. Squeeze is measured with BB(20,2) width contraction: width must be
no more than 4% of the BB midline and no more than 80% of the median width over the configured
reference window. Both thresholds are configurable.

The breakout requires:
- Close above the current upper BB and the previous close at/below its previous upper BB
  for CALL; mirrored lower-band condition for PUT.
- Current volume at least 2.0x the average of the previous 20 completed candles.
- Close aligned with session VWAP and EMA200.
- Directional +DI/-DI alignment.
- Close in the top 25% of the candle range for CALL or bottom 25% for PUT.
- Candle range no greater than 2.0x ATR.

### Setup 2 — Volume Impulse

The close must break above the highest high or below the lowest low of the previous 20
completed 5-minute candles. Confirmation requires:
- Directional candle with real body at least 60% of its full range.
- Current volume at least 1.8x the average of the previous 20 completed candles.
- Close on the correct side of VWAP.
- EMA9/EMA21/EMA50 directional stack.
- ADX(14) above 20 and greater than its value three completed candles earlier.
- Directional +DI/-DI alignment.
- Candle range no greater than 2.0x ATR.

Open interest is not a required condition. The current Angel One historical-candle adapter
uses OHLCV and does not currently expose a validated OI series to this engine.

## Choppy-market filter

The common filter rejects a market only when both 20-bar directional efficiency and
EMA9/EMA21 separation normalized by ATR are weak. Defaults are efficiency below 0.20 and
EMA gap below 0.15 ATR. The filter can be disabled independently. Missing required indicator
or history inputs fail closed rather than generating a low-quality signal.

Every entry filter has an independent environment toggle. See .env.example.

## Indicators and warm-up

Incremental, dependency-free indicators:
- EMA 9, 21, 50 and 200
- Bollinger Bands (20, 2) and band width
- Session VWAP
- Wilder ATR(14), RSI(14), +DI/-DI and ADX(14)

The service requires at least 600 completed 5-minute candles per futures contract before
entry eligibility. It requests 28 calendar days of historical data (within Angel One's
published 100-day maximum for 5-minute requests); the service remains in
history_warming/degraded state if the broker returns fewer than the configured minimum.
History candles seed indicators only and are never dispatched as retrospective entries.
The live entry decision occurs only after a finalized 5-minute candle and the existing
freshness, session, cooldown, active-trade, and deduplication gates.

## Trade management

The existing trade lifecycle is intentionally retained:
- Hybrid ATR/confirmed-swing initial stop.
- Existing trailing-stop updates.
- Existing stop, EMA21, EMA9/21, DI, time-stop and square-off exits.
- Existing per-symbol active-trade guard, cooldown, SQLite ledger and Telegram outbox.

No target ladder is added or silently changed by this entry-engine replacement. The source
version's existing trade manager remains authoritative for exits. Futures prices are shown;
the bot does not select an option strike/expiry or execute orders.

Historical warm-up and gap-repair candles rebuild indicators but cannot trigger exits for an
open trade. Candle-close exits are evaluated only from live finalized 5-minute candles; live
LTP monitoring handles stop and square-off checks. During a futures rollover, an old contract
remains subscribed while its trade is active and is released after an explicit exit. If a
previous-session active trade is found after restart, it is archived as unverified and
reported by /health instead of being silently treated as closed.

## Backtesting

The repository includes a deterministic backtest runner that reuses the production
5-minute entry engines, initial stop logic, and existing candle-close trade manager.
It accepts timestamped OHLCV data and supports multiple symbols in one file.

CSV format (timestamps are candle-start times; include an explicit timezone where possible):

```csv
timestamp,open,high,low,close,volume,symbol
2027-01-04T09:15:00+05:30,100,102,99,101,125000,RELIANCE
```

Run locally:

```bash
python -m app.backtest path/to/5m_ohlcv.csv --output backtest-report.json
```

Optional estimated costs are specified per side:

```bash
python -m app.backtest path/to/5m_ohlcv.csv --cost-bps 3 --slippage-bps 2
```

The report includes overall and per-engine win rate, net points per underlying unit,
expectancy in initial-risk R, profit factor, drawdown, assumptions, and individual trades.
Defaults are 3 bps transaction costs plus 2 bps slippage per side. These are placeholders:
replace them with actual brokerage, statutory charges, bid/ask spread and instrument-specific
slippage before interpreting results. It models one underlying unit, not contract lot sizes.

Use at least 600 completed 5-minute bars per symbol to satisfy production warm-up. Use
chronological, survivorship-aware data with correct futures contract rolls and NSE sessions.
Split development, validation and untouched out-of-sample periods by date; never tune on the
out-of-sample segment. This runner does not fetch data, infer missing candles, simulate order
book fills, or establish profitability. Review trade logs and independently verify execution
assumptions before paper trading.

## Deploy

1. Use the merged `main` branch as the deployment source.
2. Render → New → Blueprint using `render.yaml`; keep one instance.
3. Set ANGEL_API_KEY, ANGEL_CLIENT_CODE, ANGEL_PASSWORD, ANGEL_TOTP_SECRET,
   TELEGRAM_BOT_TOKEN and TELEGRAM_CHAT_ID in Render's environment settings.
4. Confirm the service starts with `python -m app.main` and `/health` becomes healthy.
5. Check `/symbols`: each contract must be mapped, subscribed, warmed with at least 600
   completed 5-minute candles, and receiving finalized-candle evaluations.
6. Paper trade and validate before relying on alerts.

## Endpoints

- /ping — HTTP 204 liveness endpoint used by Render; it does not claim the strategy is ready.
- /health — readiness and component errors; remains degraded until contract mapping and
  600-bar warm-up are complete and required live-session components are healthy.
- /symbols — mapping, subscription, warm-up and finalized-candle evaluation state per symbol.

## Verification

Run:
```bash
pip install -r requirements-dev.txt
ruff check .
pytest -q
```

A passing unit suite is not a strategy-performance validation. Run walk-forward and
out-of-sample backtests with realistic brokerage, taxes, spread, slippage and execution delay.
Then paper trade before using alerts.

## Operational caveats

- Render Free local storage is ephemeral. SQLite ledger state and Telegram delivery records
  can be lost on restart. Use an eligible persistent disk mounted at /var/data and set
  LEDGER_PATH=/var/data/signal-ledger.sqlite3, or migrate the ledger to a managed database.
  The default Render Free blueprint does not provide durable SQLite storage.
- Angel One authentication, WebSocket packet behaviour and Telegram delivery still require
  end-to-end verification against the user's live accounts.
- The NSE holiday calendar and futures universe require ongoing maintenance.
