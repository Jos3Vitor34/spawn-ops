"""Read-side queries: price history, currency-grouped active deals, and alerts (US3, FR-019).

Statement builders are public so their PostgreSQL plans can be verified against the
``SC-007`` indexes (``ix_price_snapshots_listing_collected_desc`` and the partial
``ix_price_snapshots_listing_currency_min``).

Read-time historical lows follow ``data-model.md`` §4.D: the minimum and maximum
``final_price_cents`` over ``available`` snapshots of the same ``(listing_id, currency)`` (never
across currencies or editions); a snapshot is flagged only when it is available, not
free-to-play (``base_price_cents > 0``), actively discounted
(``final_price_cents < base_price_cents``), equals that minimum (ties included) and is below
that maximum (a higher price was observed). The deal engine applies the same rule at alert time
over prior snapshots, so alerts, ``/deals`` and ``/history`` agree; its ``all_time_low`` rule
stays strict ``<``.
"""

from __future__ import annotations

import uuid
from itertools import groupby
from typing import Any, Final

from sqlalchemy import Select, and_, case, func, or_, select
from sqlalchemy.dialects.postgresql import distinct_on
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from spawnops_analytics.db.models import (
    AlertDelivery,
    PriceAlert,
    PriceSnapshot,
    StorefrontListing,
    TrackedGame,
)
from spawnops_analytics.schemas.common import CurrencyCode, DeliveryChannel, StorefrontSlug
from spawnops_analytics.schemas.deals import (
    ActiveDealItem,
    AlertDeliveryResponse,
    CrossStoreContextResponse,
    CurrencyDealsGroup,
    PriceAlertResponse,
    PriceSnapshotResponse,
)

__all__ = [
    "game_exists",
    "get_active_deals",
    "get_history",
    "historical_low_statement",
    "history_statement",
    "latest_snapshot_statement",
    "list_alerts",
    "list_pending_alerts",
]

AVAILABLE: Final = "available"
RETRYABLE_DELIVERY_STATUSES: Final = ("pending", "failed")


def _is_historical_low(
    base: int, final: int, availability: str, lowest: int | None, highest: int | None
) -> bool:
    return (
        availability == AVAILABLE
        and base > 0
        and final < base
        and lowest is not None
        and final == lowest
        and highest is not None
        and final < highest
    )


# --------------------------------------------------------------------------- statements


def history_statement(
    game_id: uuid.UUID,
    storefront: StorefrontSlug | None,
    currency: CurrencyCode | None,
) -> Select[*tuple[Any, ...]]:
    """Chronological snapshots of one game with the per-(listing_id, currency) min and max.

    The storefront/currency filters only remove whole partitions, so each remaining listing's
    window minimum and maximum stay exact.
    """
    available_price = case(
        (PriceSnapshot.availability == AVAILABLE, PriceSnapshot.final_price_cents)
    )
    partition = (PriceSnapshot.listing_id, PriceSnapshot.currency)
    lowest = func.min(available_price).over(partition_by=partition)
    highest = func.max(available_price).over(partition_by=partition)
    statement = (
        select(
            PriceSnapshot.id,
            PriceSnapshot.event_id,
            PriceSnapshot.listing_id,
            StorefrontListing.storefront,
            PriceSnapshot.currency,
            PriceSnapshot.base_price_cents,
            PriceSnapshot.final_price_cents,
            PriceSnapshot.discount_percent,
            PriceSnapshot.availability,
            PriceSnapshot.store_url,
            PriceSnapshot.collected_at,
            lowest.label("lowest_price_cents"),
            highest.label("highest_price_cents"),
        )
        .join(StorefrontListing, StorefrontListing.id == PriceSnapshot.listing_id)
        .where(StorefrontListing.game_id == game_id)
        .order_by(PriceSnapshot.collected_at, PriceSnapshot.id)
    )
    if storefront is not None:
        statement = statement.where(StorefrontListing.storefront == storefront)
    if currency is not None:
        statement = statement.where(PriceSnapshot.currency == currency)
    return statement


