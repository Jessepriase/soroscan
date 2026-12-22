"""
Tests for the Soroban RPC token-bucket RateLimiter (issue #2151).

Time is fully controlled: the ``time`` reference used by stellar_client is
replaced with a fake clock whose ``sleep`` only advances the clock, so no
test waits in real time.
"""
import threading
from unittest.mock import patch

import pytest

from soroscan.ingest.stellar_client import RateLimiter


class FakeClock:
    """Thread-safe fake of the ``time`` module surface used by RateLimiter."""

    def __init__(self, start=1000.0):
        self.now = start
        self.sleeps = []
        self._lock = threading.Lock()

    def time(self):
        with self._lock:
            return self.now

    def sleep(self, seconds):
        with self._lock:
            self.sleeps.append(seconds)
            self.now += seconds

    def advance(self, seconds):
        with self._lock:
            self.now += seconds


@pytest.fixture
def clock():
    fake = FakeClock()
    with patch("soroscan.ingest.stellar_client.time", fake):
        yield fake


def test_new_bucket_is_full(clock):
    limiter = RateLimiter(rate=5)
    assert limiter.tokens == 5.0
    assert limiter.rate == 5


def test_burst_of_rate_calls_does_not_sleep(clock):
    limiter = RateLimiter(rate=5)
    for _ in range(5):
        limiter.acquire()
    assert clock.sleeps == []
    assert limiter.tokens == pytest.approx(0.0)


def test_call_beyond_burst_waits_one_token_interval(clock):
    limiter = RateLimiter(rate=5)
    for _ in range(5):
        limiter.acquire()
    limiter.acquire()
    assert clock.sleeps == [pytest.approx(1 / 5)]


def test_partial_token_waits_only_for_the_remainder(clock):
    limiter = RateLimiter(rate=10)
    for _ in range(10):
        limiter.acquire()
    clock.advance(0.04)  # 0.4 token refilled
    limiter.acquire()
    assert clock.sleeps == [pytest.approx(0.06)]


def test_no_wait_once_enough_time_has_elapsed(clock):
    limiter = RateLimiter(rate=10)
    for _ in range(10):
        limiter.acquire()
    clock.advance(0.1)  # exactly one token
    limiter.acquire()
    assert clock.sleeps == []


def test_tokens_refill_proportionally_to_elapsed_time(clock):
    limiter = RateLimiter(rate=10)
    for _ in range(10):
        limiter.acquire()
    clock.advance(0.35)
    limiter.acquire()  # refills 3.5, consumes 1
    assert limiter.tokens == pytest.approx(2.5)


def test_tokens_never_exceed_capacity(clock):
    limiter = RateLimiter(rate=4)
    clock.advance(10_000)  # far longer than needed to refill
    limiter.acquire()
    assert limiter.tokens == pytest.approx(3.0)  # capacity 4, minus one
    for _ in range(3):
        clock.advance(500)
        limiter.acquire()
        assert limiter.tokens <= limiter.rate
    # After a long idle period only `rate` calls are free, then we must wait.
    clock.advance(10_000)
    clock.sleeps.clear()
    for _ in range(4):
        limiter.acquire()
    assert clock.sleeps == []
    limiter.acquire()
    assert clock.sleeps != []


def test_sustained_throughput_never_exceeds_rate(clock):
    """Over a long run the limiter must admit at most rate*T + burst calls."""
    rate, calls = 10, 110
    limiter = RateLimiter(rate=rate)
    start = clock.now
    for _ in range(calls):
        limiter.acquire()
    elapsed = clock.now - start
    # `rate` calls are free (initial burst); the other 100 need >= 100/rate s.
    assert elapsed >= (calls - rate) / rate - 1e-6


def test_concurrent_acquires_cannot_bypass_the_limit(clock):
    rate, threads_n = 5, 20
    limiter = RateLimiter(rate=rate)
    barrier = threading.Barrier(threads_n)
    start = clock.now

    def worker():
        barrier.wait()
        limiter.acquire()

    threads = [threading.Thread(target=worker) for _ in range(threads_n)]
    for t in threads:
        t.start()
    for t in threads:
        t.join(timeout=5)
    assert not any(t.is_alive() for t in threads)

    # 5 free calls from the burst; the other 15 must have been paced.
    assert clock.now - start >= (threads_n - rate) / rate - 1e-6
    assert len(clock.sleeps) >= threads_n - rate
    assert all(s >= 0 for s in clock.sleeps)
    assert limiter.tokens >= 0
