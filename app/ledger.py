"""SQLite-backed signal, active-trade and Telegram delivery ledger."""
from __future__ import annotations

import sqlite3
import time
from datetime import date, datetime
from pathlib import Path


class SignalLedger:
    """Persistent idempotency ledger. Put the DB on a persistent mounted volume in production."""

    def __init__(self, path: str):
        target = Path(path)
        target.parent.mkdir(parents=True, exist_ok=True)
        self.db = sqlite3.connect(str(target), timeout=10, isolation_level=None)
        self.db.row_factory = sqlite3.Row
        self.db.execute("PRAGMA journal_mode=WAL")
        self.db.execute("PRAGMA busy_timeout=10000")
        self.db.executescript("""
            CREATE TABLE IF NOT EXISTS signals (
                signal_key TEXT PRIMARY KEY, symbol TEXT NOT NULL, token TEXT NOT NULL, side TEXT NOT NULL,
                candle_start TEXT NOT NULL, accepted_at TEXT NOT NULL,
                UNIQUE(symbol, side, candle_start)
            );
            CREATE TABLE IF NOT EXISTS active_trades (
                token TEXT PRIMARY KEY, symbol TEXT NOT NULL UNIQUE, signal_key TEXT NOT NULL UNIQUE, side TEXT NOT NULL,
                entry REAL NOT NULL, stop REAL NOT NULL, opened_at TEXT NOT NULL, bar_start TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS deliveries (
                delivery_key TEXT PRIMARY KEY, body TEXT NOT NULL, created_at REAL NOT NULL,
                expires_at REAL NOT NULL, status TEXT NOT NULL DEFAULT 'queued'
            );
            CREATE TABLE IF NOT EXISTS trade_recovery (
                token TEXT NOT NULL, opened_at TEXT NOT NULL, symbol TEXT NOT NULL,
                signal_key TEXT NOT NULL, side TEXT NOT NULL, entry REAL NOT NULL,
                stop REAL NOT NULL, bar_start TEXT NOT NULL, archived_at TEXT NOT NULL,
                reason TEXT NOT NULL, reviewed_at TEXT,
                PRIMARY KEY(token, opened_at)
            );
        """)
        # A process may have died after submitting a request but before seeing Telegram's reply.
        # Never blindly resend that ambiguous request: Telegram sendMessage has no idempotency key.
        self.db.execute("UPDATE deliveries SET status='unknown' WHERE status='sending'")

    @staticmethod
    def identity(sig, symbol: str | None = None) -> str:
        return f"{symbol or sig.token}|{sig.side}|{sig.snap.start.isoformat()}"

    def reserve_entry(self, sig, now: datetime, body: str, ttl: float, symbol: str | None = None) -> str | None:
        symbol = symbol or sig.token
        key = self.identity(sig, symbol)
        delivery_key = f"entry:{key}"
        self.db.execute("BEGIN IMMEDIATE")
        try:
            if self.db.execute("SELECT 1 FROM active_trades WHERE symbol=?", (symbol,)).fetchone():
                self.db.execute("ROLLBACK")
                return None
            try:
                self.db.execute(
                    "INSERT INTO signals VALUES (?, ?, ?, ?, ?, ?)",
                    (key, symbol, sig.token, sig.side, sig.snap.start.isoformat(), now.isoformat()))
            except sqlite3.IntegrityError:
                self.db.execute("ROLLBACK")
                return None
            self.db.execute(
                "INSERT INTO active_trades VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                (sig.token, symbol, key, sig.side, sig.price, sig.stop, now.isoformat(), sig.snap.start.isoformat()))
            created = time.time()
            self.db.execute(
                "INSERT INTO deliveries(delivery_key, body, created_at, expires_at) VALUES (?, ?, ?, ?)",
                (delivery_key, body[:4000], created, created + ttl))
            self.db.execute("COMMIT")
            return delivery_key
        except Exception:
            self.db.execute("ROLLBACK")
            raise

    def update_stop(self, token: str, side: str, stop: float) -> bool:
        """Persist only a tighter trailing stop so restart recovery cannot loosen risk."""
        if side == "CALL":
            cur = self.db.execute(
                "UPDATE active_trades SET stop=? WHERE token=? AND side=? AND stop<?",
                (stop, token, side, stop))
        elif side == "PUT":
            cur = self.db.execute(
                "UPDATE active_trades SET stop=? WHERE token=? AND side=? AND stop>?",
                (stop, token, side, stop))
        else:
            return False
        return cur.rowcount == 1

    def close_trade(self, token: str, body: str, ttl: float) -> str | None:
        self.db.execute("BEGIN IMMEDIATE")
        try:
            row = self.db.execute("SELECT signal_key FROM active_trades WHERE token=?", (token,)).fetchone()
            if row is None:
                self.db.execute("ROLLBACK")
                return None
            delivery_key = f"exit:{row['signal_key']}"
            self.db.execute("DELETE FROM active_trades WHERE token=?", (token,))
            created = time.time()
            self.db.execute(
                "INSERT OR IGNORE INTO deliveries(delivery_key, body, created_at, expires_at) VALUES (?, ?, ?, ?)",
                (delivery_key, body[:4000], created, created + ttl))
            self.db.execute("COMMIT")
            return delivery_key
        except Exception:
            self.db.execute("ROLLBACK")
            raise

    def active_trades(self, today: date) -> list[dict]:
        # Never silently discard a trade left open by a crash/redeploy. It cannot be
        # safely resumed as a live position on a later session, so archive it for review.
        stamp = datetime.now().astimezone().isoformat()
        self.db.execute("BEGIN IMMEDIATE")
        try:
            self.db.execute(
                """
                INSERT OR IGNORE INTO trade_recovery
                    (token, opened_at, symbol, signal_key, side, entry, stop,
                     bar_start, archived_at, reason)
                SELECT token, opened_at, symbol, signal_key, side, entry, stop,
                       bar_start, ?, 'process did not confirm prior-session square-off'
                FROM active_trades
                WHERE substr(opened_at, 1, 10) < ?
                """,
                (stamp, today.isoformat()),
            )
            self.db.execute(
                "DELETE FROM active_trades WHERE substr(opened_at, 1, 10) < ?",
                (today.isoformat(),),
            )
            self.db.execute("COMMIT")
        except Exception:
            self.db.execute("ROLLBACK")
            raise
        return [dict(r) for r in self.db.execute("SELECT * FROM active_trades")]

    def recovery_count(self) -> int:
        row = self.db.execute(
            "SELECT COUNT(*) AS n FROM trade_recovery WHERE reviewed_at IS NULL"
        ).fetchone()
        return int(row["n"] if row else 0)

    def recovery_records(self) -> list[dict]:
        return [dict(row) for row in self.db.execute(
            "SELECT * FROM trade_recovery WHERE reviewed_at IS NULL ORDER BY archived_at"
        )]

    def retain(self, tokens: set[str]):
        # Active trade records are lifecycle state, not a cache of the current
        # instrument mapping. Contract rollovers must not delete them.
        return None

    def queue_delivery(self, key: str, body: str, ttl: float) -> bool:
        now = time.time()
        cur = self.db.execute(
            "INSERT OR IGNORE INTO deliveries(delivery_key, body, created_at, expires_at) VALUES (?, ?, ?, ?)",
            (key, body[:4000], now, now + ttl))
        return cur.rowcount == 1

    def next_delivery(self) -> dict | None:
        now = time.time()
        self.db.execute("UPDATE deliveries SET status='expired' WHERE status='queued' AND expires_at<=?", (now,))
        row = self.db.execute(
            "SELECT delivery_key, body, expires_at FROM deliveries WHERE status='queued' ORDER BY created_at LIMIT 1"
        ).fetchone()
        return dict(row) if row else None

    def mark_sending(self, key: str) -> bool:
        cur = self.db.execute(
            "UPDATE deliveries SET status='sending' WHERE delivery_key=? AND status='queued'", (key,))
        return cur.rowcount == 1

    def finish_delivery(self, key: str, status: str):
        self.db.execute("UPDATE deliveries SET status=? WHERE delivery_key=?", (status, key))

    def close(self):
        self.db.close()