def historical_low_statement() -> Select[uuid.UUID, str, int, int]:
    """All-time low and high per listing and currency over ``available`` snapshots.

    Both aggregates are served by the partial index ``ix_price_snapshots_listing_currency_min``.
    """
    return (
        select(
            PriceSnapshot.listing_id,
            PriceSnapshot.currency,
            func.min(PriceSnapshot.final_price_cents).label("lowest_price_cents"),
            func.max(PriceSnapshot.final_price_cents).label("highest_price_cents"),
        )
        .where(PriceSnapshot.availability == AVAILABLE)
        .group_by(PriceSnapshot.listing_id, PriceSnapshot.currency)
    )


def latest_snapshot_statement() -> Select[Any]:
    """Most recently *collected* snapshot per listing (out-of-order arrivals do not win)."""
    return (
        select(PriceSnapshot)
        .ext(distinct_on(PriceSnapshot.listing_id))
        .order_by(PriceSnapshot.listing_id, PriceSnapshot.collected_at.desc())
    )


# --------------------------------------------------------------------------- history


async def game_exists(session: AsyncSession, game_id: uuid.UUID) -> bool:
    return await session.get(TrackedGame, game_id) is not None


async def get_history(
    session: AsyncSession,
    game_id: uuid.UUID,
    *,
    storefront: StorefrontSlug | None = None,
    currency: CurrencyCode | None = None,
) -> list[PriceSnapshotResponse]:
    rows = (await session.execute(history_statement(game_id, storefront, currency))).all()
    return [
        PriceSnapshotResponse(
            id=row.id,
            event_id=row.event_id,
            listing_id=row.listing_id,
            storefront=row.storefront,
            currency=row.currency,
            base_price_cents=row.base_price_cents,
            final_price_cents=row.final_price_cents,
            discount_percent=row.discount_percent,
            availability=row.availability,
            store_url=row.store_url,
            is_historical_low=_is_historical_low(
                row.base_price_cents,
                row.final_price_cents,
                row.availability,
                row.lowest_price_cents,
                row.highest_price_cents,
            ),
            collected_at=row.collected_at,
        )
        for row in rows
    ]


# --------------------------------------------------------------------------- deals


async def get_active_deals(
    session: AsyncSession, *, currency: CurrencyCode | None = None, min_discount: int = 1
) -> list[CurrencyDealsGroup]:
    """Current discounted, available snapshots of active listings, one group per currency."""
    latest = latest_snapshot_statement().subquery("latest")
    lows = historical_low_statement().subquery("lows")
    statement = (
        select(
            latest.c.listing_id,
            latest.c.currency,
            latest.c.base_price_cents,
            latest.c.final_price_cents,
            latest.c.discount_percent,
            latest.c.availability,
            latest.c.store_url,
            latest.c.collected_at,
            StorefrontListing.game_id,
            StorefrontListing.storefront,
            TrackedGame.title,
            lows.c.lowest_price_cents,
            lows.c.highest_price_cents,
        )
        .join(StorefrontListing, StorefrontListing.id == latest.c.listing_id)
        .join(TrackedGame, TrackedGame.id == StorefrontListing.game_id)
        .outerjoin(
            lows,
            and_(lows.c.listing_id == latest.c.listing_id, lows.c.currency == latest.c.currency),
        )
        .where(
            StorefrontListing.status == "active",
            TrackedGame.is_active.is_(True),
            latest.c.availability == AVAILABLE,
            latest.c.discount_percent >= min_discount,
        )
        .order_by(
            latest.c.currency,
            latest.c.discount_percent.desc(),
            latest.c.final_price_cents,
            TrackedGame.title,
            latest.c.listing_id,
        )
    )
    if currency is not None:
        statement = statement.where(latest.c.currency == currency)

    rows = (await session.execute(statement)).all()
    deals = [
        ActiveDealItem(
            listing_id=row.listing_id,
            game_id=row.game_id,
            game_title=row.title,
            storefront=row.storefront,
            currency=row.currency,
            base_price_cents=row.base_price_cents,
            final_price_cents=row.final_price_cents,
            discount_percent=row.discount_percent,
            is_historical_low=_is_historical_low(
                row.base_price_cents,
                row.final_price_cents,
                row.availability,
                row.lowest_price_cents,
                row.highest_price_cents,
            ),
            store_url=row.store_url,
            collected_at=row.collected_at,
        )
        for row in rows
    ]
    return [
        CurrencyDealsGroup(currency=code, deals=list(items))
        for code, items in groupby(deals, key=lambda deal: deal.currency)
    ]


