"""On-demand multi-store price comparison (Phase 2 US1, FR-006 to FR-010, R-003).

Flow for one ``GET /api/v1/prices/compare``:

1. Normalize the query (trim, lowercase, collapse whitespace) and derive the cache scope
   (``BRL``, ``USD`` or ``ALL``).
2. Serve a non-expired ``price_search_cache`` row when one exists (no collector call).
3. Otherwise call collector-go once (bounded, read-only, OIDC) without holding a database
   connection, and upsert the result for 20 minutes **only** when every queried storefront
   succeeded; partial answers, or answers where no storefront was queried, are returned but
   never cached. Expired rows are pruned opportunistically in the same write transaction. The
   write is best-effort: a database error there never discards a live result.
4. On every response (hit or miss) enrich each offer with live ``is_tracked`` /
   ``beats_historical_low`` from active ``storefront_listings`` and their ``available`` snapshot
   minimum in the **same** ISO 4217 currency; the cache stores raw offers only.

Offers are re-ranked per data-model.md §4.C (title relevance to the normalized query, then
price; identical to collector-go) and never mixed across currencies.
"""

from __future__ import annotations

import re
import string
from collections.abc import Iterable, Sequence
from datetime import datetime, timedelta
from typing import Any, Final

from pydantic import ValidationError
from sqlalchemy import delete, func, select, tuple_
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from spawnops_analytics.core.logging import get_logger
from spawnops_analytics.db.models import (
    PriceSearchCache,
    PriceSnapshot,
    StorefrontListing,
    TrackedGame,
)
from spawnops_analytics.schemas.common import SupportedCompareCurrency
from spawnops_analytics.schemas.compare import (
    FAILURE_STATUSES,
    MAX_ERROR_MESSAGE_LENGTH,
    CollectorSearchOffer,
    CollectorSearchResult,
    CollectorStorefrontStatus,
    ComparisonOfferResponse,
    PriceComparisonResponse,
    StorefrontSearchStatusResponse,
)
from spawnops_analytics.services.collector_client import CollectorSearch, CollectorSearchError
from spawnops_analytics.services.deal_engine import Clock, utc_now

__all__ = [
    "CompareUnavailableError",
    "cache_scope",
    "compare_prices",
    "degraded_message",
    "is_cacheable",
    "normalize_query",
    "normalize_title",
    "rank_offers",
    "relevance_tier",
]

ALL_CURRENCIES_SCOPE: Final = "ALL"
ACTIVE_STATUS: Final = "active"
AVAILABLE: Final = "available"
_WHITESPACE: Final = re.compile(r"\s+")
_NON_ALPHANUMERIC: Final = re.compile(r"[^a-z0-9]+")
_ASCII_LOWER: Final = str.maketrans(string.ascii_uppercase, string.ascii_lowercase)

# data-model.md §4.C relevance tiers (lower is better).
TIER_EXACT: Final = 0
TIER_PREFIX_OR_ALL_TOKENS: Final = 1
TIER_PARTIAL_TOKENS: Final = 2
TIER_NO_TOKENS: Final = 3

logger = get_logger(__name__)

TrackingKey = tuple[str, str, str]


class CompareUnavailableError(Exception):
    """The comparison needed collector-go (cache miss) and it is unreachable or misconfigured."""


def normalize_query(query: str) -> str:
    """data-model.md §1: ``re.sub(r"\\s+", " ", q.strip().lower())``."""
    return _WHITESPACE.sub(" ", query.strip().lower())


def cache_scope(currency: SupportedCompareCurrency | None) -> str:
    return currency or ALL_CURRENCIES_SCOPE


def is_cacheable(result: CollectorSearchResult) -> bool:
    """Cache only when no storefront failed and at least one was actually queried."""
    statuses = result.storefront_statuses
    return (
        not result.partial_failure
        and not any(status.status in FAILURE_STATUSES for status in statuses)
        and any(status.status == "ok" for status in statuses)
    )


def degraded_message(statuses: Iterable[CollectorStorefrontStatus]) -> str | None:
    """Human-readable list of degraded storefronts, or None when all succeeded."""
    degraded = [
        f"{status.storefront}/{status.currency} ({status.status})"
        for status in statuses
        if status.status in FAILURE_STATUSES
    ]
    if not degraded:
        return None
    return f"Degraded storefronts: {', '.join(degraded)}"[:MAX_ERROR_MESSAGE_LENGTH]


