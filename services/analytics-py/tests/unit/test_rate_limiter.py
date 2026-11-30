"""Per-caller sliding-window rate limiter for GET /api/v1/prices/compare (T013, R-004)."""

from __future__ import annotations

import pytest

from spawnops_analytics.services.rate_limiter import (
    MAX_CALLER_KEY_LENGTH,
    SlidingWindowRateLimiter,
    caller_key,
)


class FakeClock:
    def __init__(self, start: float = 1000.0) -> None:
        self.now = start

    def __call__(self) -> float:
        return self.now

    def advance(self, seconds: float) -> None:
        self.now += seconds


def make_limiter(
    clock: FakeClock, *, requests: int = 10, window: int = 60, max_callers: int = 10_000
) -> SlidingWindowRateLimiter:
    return SlidingWindowRateLimiter(requests, window, max_callers=max_callers, clock=clock)


def test_allows_up_to_the_limit_then_rejects_the_eleventh_request() -> None:
    clock = FakeClock()
    limiter = make_limiter(clock)
    for _ in range(10):
        decision = limiter.hit("203.0.113.7")
        assert decision.allowed
        assert decision.retry_after_seconds == 0
        clock.advance(1)

    rejected = limiter.hit("203.0.113.7")

    assert not rejected.allowed
    # The oldest request (t=1000) leaves the 60 s window at t=1060; now is t=1010.
    assert rejected.retry_after_seconds == 50


def test_retry_after_is_rounded_up_and_never_below_one_second() -> None:
    clock = FakeClock()
    limiter = make_limiter(clock, requests=1, window=60)
    assert limiter.hit("a").allowed
    clock.advance(59.2)
    assert limiter.hit("a").retry_after_seconds == 1
    clock.advance(0.1)
    assert limiter.hit("a").retry_after_seconds == 1


def test_window_slides_so_requests_are_allowed_again_after_expiry() -> None:
    clock = FakeClock()
    limiter = make_limiter(clock, requests=2, window=60)
    assert limiter.hit("a").allowed
    clock.advance(30)
    assert limiter.hit("a").allowed
    assert not limiter.hit("a").allowed
    clock.advance(30)  # the first request has left the window
    assert limiter.hit("a").allowed
    assert not limiter.hit("a").allowed


def test_rejected_requests_do_not_extend_the_window() -> None:
    clock = FakeClock()
    limiter = make_limiter(clock, requests=1, window=10)
    assert limiter.hit("a").allowed
    for _ in range(16):
        clock.advance(0.5)
        assert not limiter.hit("a").allowed
    clock.advance(2)  # t = +10 s since the only accepted request
    assert limiter.hit("a").allowed


def test_callers_are_limited_independently() -> None:
    clock = FakeClock()
    limiter = make_limiter(clock, requests=1)
    assert limiter.hit("203.0.113.1").allowed
    assert not limiter.hit("203.0.113.1").allowed
    assert limiter.hit("203.0.113.2").allowed


def test_memory_is_bounded_by_evicting_least_recently_seen_callers() -> None:
    clock = FakeClock()
    limiter = make_limiter(clock, requests=1, max_callers=3)
    for caller in ("a", "b", "c", "d", "e"):
        assert limiter.hit(caller).allowed
        clock.advance(1)

    assert len(limiter) == 3
    # "a" was evicted (least recently seen), so its history is gone.
    assert limiter.hit("a").allowed
    # "e" is still tracked and limited.
    assert not limiter.hit("e").allowed


def test_expired_callers_are_purged_before_live_ones_are_evicted() -> None:
    clock = FakeClock()
    limiter = make_limiter(clock, requests=1, window=60, max_callers=2)
    assert limiter.hit("old").allowed
    clock.advance(61)  # "old" has no request left in its window
    assert limiter.hit("live").allowed
    assert limiter.hit("new").allowed

    assert len(limiter) == 2
    assert not limiter.hit("live").allowed  # live history survived; "old" was purged instead


@pytest.mark.parametrize(
    ("requests", "window", "max_callers"),
    [(0, 60, 10), (10, 0, 10), (10, 60, 0), (-1, 60, 10)],
)
def test_rejects_invalid_configuration(requests: int, window: int, max_callers: int) -> None:
    with pytest.raises(ValueError, match="must be"):
        SlidingWindowRateLimiter(requests, window, max_callers=max_callers)


# ----------------------------------------------------------------------------- caller identity


def test_caller_key_uses_the_address_appended_by_googles_front_end() -> None:
    # Cloud Run's front end appends the real client address; earlier entries are client-supplied
    # and spoofable, so rotating them must not mint fresh rate-limit buckets.
    assert caller_key("1.1.1.1, 2.2.2.2, 203.0.113.9", "10.0.0.1") == "203.0.113.9"
    assert caller_key("203.0.113.9", "10.0.0.1") == "203.0.113.9"
    assert caller_key("  2001:db8::1  ", None) == "2001:db8::1"


def test_caller_key_falls_back_to_the_socket_peer() -> None:
    assert caller_key(None, "198.51.100.4") == "198.51.100.4"
    assert caller_key("", "198.51.100.4") == "198.51.100.4"
    assert caller_key("not-an-ip", "198.51.100.4") == "198.51.100.4"
    assert caller_key("1.1.1.1, garbage", "198.51.100.4") == "198.51.100.4"


def test_caller_key_is_bounded_and_never_empty() -> None:
    assert caller_key(None, None) == "unknown"
    assert len(caller_key(None, "x" * 5000)) <= MAX_CALLER_KEY_LENGTH