# --------------------------------------------------------------------------- alerts


def _alert_response(alert: PriceAlert) -> PriceAlertResponse:
    deliveries = sorted(alert.deliveries, key=lambda delivery: delivery.channel)
    return PriceAlertResponse(
        id=alert.id,
        snapshot_id=alert.snapshot_id,
        listing_id=alert.listing_id,
        game_title=alert.game_title,
        storefront=alert.storefront,  # type: ignore[arg-type]
        currency=alert.currency,
        base_price_cents=alert.base_price_cents,
        final_price_cents=alert.final_price_cents,
        discount_percent=alert.discount_percent,
        is_historical_low=alert.is_historical_low,
        triggered_rules=alert.triggered_rules,  # type: ignore[arg-type]
        store_url=alert.store_url,
        cross_store_context=(
            None
            if alert.cross_store_context is None
            else CrossStoreContextResponse.model_validate(alert.cross_store_context)
        ),
        deliveries=[AlertDeliveryResponse.model_validate(delivery) for delivery in deliveries],
        created_at=alert.created_at,
    )


async def list_alerts(
    session: AsyncSession, *, limit: int, currency: CurrencyCode | None = None
) -> list[PriceAlertResponse]:
    """Most recent alerts first (one currency when given), with every channel delivery embedded."""
    statement = (
        select(PriceAlert)
        .options(selectinload(PriceAlert.deliveries))
        .order_by(PriceAlert.created_at.desc(), PriceAlert.id.desc())
        .limit(limit)
    )
    if currency is not None:
        statement = statement.where(PriceAlert.currency == currency)
    alerts = (await session.scalars(statement)).all()
    return [_alert_response(alert) for alert in alerts]


async def list_pending_alerts(
    session: AsyncSession,
    *,
    channel: DeliveryChannel | None = None,
    max_attempts: int = 5,
    limit: int = 20,
) -> list[PriceAlertResponse]:
    """Up to ``limit`` alerts with dispatchable deliveries (only those embedded).

    A delivery is dispatchable (``data-model.md`` §4.A, FR-016) while ``pending`` or ``failed``,
    below both its own ``max_attempts`` and the caller's ``max_attempts`` cap, and not backing
    off (``next_retry_at`` unset or already due), on ``channel`` when given; deliveries in
    backoff or ``dead_letter`` are skipped and n8n only sends the channels that still need it.

    Alerts are ordered by their least-attempted dispatchable delivery, then oldest first. The
    first 5-minute backoff always elapses before the next 30-minute n8n poll, so plain
    oldest-first order would let 20 failing older alerts fill ``limit=20`` again and delay a
    never-attempted alert (SC-005).
    """
    conditions = [
        AlertDelivery.status.in_(RETRYABLE_DELIVERY_STATUSES),
        AlertDelivery.attempt_count < AlertDelivery.max_attempts,
        AlertDelivery.attempt_count < max_attempts,
        or_(AlertDelivery.next_retry_at.is_(None), AlertDelivery.next_retry_at <= func.now()),
    ]
    if channel is not None:
        conditions.append(AlertDelivery.channel == channel)
    dispatchable = and_(*conditions)
    least_attempted = (
        select(func.min(AlertDelivery.attempt_count))
        .where(AlertDelivery.alert_id == PriceAlert.id, dispatchable)
        .correlate(PriceAlert)
        .scalar_subquery()
    )
    alerts = (
        await session.scalars(
            select(PriceAlert)
            .where(PriceAlert.deliveries.any(dispatchable))
            .options(selectinload(PriceAlert.deliveries.and_(dispatchable)))
            .order_by(least_attempted, PriceAlert.created_at, PriceAlert.id)
            .limit(limit)
        )
    ).all()
    return [_alert_response(alert) for alert in alerts]
