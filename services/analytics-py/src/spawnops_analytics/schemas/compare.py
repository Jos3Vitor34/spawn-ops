"""On-demand multi-store price comparison schemas (Phase 2 US1, FR-006 to FR-010).

Two families live here:

* ``Collector*`` models strictly validate the collector-go ``GET /internal/v1/search`` response
  (contracts/collector-internal.openapi.yaml ``InternalSearchResponse``) before anything is
  cached or returned: integer cents only (floats and numeric strings rejected), strict ISO 4217
  currency isolation, at most 5 offers per storefront per currency, consistent integer discounts
  and the per-storefront HTTPS ``store_url`` allowlist (data-model.md §4.B).
* ``*Response`` models are the public ``GET /api/v1/prices/compare`` contract
  (contracts/analytics-api.openapi.yaml).
"""

from __future__ import annotations

import re
from collections import Counter
from datetime import datetime
from typing import Annotated, Final, Self
from urllib.parse import unquote, urlsplit

from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    StrictBool,
    StrictInt,
    StringConstraints,
    model_validator,
)

from spawnops_analytics.schemas.common import (
    MAX_URL_LENGTH,
    Cents,
    DiscountPercent,
    ExternalId,
    NoNul,
    StorefrontSearchStatusCode,
    StorefrontSlug,
    SupportedCompareCurrency,
)

MAX_OFFERS_PER_STOREFRONT: Final = 5
MAX_QUERY_LENGTH: Final = 120
MAX_ERROR_MESSAGE_LENGTH: Final = 500
FAILURE_STATUSES: Final = frozenset({"timeout", "rate_limited", "error"})

# Exact lowercase HTTPS host per storefront (data-model.md §4.B, FR-019); mirrors collector-go
# domain.ValidAllowlistedStoreURL.
STOREFRONT_HOSTS: Final[dict[str, str]] = {
    "steam": "store.steampowered.com",
    "gog": "www.gog.com",
    "epic": "store.epicgames.com",
}

Title = Annotated[str, StringConstraints(strict=True, min_length=1, max_length=255), NoNul]
OfferCount = Annotated[StrictInt, Field(ge=0, le=MAX_OFFERS_PER_STOREFRONT)]
NonNegativeInt = Annotated[StrictInt, Field(ge=0)]


_MALFORMED_PERCENT_RE: Final = re.compile(r"%(?![0-9A-Fa-f]{2})")


def _is_printable_ascii(url: str) -> bool:
    # urlsplit silently drops tab/CR/LF and strips leading C0 controls and spaces, so validating
    # its parts alone would accept (and persist verbatim) URLs that collector-go's url.Parse
    # rejects or that the n8n dispatcher refuses to send. Storefront URLs are plain ASCII.
    return all("\x21" <= char <= "\x7e" for char in url)


def _has_dot_segment(path: str) -> bool:
    # "." and ".." segments (also percent-encoded, and with "\" as a separator, as browsers read
    # https URLs) normalize to a path outside the product page while the host still matches.
    segments = unquote(path).replace("\\", "/").split("/")
    return any(segment in {".", ".."} for segment in segments)


def is_allowlisted_store_url(storefront: str, url: str) -> bool:
    """True when ``url`` is ``https`` on the storefront's exact host with a product path.

    Scheme and host compare case-insensitively (``urlsplit`` lowercases the scheme); the whole
    ``netloc`` must equal the host, so userinfo, any explicit port, a trailing dot, and spoofed
    prefixes or suffixes are rejected (``data-model.md`` §4.B, R-007). A bare host (missing or
    ``/`` path) is not a product page and is rejected too, and so are malformed percent-escapes
    (``%`` not followed by two hex digits) and paths with ``.`` or ``..`` segments, plain or
    percent-encoded.
    """
    host = STOREFRONT_HOSTS.get(storefront)
    if (
        host is None
        or not url
        or len(url) > MAX_URL_LENGTH
        or not _is_printable_ascii(url)
        or _MALFORMED_PERCENT_RE.search(url) is not None
    ):
        return False
    try:
        parts = urlsplit(url)
    except ValueError:
        return False
    return (
        parts.scheme == "https"
        and parts.netloc.lower() == host
        and parts.path not in {"", "/"}
        and not _has_dot_segment(parts.path)
    )


def consistent_discount(base_cents: int, final_cents: int, discount: int) -> bool:
    """collector-go ``domain.ConsistentDiscount``: integer-only, floor/ceil tolerant."""
    if final_cents > base_cents or not 0 <= discount <= 100:  # noqa: PLR2004 - percent bound
        return False
    if base_cents in {0, final_cents}:
        return discount == 0
    if final_cents == 0:
        return discount == 100  # noqa: PLR2004 - percent bound
    diff = (base_cents - final_cents) * 100
    lowest = diff // base_cents
    highest = (diff + base_cents - 1) // base_cents
    return lowest <= discount <= highest


