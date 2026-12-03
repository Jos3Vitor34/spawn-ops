"""Bounded per-caller sliding-window rate limiter for the public comparison API (R-004, FR-006).

Each caller keeps the timestamps of its accepted requests inside the window (at most
``max_requests`` of them), so memory per caller is bounded; the number of callers is bounded by
``max_callers`` with expired-first, then least-recently-seen eviction, so rotating spoofed keys
cannot grow memory without limit. Rejected requests are not recorded, so a throttled caller is
released exactly when its oldest accepted request leaves the window.

The limiter is in-memory and per instance by design (R-004): it runs before any PostgreSQL or
collector-go access, and every method is synchronous, so it is atomic on the asyncio event loop.

Callers are keyed by IP address: IPv4 as is, IPv4-mapped IPv6 as IPv4, and other IPv6 by its
``/64`` network (see ``caller_key``).
"""

from __future__ import annotations

import ipaddress
import math
import time
from collections import OrderedDict, deque
from collections.abc import Callable
from dataclasses import dataclass
from typing import Final

MAX_CALLER_KEY_LENGTH: Final = 64
UNKNOWN_CALLER: Final = "unknown"
DEFAULT_MAX_CALLERS: Final = 10_000
IPV6_CALLER_PREFIX_LENGTH: Final = 64


@dataclass(frozen=True, slots=True)
class RateLimitDecision:
    """Outcome of one request: ``retry_after_seconds`` is 0 when allowed, else >= 1."""

    allowed: bool
    retry_after_seconds: int


class SlidingWindowRateLimiter:
    """Allow at most ``max_requests`` per caller in any ``window_seconds`` sliding window."""

    def __init__(
        self,
        max_requests: int,
        window_seconds: int,
        *,
        max_callers: int = DEFAULT_MAX_CALLERS,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        if max_requests < 1 or window_seconds < 1 or max_callers < 1:
            msg = "max_requests, window_seconds and max_callers must be positive"
            raise ValueError(msg)
        self._max_requests = max_requests
        self._window = float(window_seconds)
        self._max_callers = max_callers
        self._clock = clock
        self._hits: OrderedDict[str, deque[float]] = OrderedDict()

    def __len__(self) -> int:
        return len(self._hits)

    def hit(self, caller: str) -> RateLimitDecision:
        """Record one request for ``caller`` if it is within the limit."""
        now = self._clock()
        hits = self._hits.get(caller)
        if hits is None:
            self._make_room(now)
            hits = deque()
            self._hits[caller] = hits
        else:
            self._hits.move_to_end(caller)
        self._expire(hits, now)
        if len(hits) >= self._max_requests:
            wait = hits[0] + self._window - now
            return RateLimitDecision(allowed=False, retry_after_seconds=max(1, math.ceil(wait)))
        hits.append(now)
        return RateLimitDecision(allowed=True, retry_after_seconds=0)

    def _expire(self, hits: deque[float], now: float) -> None:
        while hits and hits[0] <= now - self._window:
            hits.popleft()

    def _make_room(self, now: float) -> None:
        """Free one slot for a new caller: drop expired callers, then the least recent ones."""
        if len(self._hits) < self._max_callers:
            return
        for caller in list(self._hits):
            hits = self._hits[caller]
            self._expire(hits, now)
            if not hits:
                del self._hits[caller]
        while len(self._hits) >= self._max_callers:
            self._hits.popitem(last=False)


def _normalized_ip(value: str) -> str | None:
    """Return the rate-limit key for an IP address, or ``None`` when ``value`` is not one.

    IPv4 keys are canonical addresses. IPv4-mapped IPv6 addresses are unwrapped and keyed as
    IPv4, so they never share one ``::/64`` bucket. Other IPv6 addresses are keyed by their
    ``/64`` network, without any zone ID, because one subscriber usually owns a whole ``/64``
    and could otherwise rotate host bits to mint fresh buckets (R-004).
    """
    try:
        address = ipaddress.ip_address(value.strip())
    except ValueError:
        return None
    if isinstance(address, ipaddress.IPv4Address):
        return str(address)
    if address.ipv4_mapped is not None:
        return str(address.ipv4_mapped)
    # ``int()`` drops the zone ID, which is meaningless outside the receiving host.
    network = ipaddress.IPv6Network((int(address), IPV6_CALLER_PREFIX_LENGTH), strict=False)
    return str(network)


def caller_key(forwarded_for: str | None, client_host: str | None) -> str:
    """Identify the caller for rate limiting.

    Behind Cloud Run, Google's front end appends the real client address as the **last**
    ``X-Forwarded-For`` entry; earlier entries are client-supplied and spoofable, so only the
    rightmost one is trusted. Falls back to the socket peer, then to a shared ``unknown`` key.
    IP addresses from either source are normalized by ``_normalized_ip``.
    """
    if forwarded_for:
        rightmost = forwarded_for.rsplit(",", 1)[-1]
        address = _normalized_ip(rightmost)
        if address is not None:
            return address
    if client_host:
        address = _normalized_ip(client_host)
        if address is not None:
            return address
        return client_host.strip()[:MAX_CALLER_KEY_LENGTH] or UNKNOWN_CALLER
    return UNKNOWN_CALLER