def normalize_title(text: str) -> str:
    """data-model.md §4.C relevance normalization, byte-identical to collector-go.

    ASCII-only lowercasing, then every run of characters outside ``[a-z0-9]`` (including all
    non-ASCII characters) becomes one space, trimmed.
    """
    return _NON_ALPHANUMERIC.sub(" ", text.translate(_ASCII_LOWER)).strip()


def relevance_tier(norm_query: str, query_tokens: Sequence[str], title: str) -> int:
    """Classify an offer title against the normalized query (data-model.md §4.C)."""
    norm_title = normalize_title(title)
    if norm_title == norm_query:
        return TIER_EXACT
    title_tokens = set(norm_title.split())
    matched = sum(1 for token in query_tokens if token in title_tokens)
    if norm_title.startswith(norm_query + " ") or (query_tokens and matched == len(query_tokens)):
        return TIER_PREFIX_OR_ALL_TOKENS
    if matched:
        return TIER_PARTIAL_TOKENS
    return TIER_NO_TOKENS


def rank_offers(offers: Iterable[CollectorSearchOffer], query: str) -> list[CollectorSearchOffer]:
    """data-model.md §4.C: relevance tier ASC, free base ASC, final price ASC, discount DESC,
    storefront ASC, external_id ASC (identical to collector-go ``rankOffers``)."""
    norm_query = normalize_title(query)
    query_tokens = norm_query.split()
    return sorted(
        offers,
        key=lambda o: (
            relevance_tier(norm_query, query_tokens, o.title),
            1 if o.base_price_cents == 0 else 0,
            o.final_price_cents,
            -o.discount_percent,
            o.storefront,
            o.external_id,
        ),
    )


async def _read_cache(
    session_factory: async_sessionmaker[AsyncSession], query: str, scope: str, now: datetime
) -> tuple[CollectorSearchResult, datetime] | None:
    async with session_factory() as session:
        row = await session.scalar(
            select(PriceSearchCache).where(
                PriceSearchCache.normalized_query == query,
                PriceSearchCache.currency_scope == scope,
                PriceSearchCache.expires_at > now,
            )
        )
        if row is None:
            return None
        try:
            cached = CollectorSearchResult.model_validate(
                {
                    "trace_id": "",
                    "query": query,
                    "partial_failure": False,
                    "offers_by_currency": row.offers_by_currency,
                    "storefront_statuses": row.storefront_statuses,
                    "duration_ms": 0,
                }
            )
        except ValidationError:
            logger.warning("compare_cache_entry_invalid", currency_scope=scope)
            return None
        return cached, row.created_at


async def _write_cache(
    session_factory: async_sessionmaker[AsyncSession],
    result: CollectorSearchResult,
    *,
    query: str,
    scope: str,
    now: datetime,
    ttl_seconds: int,
) -> None:
    offers = {
        currency: [offer.model_dump(mode="json") for offer in rank_offers(group, query)]
        for currency, group in result.offers_by_currency.items()
    }
    statuses = [status.model_dump(mode="json") for status in result.storefront_statuses]
    values: dict[str, Any] = {
        "normalized_query": query,
        "currency_scope": scope,
        "offers_by_currency": offers,
        "storefront_statuses": statuses,
        "created_at": now,
        "expires_at": now + timedelta(seconds=ttl_seconds),
    }
    statement = insert(PriceSearchCache).values(**values)
    statement = statement.on_conflict_do_update(
        index_elements=[PriceSearchCache.normalized_query, PriceSearchCache.currency_scope],
        set_={
            key: statement.excluded[key]
            for key in values
            if key not in {"normalized_query", "currency_scope"}
        },
    )
    async with session_factory() as session, session.begin():
        await session.execute(delete(PriceSearchCache).where(PriceSearchCache.expires_at <= now))
        await session.execute(statement)


async def _write_cache_best_effort(
    session_factory: async_sessionmaker[AsyncSession],
    result: CollectorSearchResult,
    *,
    query: str,
    scope: str,
    now: datetime,
    ttl_seconds: int,
) -> None:
    """Cache a live result; a database error is logged, never surfaced to the caller."""
    try:
        await _write_cache(
            session_factory, result, query=query, scope=scope, now=now, ttl_seconds=ttl_seconds
        )
    except SQLAlchemyError as exc:
        logger.warning("compare_cache_write_failed", error_type=type(exc).__name__)