class _StrictModel(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


class CollectorSearchOffer(_StrictModel):
    """One collector-go ``SearchOffer`` (raw, as stored in ``price_search_cache``)."""

    storefront: StorefrontSlug
    external_id: ExternalId
    title: Title
    currency: SupportedCompareCurrency
    base_price_cents: Cents
    final_price_cents: Cents
    discount_percent: DiscountPercent
    store_url: str

    @model_validator(mode="after")
    def _check_prices_and_url(self) -> Self:
        if not consistent_discount(
            self.base_price_cents, self.final_price_cents, self.discount_percent
        ):
            msg = "inconsistent base/final prices and discount_percent"
            raise ValueError(msg)
        if not is_allowlisted_store_url(self.storefront, self.store_url):
            msg = "store_url is not an allowlisted https storefront URL"
            raise ValueError(msg)
        return self


class CollectorStorefrontStatus(_StrictModel):
    """One collector-go ``StorefrontSearchStatus``."""

    storefront: StorefrontSlug
    currency: SupportedCompareCurrency
    status: StorefrontSearchStatusCode
    offer_count: OfferCount
    latency_ms: NonNegativeInt
    error: Annotated[str, StringConstraints(max_length=500), NoNul] | None = None


class CollectorSearchResult(_StrictModel):
    """collector-go ``InternalSearchResponse``."""

    trace_id: str
    query: Annotated[str, StringConstraints(min_length=1, max_length=MAX_QUERY_LENGTH)]
    partial_failure: StrictBool
    offers_by_currency: dict[SupportedCompareCurrency, list[CollectorSearchOffer]]
    storefront_statuses: list[CollectorStorefrontStatus]
    duration_ms: NonNegativeInt

    @model_validator(mode="after")
    def _check_isolation_and_caps(self) -> Self:
        for currency, offers in self.offers_by_currency.items():
            if any(offer.currency != currency for offer in offers):
                msg = "offer filed under a different currency group"
                raise ValueError(msg)
            per_storefront = Counter(offer.storefront for offer in offers)
            if any(count > MAX_OFFERS_PER_STOREFRONT for count in per_storefront.values()):
                msg = "more than 5 offers for one storefront and currency"
                raise ValueError(msg)
        failed = any(status.status in FAILURE_STATUSES for status in self.storefront_statuses)
        if failed != self.partial_failure:
            msg = "partial_failure does not match storefront statuses"
            raise ValueError(msg)
        return self


# --------------------------------------------------------------------------- public responses


class ComparisonOfferResponse(BaseModel):
    """A ranked comparison offer with live watchlist enrichment."""

    model_config = ConfigDict(frozen=True)

    storefront: StorefrontSlug
    external_id: str
    title: str
    currency: SupportedCompareCurrency
    base_price_cents: Cents
    final_price_cents: Cents
    discount_percent: DiscountPercent
    store_url: str
    is_tracked: bool
    beats_historical_low: bool
    historical_low_cents: Cents | None = Field(
        default=None,
        description="Existing all-time low in integer cents when tracked with prior "
        "available snapshots; null otherwise.",
    )


class StorefrontSearchStatusResponse(BaseModel):
    """How one storefront answered for one currency."""

    model_config = ConfigDict(frozen=True)

    storefront: StorefrontSlug
    currency: SupportedCompareCurrency
    status: StorefrontSearchStatusCode
    offer_count: OfferCount
    latency_ms: NonNegativeInt
    error: str | None = None


class PriceComparisonResponse(BaseModel):
    """``GET /api/v1/prices/compare`` response."""

    model_config = ConfigDict(frozen=True)

    query: str
    normalized_query: str
    currency_filter: SupportedCompareCurrency | None
    cache_hit: bool
    partial_failure: bool
    offers_by_currency: dict[SupportedCompareCurrency, list[ComparisonOfferResponse]] = Field(
        description="Offers strictly grouped by ISO 4217 currency, ranked lowest "
        "final_price_cents first."
    )
    storefront_statuses: list[StorefrontSearchStatusResponse]
    fetched_at: datetime
    error_message: Annotated[str, StringConstraints(max_length=MAX_ERROR_MESSAGE_LENGTH)] | None = (
        None
    )


class RateLimitErrorResponse(BaseModel):
    """HTTP 429 body for the per-caller comparison rate limit."""

    model_config = ConfigDict(frozen=True)

    detail: str
    retry_after_seconds: Annotated[StrictInt, Field(ge=1)]
    trace_id: str
