"""socket -> feed -> candle engine -> strategy -> Telegram, with history warm-up and gap repair."""
from __future__ import annotations

import asyncio
import logging
from collections import Counter
from datetime import datetime, timedelta

from . import protocol
from .broker import AuthError, Broker
from .candles import FINALIZED, REPAIR_PENDING, CandleEngine
from .clock import BUCKET, Calendar, Clock
from .feed import Feed
from .instruments import Contract, load_universe, parse_futures, resolve, tradingview_url
from .ledger import SignalLedger
from .strategy import Exit, Signal, Strategy, Trade
from .telegram import Telegram

log = logging.getLogger("service")
WARMUP_DAYS = 28  # enough sessions to retrieve the required 600 completed 5-minute bars
CANDIDATE_COLLECTION_WINDOW = timedelta(seconds=2)
MAX_DISPATCH_LATENESS = timedelta(seconds=2)


class Service:
    def __init__(self, cfg, clock=None, broker=None, telegram=None, ws_url=protocol.URL):
        self.cfg = cfg
        self.clock = clock or Clock()
        self.cal = Calendar(cfg.calendar_file, cfg.session_open, cfg.session_close)
        self.broker = broker or Broker(cfg, self.clock)
        self.engine = CandleEngine(self.cal, cfg.grace_s)
        self.strategy = Strategy(cfg)
        self.ledger = SignalLedger(cfg.ledger_path)
        self.restored_trade_rows = self.ledger.active_trades(self.clock.now().date())
        for row in self.restored_trade_rows:
            self.strategy.trades[row["token"]] = Trade(
                row["side"], row["entry"], row["stop"],
                datetime.fromisoformat(row["opened_at"]), datetime.fromisoformat(row["bar_start"]))
        self.telegram = telegram or Telegram(cfg.telegram_bot_token, cfg.telegram_chat_id, self.health_text, ledger=self.ledger)
        self.feed = Feed(cfg, self.broker, self.clock, self.cal, self.engine,
                         self.on_candles, self.event, ws_url, on_tick=self.on_tick,
                         on_gap=self.on_gap)
        self.universe: list[str] = []
        self.contracts: dict = {}
        self.names: dict = {}  # token -> Contract
        self.mapping_errors: dict = {}
        self.mapping_at: datetime | None = None
        self.config_errors: list[str] = []
        self.warmed: set[str] = set()
        self.evaluation: dict[str, dict] = {}  # token -> last live finalized candle evaluation
        self.pending: dict[str, dict] = {}  # token -> {bar start: attempts}
        self.retry_at: dict[str, datetime] = {}
        self.candidate_batches: dict[datetime, list[Signal]] = {}
        self.candidate_deadlines: dict[datetime, datetime] = {}
        self.sealed_candidate_bars: set[datetime] = set()
        self.sent_per_bar: Counter = Counter()
        self.stats: Counter = Counter()
        self.mapping_error: str | None = None
        self.history_errors: dict[str, str] = {}
        self.history_auth_retry_at: datetime | None = None
        self.day = self.clock.now().date()  # preserve any restored same-session active trade
        self.started = self.clock.time()

    def event(self, kind: str, detail: str):
        log.info("%s: %s", kind, detail)

    # ---- data flow -------------------------------------------------------
    def eligible(self, token: str, start: datetime) -> bool:
        """No entry while today's series has a hole that history has not yet filled."""
        return token in self.warmed and not any(
            s.date() == start.date() and s <= start for s in self.pending.get(token, ()))

    def on_tick(self, tick):
        # Entry engines consume finalized 5-minute candles only.
        return None

    def on_gap(self, since_ms: int):
        return None

    def on_bars(self, token: str, bars: list, live: bool = False):
        """Apply completed 5-minute bars; entries are evaluated only on live closes."""
        if not bars:
            return
        items = [(s, (o / 100, h / 100, low / 100, c / 100, v))
                 for s, (o, h, low, c, v) in bars]
        newest = max(s for s, _ in items)
        prior_trade = self.strategy.trades.get(token)
        prior_stop = prior_trade.stop if prior_trade else None
        result = self.strategy.add(
            token, items, self.clock.now(), live and self.eligible(token, newest),
            manage_trade=live,
        )
        if live:
            state = self.evaluation.setdefault(token, {"count": 0})
            state["count"] += 1
            state["bar_start"] = newest.isoformat()
            state["evaluated_at"] = self.clock.now().isoformat()
        if isinstance(result, Signal) and live:
            self.queue_candidate(result)
        elif result:
            self.send_exit(result)
        else:
            active = self.strategy.trades.get(token)
            if active and prior_stop is not None and active.stop != prior_stop:
                self.ledger.update_stop(token, active.side, active.stop)

    def on_candles(self, candles):
        for c in candles:
            if c.state == FINALIZED:
                self.pending.get(c.token, {}).pop(c.start, None)
                self.on_bars(c.token, [(c.start, (c.open, c.high, c.low, c.close, c.volume))], live=True)
            elif c.state == REPAIR_PENDING:
                self.pending.setdefault(c.token, {}).setdefault(c.start, 0)

    def queue_candidate(self, signal: Signal):
        """Collect candidates for 2s from the first finalized candidate of this candle."""
        bar = signal.snap.start
        now = self.clock.now()
        # A completed batch is immutable; late arrivals cannot reopen it.
        if bar in self.sealed_candidate_bars:
            self.stats["signals_stale_candidate_expired"] += 1
            return
        # CandleEngine waits for its grace period before FINALIZED is emitted.
        max_age = timedelta(seconds=self.cfg.grace_s + self.cfg.tick_s + 2.0)
        if now > bar + BUCKET + max_age:
            self.stats["signals_stale_candidate_expired"] += 1
            return
        deadline = self.candidate_deadlines.setdefault(
            bar, now + CANDIDATE_COLLECTION_WINDOW)
        if now >= deadline:
            self.stats["signals_stale_candidate_expired"] += 1
            return
        self.candidate_batches.setdefault(bar, []).append(signal)

    def dispatch(self):
        """Rank each exact candle group after its 2s collection window."""
        now = self.clock.now()
        ready_bars = sorted(
            bar for bar, deadline in self.candidate_deadlines.items() if now >= deadline
        )
        for bar in ready_bars:
            deadline = self.candidate_deadlines.pop(bar)
            candidates = self.candidate_batches.pop(bar, [])
            self.sealed_candidate_bars.add(bar)
            if now > deadline + MAX_DISPATCH_LATENESS:
                self.stats["signals_stale_batch_expired"] += len(candidates)
                continue
            batch = [s for s in candidates if s.snap.start == bar]
            self.stats["signals_candle_identity_mismatch"] += len(candidates) - len(batch)
            # P5 score is primary; ADX and P3 volume score break ties.
            batch.sort(key=lambda s: (-s.quality_score, -s.snap.adx, -s.volume_score))
            for s in batch:
                if self.sent_per_bar[bar] >= self.cfg.max_signals_per_bar:
                    self.stats["signals_capped"] += 1
                    continue
                if s.token in self.strategy.trades:
                    self.stats["signals_active_trade_blocked"] += 1
                    continue
                if self.strategy.cooldown.get(s.token, now) > now:
                    self.stats["signals_cooldown_blocked"] += 1
                    continue
                c = self.names.get(s.token)
                if c is None:
                    self.stats["signals_missing_contract_metadata"] += 1
                    continue
                x = s.snap
                ema50 = f"{x.ema50:.2f}" if x.ema50 is not None else "n/a"
                ema200 = f"{x.ema200:.2f}" if x.ema200 is not None else "n/a"
                icon, opt = ("🟢", "CE") if s.side == "CALL" else ("🔴", "PE")
                message = (
                    f"{icon} {s.side} ({opt}) {c.underlying}\n"
                    f"Fut {c.symbol}: {s.price:.2f}\nStop (fut): {s.stop:.2f}\n"
                    f"EMA9/21/50/200 {x.ema9:.2f}/{x.ema21:.2f}/{ema50}/{ema200} | VWAP {x.vwap:.2f}\n"
                    f"RSI {x.rsi:.0f} | ADX {x.adx:.0f} | +DI {x.pdi:.0f} -DI {x.mdi:.0f}\n"
                    f"Volume RVOL {s.relative_volume:.2f}x ({s.volume_classification})\n"
                    f"Market filter: {s.market_regime}\n"
                    f"Setup score: {s.quality_score:.1f}/10 (ranking heuristic)\n"
                    f"Engine: {s.entry_engine}\n"
                    + f"5m candle closed {(bar + BUCKET):%H:%M}\n"
                    f"📊 TradingView: {tradingview_url(c.underlying)}")
                delivery_key = self.ledger.reserve_entry(s, now, message, 300, symbol=c.underlying)
                if delivery_key is None:
                    self.stats["signals_duplicate_or_active"] += 1
                    continue
                self.sent_per_bar[bar] += 1
                self.strategy.open(s, now)
                self.telegram.send(message, key=delivery_key)

    def send_exit(self, e: Exit):
        c = self.names.get(e.token)
        message = (f"⚪ EXIT {e.side} {c.underlying if c else e.token} @ {e.price:.2f}\n"
                   f"Reason: {e.reason}\n")
        if e.stop_trigger is not None:
            slippage = e.adverse_slippage or 0.0
            message += (f"Stop trigger: {e.stop_trigger:.2f}\n"
                        f"Adverse slippage: {slippage:+.2f} pts\n")
        message += (f"Exit source: {e.exit_source}\n"
                    f"Fut points: {e.points:+.2f} in {e.minutes} min\n"
                    "Price is observed/estimated, not a confirmed broker fill.")
        delivery_key = self.ledger.close_trade(e.token, message, 1800)
        if delivery_key is None:
            delivery_key = f"exit:{e.token}:{e.side}:{e.entry:.4f}:{e.reason}"
        self.telegram.send(message, ttl=1800, key=delivery_key)
        # Once the old-contract position is explicitly closed, release its
        # temporary subscription and indicator state.
        if c is not None:
            current = self.contracts.get(c.underlying)
            if current is not None and current.token != e.token:
                self.names.pop(e.token, None)
                self.engine.retain(set(self.names))
                self.strategy.retain(set(self.names))
                self.warmed.discard(e.token)
                self.pending.pop(e.token, None)
                self.feed.set_tokens(list(self.names))

    async def candle_loop(self):
        while True:
            now = self.clock.now()
            if now.date() != self.day:
                self.day = now.date()
                self.strategy.new_day()
                self.ledger.active_trades(now.date())
                self.sent_per_bar.clear()
                self.pending.clear()
                self.candidate_batches.clear()
                self.candidate_deadlines.clear()
                self.sealed_candidate_bars.clear()
            self.feed.drain()  # apply queued ticks before closing a bucket
            # Candle confirmation is per contract: one active symbol must not
            # certify another symbol's stalled/partial candle as complete.
            alive_by_token = {
                token: sub.last_recv
                for token, sub in self.feed.subs.items()
                if sub.received and sub.last_recv
            }
            self.on_candles(self.engine.flush(now, alive_by_token))
            self.dispatch()
            if self.feed.in_session():
                for token in list(self.strategy.trades):
                    sub = self.feed.subs.get(token)
                    if (sub and sub.ltp and sub.received and sub.last_recv
                            and self.clock.ms() - sub.last_recv <= self.cfg.stale_s * 1000):
                        if e := self.strategy.on_price(token, sub.ltp / 100, now):
                            self.send_exit(e)
            await asyncio.sleep(self.cfg.tick_s)

    # ---- history: warm-up and repair --------------------------------------
    def _complete(self, bars: dict, token: str) -> list:
        now = self.clock.now()
        contract = self.names.get(token)
        out = []
        for start, bar in bars.items():
            session = (self.cal.session(start.date(), contract.instrument_type, contract.expiry)
                       if contract else self.cal.session(start.date()))
            if session and session[0] <= start < session[1] and start + BUCKET <= now:
                out.append((start, bar))
        return sorted(out)

    async def load(self, token: str):
        """Warm up a new contract, or re-read the buckets the live feed could not confirm."""
        now = self.clock.now()
        warm = token not in self.warmed
        holes = {s: n for s, n in self.pending.get(token, {}).items()
                 if now >= s + BUCKET + timedelta(seconds=self.cfg.history_lag_s)}
        if not warm and not holes:
            return
        start = now - timedelta(days=WARMUP_DAYS) if warm else min(holes)
        bars = self._complete(await self.broker.candles(token, start, now), token)
        if warm and len(bars) < self.cfg.min_bars:
            raise RuntimeError(f"history insufficient: {len(bars)}/{self.cfg.min_bars} completed 5-minute bars")
        for s, b in bars:
            if s.date() == now.date():
                self.engine.mark_done(token, s)
        for s, _ in bars:
            self.pending.get(token, {}).pop(s, None)
        self.warmed.add(token)
        if bars:
            self.on_bars(token, bars)
        left = self.pending.get(token, {})
        for s in holes:
            if s in left:
                left[s] += 1
                if left[s] >= 3:  # genuinely no trade in that bucket
                    del left[s]

    async def history_loop(self):
        while True:
            now = self.clock.now()
            if self.history_auth_retry_at and now < self.history_auth_retry_at:
                await asyncio.sleep(max(self.cfg.tick_s, min(
                    30, (self.history_auth_retry_at - now).total_seconds())))
                continue
            self.history_auth_retry_at = None
            for token in list(self.names):
                if self.retry_at.get(token, now) > self.clock.now():
                    continue
                if token in self.warmed and not self.pending.get(token):
                    continue
                try:
                    await self.load(token)
                    self.history_errors.pop(token, None)
                    self.retry_at[token] = self.clock.now() + timedelta(seconds=30)
                except AuthError as e:
                    # Authentication is shared by every token. Back off once for
                    # the whole history worker rather than sleeping once per symbol.
                    self.history_errors[token] = str(e)
                    delay = 900 if self.broker.failures >= 3 else 30
                    self.history_auth_retry_at = self.clock.now() + timedelta(seconds=delay)
                    break
                except Exception as e:
                    self.history_errors[token] = self.broker.redact(f"{type(e).__name__}: {e}")
                    self.retry_at[token] = self.clock.now() + timedelta(seconds=60)
            await asyncio.sleep(max(self.cfg.tick_s, 2))

    # ---- instruments -------------------------------------------------------
    async def refresh_mapping(self):
        today = self.clock.now().date()
        rows = await asyncio.to_thread(parse_futures, await self.broker.master())
        found, errors = resolve(rows, self.universe, today, self.cfg.rollover_days)
        if not found:
            raise ValueError("instrument master resolved no contracts")
        self.contracts, self.mapping_errors = found, errors
        previous_names = dict(self.names)
        new_names = {c.token: c for c in found.values()}

        # Keep an old futures contract subscribed while its trade is still open.
        # A nearest-expiry refresh must never orphan an active position.
        active_tokens = set(self.strategy.trades)
        master_by_token = {str(row.get("token", "")): row for row in rows}
        for token in active_tokens:
            if token in new_names:
                continue
            contract = previous_names.get(token)
            if contract is None:
                row = master_by_token.get(token)
                if row:
                    try:
                        expiry = datetime.strptime(str(row["expiry"]), "%d%b%Y").date()
                        tick_size = float(row["tick_size"]) / 100.0
                        contract = Contract(
                            str(row.get("name", "")).upper(), token, str(row["symbol"]),
                            "NFO", expiry, int(row["lotsize"]), tick_size,
                            str(row.get("instrumenttype", "FUTSTK")),
                        )
                    except (KeyError, TypeError, ValueError, OverflowError):
                        contract = None
            if contract is not None:
                new_names[token] = contract
            else:
                self.stats["active_contract_metadata_missing"] += 1

        self.names = new_names
        for c in self.names.values():
            self.engine.register(c.token, c.underlying, c.symbol, c.expiry, c.instrument_type)
        tokens = set(self.names)
        self.engine.retain(tokens)
        self.strategy.retain(tokens)
        # The ledger owns trade identity and must not delete an open trade just
        # because its token is no longer the nearest-expiry contract.
        self.warmed &= tokens
        self.pending = {token: state for token, state in self.pending.items() if token in tokens}
        self.retry_at = {token: stamp for token, stamp in self.retry_at.items() if token in tokens}
        self.history_errors = {token: detail for token, detail in self.history_errors.items()
                               if token in tokens}
        self.evaluation = {token: state for token, state in self.evaluation.items() if token in tokens}
        self.feed.set_tokens(list(self.names))
        self.mapping_at = self.clock.now()
        self.mapping_error = None

    async def mapping_loop(self):
        while True:
            now = self.clock.now()
            cut = now.replace(hour=8, minute=30, second=0, microsecond=0)
            stale = now >= cut and (self.mapping_at is None or self.mapping_at < cut)
            if not self.contracts or (stale and not self.feed.in_session()):
                try:
                    await self.refresh_mapping()
                except Exception as e:
                    self.mapping_error = self.broker.redact(f"contract list: {type(e).__name__}: {e}")
                    await asyncio.sleep(120)
            await asyncio.sleep(max(self.cfg.tick_s, 30) if self.contracts else self.cfg.tick_s)

    # ---- health ------------------------------------------------------------
    def errors(self) -> list[str]:
        out = list(self.config_errors)
        if out:
            return out
        f, now = self.feed, self.clock.now()
        if now.year not in self.cal.years:
            out.append(f"no NSE holiday calendar for {now.year}")
        if self.broker.failures:
            out.append(f"Angel One login: {self.broker.last_error}")
        if not self.contracts and not self.mapping_error:
            out.append("instrument mapping not initialized")
        if self.mapping_error:
            out.append(f"instrument master: {self.mapping_error}")
        if self.mapping_errors:
            out.append("unresolved symbols: " + "; ".join(
                f"{name}: {self.mapping_errors[name]}" for name in sorted(self.mapping_errors)))
        for token, detail in sorted(self.history_errors.items()):
            contract = self.names.get(token)
            label = contract.underlying if contract else token
            out.append(f"history {label}: {detail}")
        orphaned = self.ledger.recovery_count()
        if orphaned:
            out.append(f"unverified prior-session trades archived: {orphaned}; review before relying on signals")
        unmonitored_trades = set(self.strategy.trades) - set(self.names)
        if unmonitored_trades:
            out.append(
                f"active trade contract metadata missing for {len(unmonitored_trades)} token(s); "
                "old contract cannot be monitored"
            )
        required_tokens = {c.token for c in self.contracts.values()}
        warmed_required = len(required_tokens & self.warmed)
        if required_tokens and warmed_required < len(required_tokens):
            out.append(f"warm-up incomplete: {warmed_required}/{len(required_tokens)}")
        if f.in_session():
            if f.state != "HEALTHY":
                out.append(f"websocket {f.state}: {f.last_error or 'waiting for data'}")
            bad = set(f.missing()) | set(f.stale())
            if bad:
                names = sorted(self.names[t].underlying for t in bad if t in self.names)
                out.append(f"no fresh ticks ({len(names)}): {', '.join(names[:10])}")
        if self.telegram.error:
            out.append(f"telegram: {self.telegram.error}")
        if self.stats["worker_restarts"]:
            out.append(f"worker restarts: {self.stats['worker_restarts']}")
        return out


    def symbol_status(self) -> dict:
        """Per-underlying visibility: mapping, warm-up, live feed and last strategy evaluation."""
        now = self.clock.now()
        in_session = self.feed.in_session()
        # Status must describe the currently selected contract, not an older
        # still-subscribed contract retained solely to manage an open trade.
        by_underlying = {underlying: (contract.token, contract)
                         for underlying, contract in self.contracts.items()}
        symbols = []
        counts: Counter = Counter()
        stale_cut_ms = self.clock.ms() - self.cfg.stale_s * 1000
        for underlying in self.universe:
            mapped = by_underlying.get(underlying)
            if not mapped:
                status = "unresolved"
                item = {"symbol": underlying, "status": status, "mapped": False,
                        "subscribed": False, "warmed": False, "ticks_received": 0,
                        "evaluations": 0, "last_evaluated_candle": None}
            else:
                token, contract = mapped
                sub = self.feed.subs.get(token)
                evaluation = self.evaluation.get(token, {})
                series = self.strategy.series.get(token)
                completed_bars = series.cur.count if series and series.cur else 0
                last_eval = evaluation.get("evaluated_at")
                age = None
                if last_eval:
                    age = max(0.0, (now - datetime.fromisoformat(last_eval)).total_seconds())
                if not in_session:
                    status = "market_closed"
                elif not sub or not sub.sent:
                    status = "not_subscribed"
                elif token not in self.warmed:
                    status = "history_warming"
                elif not sub.received:
                    status = "waiting_for_tick"
                elif sub.last_recv < stale_cut_ms:
                    status = "stale_feed"
                elif not last_eval:
                    status = "waiting_for_closed_candle"
                elif age is not None and age > BUCKET.total_seconds() + self.cfg.grace_s + self.cfg.tick_s:
                    status = "evaluation_delayed"
                else:
                    status = "evaluated"
                item = {
                    "symbol": underlying, "status": status, "mapped": True,
                    "contract": contract.symbol, "token": token,
                    "subscribed": bool(sub and sub.sent),
                    "warmed": token in self.warmed,
                    "completed_5m_bars": completed_bars,
                    "required_5m_bars": self.cfg.min_bars,
                    "entry_engines": ["squeeze_breakout", "volume_impulse"],
                    "tick_received": bool(sub and sub.received),
                    "tick_age_seconds": (round(max(0, self.clock.ms() - sub.last_recv) / 1000, 1)
                                         if sub and sub.last_recv else None),
                    "ticks_received": sub.ticks if sub else 0,
                    "evaluations": evaluation.get("count", 0),
                    "last_evaluated_candle": evaluation.get("bar_start"),
                    "last_evaluated_at": last_eval,
                }
            counts[item["status"]] += 1
            symbols.append(item)
        return {
            "configured": len(self.universe),
            "mapped": len(self.contracts),
            "warmed": len(self.warmed),
            "required_5m_bars": self.cfg.min_bars,
            "entry_engines_enabled": self.cfg.entry_engines_enabled,
            "evaluated": counts["evaluated"],
            "counts_by_status": dict(sorted(counts.items())),
            "symbols": symbols,
        }

    def health_text(self) -> str:
        e = self.errors()
        return "❗ Errors:\n- " + "\n- ".join(e) if e else "✅ No errors"

    # ---- lifecycle ---------------------------------------------------------
    async def supervise(self, name, fn):
        while True:
            try:
                await fn()
            except asyncio.CancelledError:
                raise
            except Exception as e:
                log.error("worker %s crashed: %s", name, self.broker.redact(repr(e)))
                self.stats["worker_restarts"] += 1
                if name in ("feed", "consumer", "candles"):
                    self.feed._gap()
            await asyncio.sleep(2)

    async def watch(self):
        """Push a Telegram alert when a problem persists, and again when it clears."""
        bad_since = None
        told = False
        while True:
            await asyncio.sleep(30)
            if self.errors():
                bad_since = bad_since or self.clock.time()
                if not told and self.clock.time() - bad_since >= 180:
                    self.telegram.send(self.health_text(), ttl=1800)
                    told = True
            else:
                if told:
                    self.telegram.send("✅ Recovered", ttl=1800)
                bad_since, told = None, False

    async def run(self):
        missing = self.cfg.missing()
        if missing:
            self.config_errors.append("missing environment variables: " + ", ".join(missing))
        try:
            self.universe = load_universe(self.cfg.universe_file, self.cfg.universe_size)
        except ValueError as e:
            self.config_errors.append(str(e))
        if self.config_errors:
            log.error("not starting: %s", self.config_errors)
        await self.broker.start()
        jobs = [("telegram", self.telegram.run)]
        if not self.config_errors:
            jobs += [("mapping", self.mapping_loop), ("feed", self.feed.run),
                     ("consumer", self.feed.consume), ("candles", self.candle_loop),
                     ("history", self.history_loop), ("watch", self.watch)]
        tasks = [asyncio.create_task(self.supervise(n, f)) for n, f in jobs]
        try:
            await asyncio.gather(*tasks)
        finally:
            for t in tasks:
                t.cancel()
            await asyncio.gather(*tasks, return_exceptions=True)
            await self.broker.close()
