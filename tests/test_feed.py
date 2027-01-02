from app.feed import Feed

from .conftest import at, ms, packet


class FakeClock:
    def __init__(self, current_ms):
        self.current_ms = current_ms

    def ms(self):
        return self.current_ms

    def time(self):
        return self.current_ms / 1000


def test_duplicate_stale_future_and_out_of_order_ticks_are_rejected(cfg, cal, engine):
    clock = FakeClock(ms(at(10, 1)))
    feed = Feed(cfg, object(), clock, cal, engine, lambda _: None, lambda *_: None)
    feed.set_tokens(["1001"])

    first_ts = ms(at(10, 0, 58))
    feed._on_binary(packet(ts=first_ts, seq=1, ltp=10000, vol=10))
    sub = feed.subs["1001"]
    first_recv = sub.last_recv
    assert sub.received
    assert sub.last_exch == first_ts
    assert feed.queue.qsize() == 1

    clock.current_ms += 1_000
    feed._on_binary(packet(ts=first_ts, seq=1, ltp=10000, vol=10))
    assert feed.stats["duplicates"] == 1
    assert sub.last_recv == first_recv
    assert feed.queue.qsize() == 1

    # A unique older packet inside the stale window must not corrupt the candle.
    older_ts = first_ts - 1_000
    feed._on_binary(packet(ts=older_ts, seq=2, ltp=50000, vol=11))
    assert feed.stats["out_of_order_exchange_timestamps"] == 1
    assert sub.last_recv == first_recv
    assert sub.ltp == 10000
    assert feed.queue.qsize() == 1

    stale_ts = ms(at(9, 59, 0))
    feed._on_binary(packet(ts=stale_ts, seq=3, ltp=9800, vol=12))
    assert feed.stats["stale_exchange_timestamps"] == 1
    assert feed.queue.qsize() == 1

    future_ts = clock.current_ms + 120_000
    feed._on_binary(packet(ts=future_ts, seq=4, ltp=50000, vol=13))
    assert feed.stats["future_exchange_timestamps"] == 1
    assert sub.ltp == 10000
    assert feed.queue.qsize() == 1

    fresh_ts = clock.current_ms
    feed._on_binary(packet(ts=fresh_ts, seq=5, ltp=10100, vol=14))
    assert sub.last_recv == clock.current_ms
    assert sub.last_exch == fresh_ts
    assert sub.ltp == 10100
    assert feed.queue.qsize() == 2