async def _tracking(
    session_factory: async_sessionmaker[AsyncSession], keys: set[TrackingKey]
) -> dict[TrackingKey, int | None]:
    """Map each actively tracked (storefront, external_id, currency) to its historical low.

    The low is the minimum ``available`` snapshot price in the listing's own currency (served by
    ``ix_price_snapshots_listing_currency_min``); None when there is no available history.
    """
    if not keys:
        return {}
    historical_low = (
        select(func.min(PriceSnapshot.final_price_cents))
        .where(
            PriceSnapshot.listing_id == StorefrontListing.id,
            PriceSnapshot.currency == StorefrontListing.currency,
            PriceSnapshot.availability == AVAILABLE,
        )
        .correlate(StorefrontListing)
        .scalar_subquery()
    )
    statement = (
        select(
            StorefrontListing.storefront,
            StorefrontListing.external_id,
            StorefrontListing.currency,
            historical_low,
        )
        .join(TrackedGame, TrackedGame.id == StorefrontListing.game_id)
        .where(
            tuple_(
                StorefrontListing.storefront,
                StorefrontListing.external_id,
                StorefrontListing.currency,
            ).in_(sorted(keys)),
            StorefrontListing.status == ACTIVE_STATUS,
            TrackedGame.is_active.is_(True),
        )
    )
    async with session_factory() as session:
        rows = (await session.execute(statement)).all()
    return {(row[0], row[1], row[2]): row[3] for row in rows}


def _enrich(
    offer: CollectorSearchOffer, tracking: dict[TrackingKey, int | None]
) -> ComparisonOfferResponse:
    key = (offer.storefront, offer.external_id, offer.currency)
    tracked = key in tracking
    low = tracking.get(key)
    return ComparisonOfferResponse(
        **offer.model_dump(),
        is_tracked=tracked,
        beats_historical_low=tracked and low is not None and offer.final_price_cents < low,
        historical_low_cents=low if tracked else None,
    )


def _statuses(
    statuses: Sequence[CollectorStorefrontStatus],
) -> list[StorefrontSearchStatusResponse]:
    return [StorefrontSearchStatusResponse(**status.model_dump()) for status in statuses]


async def compare_prices(
    session_factory: async_sessionmaker[AsyncSession],
    collector: CollectorSearch | None,
    *,
    query: str,
    currency: SupportedCompareCurrency | None,
    cache_ttl_seconds: int,
    trace_id: str | None,
    clock: Clock = utc_now,
) -> PriceComparisonResponse:
    """Compare live prices for ``query`` (see module docstring for the full flow).

    Raises :class:`CompareUnavailableError` on a cache miss when collector-go is not
    configured or fails.
    """
    normalized = normalize_query(query)
    scope = cache_scope(currency)
    now = clock()

    cached = await _read_cache(session_factory, normalized, scope, now)
    if cached is not None:
        result, fetched_at = cached
        cache_hit = True
    else:
        if collector is None:
            msg = "collector search is not configured"
            raise CompareUnavailableError(msg)
        try:
            result = await collector.search(normalized, currency, trace_id=trace_id)
        except CollectorSearchError as exc:
            logger.warning("compare_collector_search_failed", reason=str(exc))
            raise CompareUnavailableError(str(exc)) from exc
        fetched_at, cache_hit = now, False
        if is_cacheable(result):
            await _write_cache_best_effort(
                session_factory,
                result,
                query=normalized,
                scope=scope,
                now=now,
                ttl_seconds=cache_ttl_seconds,
            )

    groups = {
        group_currency: rank_offers(offers, normalized)
        for group_currency, offers in result.offers_by_currency.items()
        if currency is None or group_currency == currency
    }
    keys: set[TrackingKey] = {
        (o.storefront, o.external_id, o.currency) for offers in groups.values() for o in offers
    }
    tracking = await _tracking(session_factory, keys)
    statuses = [s for s in result.storefront_statuses if currency is None or s.currency == currency]
    partial_failure = any(status.status in FAILURE_STATUSES for status in statuses)

    logger.info(
        "compare_completed",
        cache_hit=cache_hit,
        currency_scope=scope,
        partial_failure=partial_failure,
        offer_count=sum(len(offers) for offers in groups.values()),
    )
    return PriceComparisonResponse(
        query=query.strip(),
        normalized_query=normalized,
        currency_filter=currency,
        cache_hit=cache_hit,
        partial_failure=partial_failure,
        offers_by_currency={
            group_currency: [_enrich(offer, tracking) for offer in offers]
            for group_currency, offers in groups.items()
        },
        storefront_statuses=_statuses(statuses),
        fetched_at=fetched_at,
        error_message=degraded_message(statuses),
    )
