"""Catalog request/response schemas (``contracts/analytics-api.openapi.yaml``).

Fields map to ``tracked_games.title`` and ``storefront_listings.storefront`` /
``external_id`` / ``currency`` / ``status`` / ``target_price_cents`` in ``data-model.md``.
"""

from __future__ import annotations

import re
import uuid
from datetime import datetime
from typing import Annotated, Final, Literal, Self

from pydantic import Field, StrictBool, StringConstraints, model_validator

from spawnops_analytics.schemas.common import (
    AvailabilityStatus,
    Cents,
    CurrencyCode,
    ExternalId,
    HttpUrlStr,
    ListingStatus,
    NoNul,
    ResponseModel,
    StorefrontSlug,
    StrictRequestModel,
    SupportedCompareCurrency,
)
from spawnops_analytics.schemas.compare import is_allowlisted_store_url

GameTitle = Annotated[str, StringConstraints(strict=True, min_length=1, max_length=255), NoNul]

# Storefront product ID formats, mirroring collector-go adapter.ValidExternalID: numeric app IDs
# for Steam, numeric product IDs for GOG, lowercase slugs for Nuuvem and Epic Games Store.
EXTERNAL_ID_PATTERNS: Final[dict[str, re.Pattern[str]]] = {
    "steam": re.compile(r"[1-9][0-9]{0,9}"),
    "gog": re.compile(r"[1-9][0-9]{0,11}"),
    "nuuvem": re.compile(r"[a-z0-9][a-z0-9-]{0,127}"),
    "epic": re.compile(r"[a-z0-9][a-z0-9-]{0,127}"),
}
# Nuuvem is a Brazilian storefront and prices in BRL only (research.md R-002).
STOREFRONT_CURRENCIES: Final[dict[str, frozenset[str]]] = {
    "steam": frozenset({"BRL", "USD"}),
    "gog": frozenset({"BRL", "USD"}),
    "nuuvem": frozenset({"BRL"}),
    "epic": frozenset({"BRL", "USD"}),
}


def is_valid_external_id(storefront: str, external_id: str) -> bool:
    """True when ``external_id`` has the storefront's product ID format."""
    pattern = EXTERNAL_ID_PATTERNS.get(storefront)
    return pattern is not None and pattern.fullmatch(external_id) is not None


STORE_URL_NOT_ALLOWLISTED: Final = "store_url is not an allowlisted https storefront URL"


class CreateListingRequest(StrictRequestModel):
    """A new storefront listing; ``store_url`` must pass the FR-019 allowlist before any write."""

    storefront: StorefrontSlug
    external_id: ExternalId
    store_url: HttpUrlStr
    currency: CurrencyCode
    target_price_cents: Cents | None = None

    @model_validator(mode="after")
    def _check_store_url_allowlist(self) -> Self:
        if not is_allowlisted_store_url(self.storefront, self.store_url):
            raise ValueError(STORE_URL_NOT_ALLOWLISTED)
        return self


class CreateGameRequest(StrictRequestModel):
    title: GameTitle
    listings: list[CreateListingRequest] = Field(default_factory=list)


class UpdateListingRequest(StrictRequestModel):
    status: ListingStatus | None = None
    target_price_cents: Cents | None = None
    clear_target_price: StrictBool = False

    @model_validator(mode="after")
    def _target_and_clear_are_mutually_exclusive(self) -> Self:
        if self.clear_target_price and self.target_price_cents is not None:
            msg = "target_price_cents and clear_target_price=true are mutually exclusive"
            raise ValueError(msg)
        return self


class WatchListingRequest(StrictRequestModel):
    """``/watch <storefront> <external_id> <currency> <target_price_cents>`` (FR-013, FR-014).

    ``title`` and ``store_url`` are optional overrides; when omitted they are resolved from the
    comparison cache or the canonical fallbacks. A provided ``store_url`` must be ``https`` on the
    storefront's exact allowlisted host (FR-019).
    """

    storefront: StorefrontSlug
    external_id: ExternalId
    currency: SupportedCompareCurrency
    target_price_cents: Cents
    title: GameTitle | None = None
    store_url: HttpUrlStr | None = None

    @model_validator(mode="after")
    def _check_identity_and_url(self) -> Self:
        if not is_valid_external_id(self.storefront, self.external_id):
            msg = f"external_id is not a valid {self.storefront} product ID"
            raise ValueError(msg)
        if self.currency not in STOREFRONT_CURRENCIES[self.storefront]:
            msg = f"{self.storefront} does not price in {self.currency}"
            raise ValueError(msg)
        if self.store_url is not None and not is_allowlisted_store_url(
            self.storefront, self.store_url
        ):
            raise ValueError(STORE_URL_NOT_ALLOWLISTED)
        return self


class StorefrontListingResponse(ResponseModel):
    id: uuid.UUID
    game_id: uuid.UUID
    storefront: StorefrontSlug
    external_id: str
    store_url: str
    currency: CurrencyCode
    status: ListingStatus
    target_price_cents: Cents | None = None
    last_availability: AvailabilityStatus | None = None
    created_at: datetime
    updated_at: datetime


class WatchListingResponse(ResponseModel):
    action: Literal["created", "updated"]
    game_id: uuid.UUID
    game_title: str
    listing: StorefrontListingResponse


class TrackedGameResponse(ResponseModel):
    id: uuid.UUID
    title: str
    is_active: bool
    listings: list[StorefrontListingResponse]
    created_at: datetime
    updated_at: datetime
