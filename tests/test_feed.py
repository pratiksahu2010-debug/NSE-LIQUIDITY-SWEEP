from app.feed import Feed

from .conftest import at, ms, packet


class FakeClock:
    def __init__(self, current_ms):
        self.current_ms = current_ms

    def ms(self):
        return self.current_ms

    def time(self):
        return self.current_ms / 1000


def test_duplicate_and_old_exchange_packets_do_not_refresh_quote_age(cfg, cal, engine):
    now = ms(at(10, 1))
    clock = FakeClock(now)
    feed = Feed(cfg, object(), clock, cal, engine, lambda _: None, lambda *_: None)
    feed.set_tokens(["1001"])

    # First current packet establishes a valid quote.
    first_ts = ms(at(10, 0, 50))
    feed._on_binary(packet(ts=first_ts, seq=1, ltp=10000, vol=10))
    sub = feed.subs["1001"]
    first_recv = sub.last_recv
    assert sub.received
    assert sub.last_exch == first_ts

    # Repeated packet arrives later, but is not a new market observation.
    clock.current_ms += 5_000
    feed._on_binary(packet(ts=first_ts, seq=1, ltp=10000, vol=10))
    assert feed.stats["duplicates"] == 1
    assert sub.last_recv == first_recv

    # A unique but older exchange-time packet must not make the cached LTP fresh.
    older_ts = ms(at(10, 0, 40))
    feed._on_binary(packet(ts=older_ts, seq=2, ltp=9900, vol=11))
    assert sub.last_recv == first_recv
    assert sub.last_exch == first_ts

    # A stale exchange-time packet is rejected before it can enter the candle queue.
    stale_ts = ms(at(9, 59, 0))
    feed._on_binary(packet(ts=stale_ts, seq=3, ltp=9800, vol=12))
    assert feed.stats["stale_exchange_timestamps"] == 1
    assert sub.last_recv == first_recv

    # A future-dated packet is also rejected before it can update the LTP cache.
    future_ts = clock.current_ms + 120_000
    feed._on_binary(packet(ts=future_ts, seq=4, ltp=50000, vol=13))
    assert feed.stats["future_exchange_timestamps"] == 1
    assert sub.ltp == 10000

    # A genuinely newer packet advances quote freshness and the LTP cache.
    fresh_ts = clock.current_ms
    feed._on_binary(packet(ts=fresh_ts, seq=5, ltp=10100, vol=14))
    assert sub.last_recv == clock.current_ms
    assert sub.last_exch == fresh_ts
    assert sub.ltp == 10100
