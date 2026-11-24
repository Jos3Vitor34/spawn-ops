"""Event contracts shared with collector-go.

* ``PriceCollectedEvent`` mirrors ``contracts/pubsub-raw-game-prices.schema.json`` (v1.0).
* ``ActiveListingsManifest`` mirrors ``contracts/catalog-manifest.schema.json`` (v1.0).
* ``PubSubPushEnvelope`` is the Cloud Pub/Sub push request body.
"""

from __future__ import annotations

import re
import uuid
from typing import Annotated, Any, Final, Literal, Self

from pydantic import (
    BaseModel,
    BeforeValidator,
    ConfigDict,
    Field,
    StrictStr,
    StringConstraints,
    model_validator,
)

from spawnops_analytics.schemas.common import (
    AvailabilityStatus,
    Cents,
    CurrencyCode,
    DiscountPercent,
    ExternalId,
    HttpUrlStr,
    NoNul,
    Rfc3339Datetime,
    StorefrontSlug,
    StrictRequestModel,
)

_UUID_V4_PATTERN: Final = re.compile(
    r"^[0-9a-f]{8}-[0-9a-f]{4}-4[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}$"
)
_UUID_VERSION_4: Final = 4


def _require_canonical_uuid4(value: Any) -> Any:
    """Enforce the contract's lowercase, hyphenated UUID v4 pattern for ``event_id``."""
    if isinstance(value, uuid.UUID):
        if value.version != _UUID_VERSION_4:
            msg = "event_id must be a UUID v4"
            raise ValueError(msg)
        return value
    if not isinstance(value, str) or not _UUID_V4_PATTERN.fullmatch(value):
        msg = "event_id must be a lowercase canonical UUID v4 string"
        raise ValueError(msg)
    return value


EventId = Annotated[uuid.UUID, BeforeValidator(_require_canonical_uuid4)]
TraceId = Annotated[str, StringConstraints(strict=True, min_length=8, max_length=128), NoNul]


class PriceCollectedEvent(StrictRequestModel):
    """Immutable price snapshot published to ``raw-game-prices`` by collector-go."""

    schema_version: Literal["1.0"]
    event_id: EventId
    trace_id: TraceId
    listing_id: uuid.UUID
    storefront: StorefrontSlug
    external_id: ExternalId
    currency: CurrencyCode
    base_price_cents: Cents
    final_price_cents: Cents
    discount_percent: DiscountPercent
    availability: AvailabilityStatus
    store_url: HttpUrlStr
    collected_at: Rfc3339Datetime

    @model_validator(mode="after")
    def _prices_and_discount_are_consistent(self) -> Self:
        if self.final_price_cents > self.base_price_cents:
            msg = "final_price_cents must be <= base_price_cents"
            raise ValueError(msg)
        low, high = discount_percent_bounds(self.base_price_cents, self.final_price_cents)
        if not low <= self.discount_percent <= high:
            msg = (
                f"discount_percent {self.discount_percent} is inconsistent with "
                f"base_price_cents/final_price_cents (expected {low}..{high})"
            )
            raise ValueError(msg)
        return self


def discount_percent_bounds(base_price_cents: int, final_price_cents: int) -> tuple[int, int]:
    """Inclusive ``discount_percent`` bounds for a price pair (``data-model.md`` §A.1).

    Integer-only arithmetic: ``0`` when there is no saving (including ``base == 0``), ``100``
    for a 100%-off giveaway, otherwise the floor/ceiling of ``savings * 100 / base``.
    """
    savings = base_price_cents - final_price_cents
    if base_price_cents == 0 or savings == 0:
        return (0, 0)
    if savings == base_price_cents:
        return (100, 100)
    scaled = savings * 100
    return (scaled // base_price_cents, (scaled + base_price_cents - 1) // base_price_cents)


class ManifestListing(StrictRequestModel):
    """One active listing eligible for scheduled collection."""

    listing_id: uuid.UUID
    storefront: StorefrontSlug
    external_id: ExternalId
    currency: CurrencyCode
    store_url: HttpUrlStr


class ActiveListingsManifest(StrictRequestModel):
    """``active-listings.json`` catalog snapshot exported to GCS for collector-go."""

    schema_version: Literal["1.0"]
    generated_at: Rfc3339Datetime
    listings: list[ManifestListing]


class PubSubMessage(BaseModel):
    """Pub/Sub push ``message``; extra keys (``publishTime``, ``message_id``) are ignored."""

    model_config = ConfigDict(extra="ignore", frozen=True, populate_by_name=True)

    data: StrictStr
    message_id: StrictStr = Field(alias="messageId")
    attributes: dict[str, str] | None = None


class PubSubPushEnvelope(BaseModel):
    """Cloud Pub/Sub push request body (``deliveryAttempt`` and other keys are ignored)."""

    model_config = ConfigDict(extra="ignore", frozen=True)

    message: PubSubMessage
    subscription: StrictStr
