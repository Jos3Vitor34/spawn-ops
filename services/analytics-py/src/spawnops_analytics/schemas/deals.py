"""Price history, deal, alert, and delivery schemas (``contracts/analytics-api.openapi.yaml``).

Fields map to ``price_alerts.triggered_rules`` and ``alert_deliveries.channel`` /
``alert_deliveries.status`` in ``data-model.md``. Deals are always grouped per currency.
"""

from __future__ import annotations

import uuid
from datetime import datetime
from typing import Annotated, Literal

from pydantic import Field, StrictInt, StringConstraints

from spawnops_analytics.schemas.common import (
    AvailabilityStatus,
    Cents,
    CurrencyCode,
    DealRule,
    DeliveryChannel,
    DeliveryStatus,
    DiscountPercent,
    NoNul,
    ResponseModel,
    StorefrontSlug,
    StrictRequestModel,
)


class PriceSnapshotResponse(ResponseModel):
    id: uuid.UUID
    event_id: uuid.UUID
    listing_id: uuid.UUID
    storefront: StorefrontSlug
    currency: CurrencyCode
    base_price_cents: Cents
    final_price_cents: Cents
    discount_percent: DiscountPercent
    availability: AvailabilityStatus
    store_url: str
    is_historical_low: bool
    collected_at: datetime


class ActiveDealItem(ResponseModel):
    listing_id: uuid.UUID
    game_id: uuid.UUID
    game_title: str
    storefront: StorefrontSlug
    currency: CurrencyCode
    base_price_cents: Cents
    final_price_cents: Cents
    discount_percent: DiscountPercent
    is_historical_low: bool
    store_url: str
    collected_at: datetime


class CurrencyDealsGroup(ResponseModel):
    currency: CurrencyCode
    deals: list[ActiveDealItem]


class AlertDeliveryResponse(ResponseModel):
    """One channel delivery with its retry governance (``data-model.md`` §3, FR-015..FR-017).

    ``next_retry_at`` is set only while a ``failed`` delivery backs off; ``dead_letter`` is
    terminal once ``attempt_count`` reaches ``max_attempts``.
    """

    id: uuid.UUID
    channel: DeliveryChannel
    status: DeliveryStatus
    attempt_count: Annotated[StrictInt, Field(ge=0)]
    max_attempts: Annotated[StrictInt, Field(ge=1)]
    next_retry_at: datetime | None = None
    last_error: str | None = None
    delivered_at: datetime | None = None
    updated_at: datetime


class CrossStoreContextResponse(ResponseModel):
    """Same-currency competing best price frozen at alert creation (``data-model.md`` §2)."""

    is_best_tracked_price: bool
    cheapest_competing_storefront: StorefrontSlug
    cheapest_competing_price_cents: Cents
    cheapest_competing_store_url: str
    cheapest_competing_collected_at: datetime


class PriceAlertResponse(ResponseModel):
    id: uuid.UUID
    snapshot_id: uuid.UUID
    listing_id: uuid.UUID
    game_title: str
    storefront: StorefrontSlug
    currency: CurrencyCode
    base_price_cents: Cents
    final_price_cents: Cents
    discount_percent: DiscountPercent
    is_historical_low: bool
    triggered_rules: Annotated[list[DealRule], Field(min_length=1)]
    store_url: str
    # Required but nullable: null when no qualifying same-currency competitor existed.
    cross_store_context: CrossStoreContextResponse | None
    deliveries: list[AlertDeliveryResponse]
    created_at: datetime


class DeliveryAckRequest(StrictRequestModel):
    status: Literal["delivered", "failed"]
    error_message: Annotated[str, StringConstraints(strict=True, max_length=1000), NoNul] | None = (
        None
    )
