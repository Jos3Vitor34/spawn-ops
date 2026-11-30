"""Public, rate-limited on-demand multi-store price comparison (Phase 2 US1, FR-006).

The per-caller rate limit runs as a route dependency, before query validation, PostgreSQL and
collector-go, so every request (including invalid ones) counts and throttled callers never
reach storage or upstream storefronts (R-004).
"""

from __future__ import annotations

from typing import Annotated, Any, Final

from fastapi import APIRouter, Depends, HTTPException, Query, Request, status
from fastapi.exceptions import RequestValidationError

from spawnops_analytics.schemas.common import NoNul, SupportedCompareCurrency
from spawnops_analytics.schemas.compare import (
    MAX_QUERY_LENGTH,
    PriceComparisonResponse,
    RateLimitErrorResponse,
)
from spawnops_analytics.services.compare_service import (
    CompareUnavailableError,
    compare_prices,
    normalize_query,
)
from spawnops_analytics.services.rate_limiter import SlidingWindowRateLimiter, caller_key

router = APIRouter(prefix="/api/v1", tags=["compare"])

UPSTREAM_UNAVAILABLE: Final = "Upstream collector search service unavailable"
TRACE_ID_STATE_KEY: Final = "trace_id"


class RateLimitExceededError(Exception):
    """Raised by the rate-limit dependency; rendered as HTTP 429 with ``Retry-After``."""

    def __init__(self, retry_after_seconds: int) -> None:
        super().__init__("compare rate limit exceeded")
        self.retry_after_seconds = retry_after_seconds


def enforce_compare_rate_limit(request: Request) -> None:
    limiter: SlidingWindowRateLimiter = request.app.state.compare_rate_limiter
    forwarded_for = ", ".join(request.headers.getlist("x-forwarded-for")) or None
    peer = request.client.host if request.client else None
    decision = limiter.hit(caller_key(forwarded_for, peer))
    if not decision.allowed:
        raise RateLimitExceededError(decision.retry_after_seconds)


_RESPONSES: dict[int | str, dict[str, Any]] = {
    status.HTTP_429_TOO_MANY_REQUESTS: {
        "model": RateLimitErrorResponse,
        "description": "Per-caller rate limit exceeded",
        "headers": {
            "Retry-After": {
                "description": "Seconds until the caller may retry.",
                "schema": {"type": "integer", "minimum": 1},
            }
        },
    },
    status.HTTP_502_BAD_GATEWAY: {"description": "Upstream collector search service unreachable"},
}


@router.get(
    "/prices/compare",
    response_model=PriceComparisonResponse,
    dependencies=[Depends(enforce_compare_rate_limit)],
    responses=_RESPONSES,
)
async def compare(
    request: Request,
    q: Annotated[str, Query(min_length=1, max_length=MAX_QUERY_LENGTH), NoNul],
    currency: SupportedCompareCurrency | None = None,
) -> PriceComparisonResponse:
    normalized = normalize_query(q)
    if not normalized or len(normalized) > MAX_QUERY_LENGTH:
        # Lowercasing can lengthen some characters (e.g. "İ"), so the bound is re-checked.
        raise RequestValidationError(
            [
                {
                    "loc": ("query", "q"),
                    "msg": "q must have 1-120 characters after normalization",
                    "type": "value_error",
                }
            ]
        )
    settings = request.app.state.settings
    try:
        return await compare_prices(
            request.app.state.session_factory,
            request.app.state.collector_client,
            query=q,
            currency=currency,
            cache_ttl_seconds=settings.compare_cache_ttl_seconds,
            trace_id=getattr(request.state, TRACE_ID_STATE_KEY, None),
            clock=request.app.state.clock,
        )
    except CompareUnavailableError as exc:
        raise HTTPException(
            status_code=status.HTTP_502_BAD_GATEWAY, detail=UPSTREAM_UNAVAILABLE
        ) from exc
