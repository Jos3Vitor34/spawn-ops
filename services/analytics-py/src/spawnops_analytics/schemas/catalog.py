"""Catalog request/response schemas (``contracts/analytics-api.openapi.yaml``).

Fields map to ``tracked_games.title`` and ``storefront_listings.storefront`` /
``external_id`` / ``currency`` / ``status`` / ``target_price_cents`` in ``data-model.md``.
"""

from __future__ import annotations

import uuid
from datetime import datetime
from typing import Annotated, Self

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
)

GameTitle = Annotated[str, StringConstraints(strict=True, min_length=1, max_length=255), NoNul]


class CreateListingRequest(StrictRequestModel):
    storefront: StorefrontSlug
    external_id: ExternalId
    store_url: HttpUrlStr
    currency: CurrencyCode
    target_price_cents: Cents | None = None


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


class TrackedGameResponse(ResponseModel):
    id: uuid.UUID
    title: str
    is_active: bool
    listings: list[StorefrontListingResponse]
    created_at: datetime
    updated_at: datetime
