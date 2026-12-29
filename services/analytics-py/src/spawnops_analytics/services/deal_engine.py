"""Deal intelligence engine: idempotent snapshot ingestion, deal rules, and alert suppression.

``evaluate_snapshot`` is the pure rule core (FR-012 to FR-014). ``process_price_event`` applies it
transactionally for one ``PriceCollectedEvent``:

0. Events whose ``collected_at`` lies beyond ``now_utc + 5 minutes`` (injectable ``clock``) are
   rejected before any write so one skewed timestamp cannot poison ``MAX(collected_at)``.
1. ``SELECT ... FOR UPDATE`` on the parent ``storefront_listings`` row serializes concurrent
   snapshots of the same listing (R-004); unknown listings and any ``currency`` /
   ``storefront`` / ``external_id`` mismatch raise (``data-model.md`` §A.1).
2. ``INSERT ... ON CONFLICT (event_id) DO NOTHING RETURNING id`` absorbs Pub/Sub redeliveries.
3. Out-of-order events (``collected_at`` older than the listing's prior maximum) are kept for
   history but never mutate listing state nor emit alerts (§A.2).
4. Paused listings and inactive games record the snapshot and ``last_availability`` only;
   deal evaluation and alerts are suppressed (§A.3).
5. For ``available`` snapshots, the prior historical low and high are computed strictly within
   the same listing and currency over ``available`` rows only (``0`` sentinels are ignored).
   ``is_historical_low`` follows ``data-model.md`` §4.D, so an alert reports the same flag that
   ``/deals`` and ``/history`` report for its snapshot; the ``all_time_low`` rule stays strict.
6. A single consolidated ``price_alerts`` row plus ``discord``/``telegram`` deliveries is
   written when the suppression state allows, and the listing state is updated. The alert
   freezes an immutable same-currency ``cross_store_context`` (FR-011, research.md R-005): the
   cheapest other active listing of the same game and currency whose latest snapshot is
   ``available`` and was collected within 24 hours before the alerting snapshot.

The caller owns the transaction (commit / rollback); this module never commits. Use exactly
one transaction per event: batching several events in one transaction would hold several
listing locks at once and could deadlock with concurrent deliveries.
"""

from __future__ import annotations

import uuid
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any, Final

from sqlalchemy import func, insert, select, update
from sqlalchemy.dialects.postgresql import distinct_on
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.ext.asyncio import AsyncSession

from spawnops_analytics.core.logging import correlation_context, get_logger
from spawnops_analytics.db.models import (
    AlertDelivery,
    PriceAlert,
    PriceSnapshot,
    StorefrontListing,
    TrackedGame,
)
from spawnops_analytics.schemas.common import DealRule, DeliveryChannel
from spawnops_analytics.schemas.events import PriceCollectedEvent

__all__ = [
    "CROSS_STORE_WINDOW",
    "MAX_COLLECTED_AT_SKEW",
    "Clock",
    "CompetingQuote",
    "CurrencyMismatchError",
    "DealDecision",
    "DealEngineError",
    "FutureCollectedAtError",
    "IngestionResult",
    "ListingIdentityMismatchError",
    "UnknownListingError",
    "build_cross_store_context",
    "evaluate_snapshot",
    "is_future_collected_at",
    "is_out_of_order",
    "process_price_event",
    "utc_now",
]

AVAILABLE: Final = "available"
ACTIVE_STATUS: Final = "active"
DELIVERY_CHANNELS: Final[tuple[DeliveryChannel, ...]] = ("discord", "telegram")
# Tolerance for normal NTP drift between collector and analytics clocks (data-model.md §A.1).
MAX_COLLECTED_AT_SKEW: Final = timedelta(seconds=300)
# Competing snapshots older than this before the alerting snapshot are stale (FR-011).
CROSS_STORE_WINDOW: Final = timedelta(hours=24)

Clock = Callable[[], datetime]


def utc_now() -> datetime:
    """Default ``Clock``: the current timezone-aware UTC time."""
    return datetime.now(UTC)


logger = get_logger(__name__)


class DealEngineError(Exception):
    """Base class for permanent (non-retryable) domain validation failures."""


class UnknownListingError(DealEngineError):
    """The event references a ``listing_id`` that does not exist."""

    def __init__(self, listing_id: uuid.UUID) -> None:
        super().__init__(f"Unknown storefront listing {listing_id}")
        self.listing_id = listing_id


class ListingIdentityMismatchError(DealEngineError):
    """An event identity field differs from the target listing (``data-model.md`` §A.1)."""

    def __init__(self, listing_id: uuid.UUID, field: str, expected: str, received: str) -> None:
        super().__init__(
            f"{field} mismatch for listing {listing_id}: expected {expected!r}, got {received!r}"
        )
        self.listing_id = listing_id
        self.field = field
        self.expected = expected
        self.received = received


class CurrencyMismatchError(ListingIdentityMismatchError):
    """The event currency differs from the listing currency (FR-011)."""

    def __init__(self, listing_id: uuid.UUID, expected: str, received: str) -> None:
        super().__init__(listing_id, "currency", expected, received)


class FutureCollectedAtError(DealEngineError):
    """The event's ``collected_at`` exceeds ``now_utc + MAX_COLLECTED_AT_SKEW``."""

    def __init__(self, listing_id: uuid.UUID) -> None:
        super().__init__(f"collected_at is too far in the future for listing {listing_id}")
        self.listing_id = listing_id


@dataclass(frozen=True, slots=True)
class DealDecision:
    """Outcome of evaluating one snapshot against the deal rules and suppression state."""

    evaluated: bool
    triggered_rules: tuple[DealRule, ...]
    should_alert: bool
    new_last_alerted_price_cents: int | None
    is_historical_low: bool = False


@dataclass(frozen=True, slots=True)
class IngestionResult:
    """Outcome of ``process_price_event``."""

    snapshot_id: uuid.UUID | None
    duplicate: bool
    alert_id: uuid.UUID | None
    triggered_rules: tuple[DealRule, ...]
    stale: bool = False
    monitoring_paused: bool = False


@dataclass(frozen=True, slots=True)
class CompetingQuote:
    """Latest ``available`` same-currency price of another active listing of the same game."""

    storefront: str
    final_price_cents: int
    store_url: str
    collected_at: datetime


def build_cross_store_context(
    *, alert_final_price_cents: int, competitors: Sequence[CompetingQuote]
) -> dict[str, Any] | None:
    """Freeze the cheapest competitor as the ``price_alerts.cross_store_context`` payload (pure).

    Ties on price prefer the most recent ``collected_at``, then the storefront slug ascending.
    ``None`` when there is no competitor. Prices stay integer cents in the alert's currency.
    """
    if not competitors:
        return None
    # Stable sorts: the last key applied is the primary one.
    ordered = sorted(competitors, key=lambda quote: quote.storefront)
    ordered.sort(key=lambda quote: quote.collected_at, reverse=True)
    cheapest = min(ordered, key=lambda quote: quote.final_price_cents)
    return {
        "is_best_tracked_price": alert_final_price_cents <= cheapest.final_price_cents,
        "cheapest_competing_storefront": cheapest.storefront,
        "cheapest_competing_price_cents": cheapest.final_price_cents,
        "cheapest_competing_store_url": cheapest.store_url,
        "cheapest_competing_collected_at": _iso_utc(cheapest.collected_at),
    }


def _iso_utc(value: datetime) -> str:
    return value.astimezone(UTC).isoformat().replace("+00:00", "Z")


def is_future_collected_at(*, collected_at: datetime, now: datetime) -> bool:
    """Return whether ``collected_at`` lies beyond the allowed clock skew (pure)."""
    return collected_at > now + MAX_COLLECTED_AT_SKEW


def is_out_of_order(*, collected_at: datetime, prior_max_collected_at: datetime | None) -> bool:
    """Return whether an event is older than the newest snapshot already recorded (pure)."""
    return prior_max_collected_at is not None and collected_at < prior_max_collected_at


def evaluate_snapshot(
    *,
    base_price_cents: int,
    final_price_cents: int,
    discount_percent: int,
    availability: str,
    prior_min_price_cents: int | None,
    prior_max_price_cents: int | None,
    target_price_cents: int | None,
    last_alerted_price_cents: int | None,
    major_discount_threshold: int,
    monitoring_active: bool,
) -> DealDecision:
    """Evaluate FR-012 deal rules and FR-014 strict state-change suppression (pure).

    Unavailable/delisted snapshots and inactive monitoring (paused listing or inactive game)
    skip evaluation and keep ``last_alerted_price_cents`` unchanged.

    ``is_historical_low`` (data-model.md §4.D) requires an actively discounted paid price that
    equals or beats the prior minimum while staying below the prior maximum, so a first
    snapshot (or a price never seen higher) is not a low, while a tie after a higher price is.
    """
    if availability != AVAILABLE or not monitoring_active:
        return DealDecision(
            evaluated=False,
            triggered_rules=(),
            should_alert=False,
            new_last_alerted_price_cents=last_alerted_price_cents,
        )

    is_historical_low = (
        base_price_cents > 0
        and final_price_cents < base_price_cents
        and prior_min_price_cents is not None
        and prior_max_price_cents is not None
        and final_price_cents <= prior_min_price_cents
        and final_price_cents < prior_max_price_cents
    )
    rules: list[DealRule] = []
    if (
        prior_min_price_cents is not None
        and base_price_cents > 0
        and final_price_cents < prior_min_price_cents
    ):
        rules.append("all_time_low")
    if target_price_cents is not None and final_price_cents <= target_price_cents:
        rules.append("target_price_reached")
    if base_price_cents > 0 and discount_percent >= major_discount_threshold:
        rules.append("major_discount_drop")

    if not rules:
        # Promotion ended (or never started): clear suppression so a future drop re-alerts.
        return DealDecision(
            evaluated=True,
            triggered_rules=(),
            should_alert=False,
            new_last_alerted_price_cents=None,
            is_historical_low=is_historical_low,
        )

    if last_alerted_price_cents is None or final_price_cents < last_alerted_price_cents:
        return DealDecision(
            evaluated=True,
            triggered_rules=tuple(rules),
            should_alert=True,
            new_last_alerted_price_cents=final_price_cents,
            is_historical_low=is_historical_low,
        )
    return DealDecision(
        evaluated=True,
        triggered_rules=tuple(rules),
        should_alert=False,
        new_last_alerted_price_cents=last_alerted_price_cents,
        is_historical_low=is_historical_low,
    )


async def process_price_event(
    session: AsyncSession,
    event: PriceCollectedEvent,
    *,
    major_discount_threshold: int,
    clock: Clock = utc_now,
) -> IngestionResult:
    """Record ``event`` idempotently and emit a consolidated alert when warranted.

    Raises:
        FutureCollectedAtError: ``event.collected_at`` exceeds ``clock() + 5 minutes``.
        UnknownListingError: ``event.listing_id`` does not exist.
        ListingIdentityMismatchError: ``event.currency`` (``CurrencyMismatchError``),
            ``event.storefront`` or ``event.external_id`` differs from the listing.
    """
    with correlation_context(trace_id=event.trace_id, event_id=str(event.event_id)):
        now = clock()
        if is_future_collected_at(collected_at=event.collected_at, now=now):
            logger.warning(
                "price_event_rejected_future_collected_at",
                listing_id=str(event.listing_id),
                collected_at=event.collected_at.isoformat(),
                server_now=now.isoformat(),
            )
            raise FutureCollectedAtError(event.listing_id)
        listing = (
            await session.execute(
                select(
                    StorefrontListing.game_id,
                    StorefrontListing.currency,
                    StorefrontListing.storefront,
                    StorefrontListing.external_id,
                    StorefrontListing.status,
                    StorefrontListing.target_price_cents,
                    StorefrontListing.last_alerted_price_cents,
                    TrackedGame.title,
                    TrackedGame.is_active,
                )
                .join(TrackedGame, TrackedGame.id == StorefrontListing.game_id)
                .where(StorefrontListing.id == event.listing_id)
                .with_for_update(of=StorefrontListing)
            )
        ).one_or_none()
        if listing is None:
            logger.warning("price_event_rejected_unknown_listing", listing_id=str(event.listing_id))
            raise UnknownListingError(event.listing_id)
        _ensure_identity_matches(event, listing.currency, listing.storefront, listing.external_id)

        snapshot_id = await session.scalar(
            pg_insert(PriceSnapshot)
            .values(
                id=uuid.uuid4(),
                event_id=event.event_id,
                listing_id=event.listing_id,
                base_price_cents=event.base_price_cents,
                final_price_cents=event.final_price_cents,
                discount_percent=event.discount_percent,
                currency=event.currency,
                availability=event.availability,
                store_url=event.store_url,
                collected_at=event.collected_at,
            )
            .on_conflict_do_nothing(index_elements=[PriceSnapshot.event_id])
            .returning(PriceSnapshot.id)
        )
        if snapshot_id is None:
            logger.info("duplicate_price_event_absorbed", listing_id=str(event.listing_id))
            return IngestionResult(
                snapshot_id=None, duplicate=True, alert_id=None, triggered_rules=()
            )

        prior_max_collected_at = await session.scalar(
            select(func.max(PriceSnapshot.collected_at)).where(
                PriceSnapshot.listing_id == event.listing_id,
                PriceSnapshot.id != snapshot_id,
            )
        )
        if is_out_of_order(
            collected_at=event.collected_at, prior_max_collected_at=prior_max_collected_at
        ):
            logger.info(
                "out_of_order_price_event_recorded",
                listing_id=str(event.listing_id),
                snapshot_id=str(snapshot_id),
                collected_at=event.collected_at.isoformat(),
                prior_max_collected_at=(
                    prior_max_collected_at.isoformat() if prior_max_collected_at else None
                ),
            )
            return IngestionResult(
                snapshot_id=snapshot_id,
                duplicate=False,
                alert_id=None,
                triggered_rules=(),
                stale=True,
            )

        monitoring_active = listing.status == ACTIVE_STATUS and listing.is_active
        prior_min: int | None = None
        prior_max: int | None = None
        if event.availability == AVAILABLE and monitoring_active:
            prior_min, prior_max = (
                await session.execute(
                    select(
                        func.min(PriceSnapshot.final_price_cents),
                        func.max(PriceSnapshot.final_price_cents),
                    ).where(
                        PriceSnapshot.listing_id == event.listing_id,
                        PriceSnapshot.currency == event.currency,
                        PriceSnapshot.availability == AVAILABLE,
                        PriceSnapshot.id != snapshot_id,
                    )
                )
            ).one()

        decision = evaluate_snapshot(
            base_price_cents=event.base_price_cents,
            final_price_cents=event.final_price_cents,
            discount_percent=event.discount_percent,
            availability=event.availability,
            prior_min_price_cents=prior_min,
            prior_max_price_cents=prior_max,
            target_price_cents=listing.target_price_cents,
            last_alerted_price_cents=listing.last_alerted_price_cents,
            major_discount_threshold=major_discount_threshold,
            monitoring_active=monitoring_active,
        )

        await session.execute(
            update(StorefrontListing)
            .where(StorefrontListing.id == event.listing_id)
            .values(
                last_availability=event.availability,
                last_alerted_price_cents=decision.new_last_alerted_price_cents,
                updated_at=func.now(),
            )
        )

        alert_id: uuid.UUID | None = None
        cross_store_context: dict[str, Any] | None = None
        if decision.should_alert:
            alert_id = uuid.uuid4()
            cross_store_context = build_cross_store_context(
                alert_final_price_cents=event.final_price_cents,
                competitors=await _competing_quotes(
                    session,
                    game_id=listing.game_id,
                    listing_id=event.listing_id,
                    currency=event.currency,
                    collected_at=event.collected_at,
                    now=now,
                ),
            )
            await session.execute(
                insert(PriceAlert).values(
                    id=alert_id,
                    snapshot_id=snapshot_id,
                    listing_id=event.listing_id,
                    triggered_rules=list(decision.triggered_rules),
                    is_historical_low=decision.is_historical_low,
                    game_title=listing.title,
                    storefront=listing.storefront,
                    currency=event.currency,
                    base_price_cents=event.base_price_cents,
                    final_price_cents=event.final_price_cents,
                    discount_percent=event.discount_percent,
                    store_url=event.store_url,
                    cross_store_context=cross_store_context,
                )
            )
            await session.execute(
                insert(AlertDelivery),
                [
                    {"id": uuid.uuid4(), "alert_id": alert_id, "channel": channel}
                    for channel in DELIVERY_CHANNELS
                ],
            )

        logger.info(
            "price_snapshot_recorded",
            listing_id=str(event.listing_id),
            snapshot_id=str(snapshot_id),
            availability=event.availability,
            currency=event.currency,
            final_price_cents=event.final_price_cents,
            monitoring_paused=not monitoring_active,
            triggered_rules=list(decision.triggered_rules),
            alert_id=str(alert_id) if alert_id else None,
            has_cross_store_context=cross_store_context is not None,
            alert_suppressed=bool(decision.triggered_rules) and not decision.should_alert,
        )
        return IngestionResult(
            snapshot_id=snapshot_id,
            duplicate=False,
            alert_id=alert_id,
            triggered_rules=decision.triggered_rules,
            monitoring_paused=not monitoring_active,
        )


async def _competing_quotes(
    session: AsyncSession,
    *,
    game_id: uuid.UUID,
    listing_id: uuid.UUID,
    currency: str,
    collected_at: datetime,
    now: datetime,
) -> list[CompetingQuote]:
    """Latest snapshot of every other active same-game, same-currency listing, kept only when it
    is ``available`` and was collected in ``[collected_at - 24h, now]`` (research.md R-005).

    Paused listings, other currencies, and listings whose latest snapshot is unavailable,
    delisted or stale never qualify.
    """
    latest = (
        select(
            PriceSnapshot.listing_id,
            PriceSnapshot.final_price_cents,
            PriceSnapshot.availability,
            PriceSnapshot.collected_at,
        )
        .join(StorefrontListing, StorefrontListing.id == PriceSnapshot.listing_id)
        .where(
            StorefrontListing.game_id == game_id,
            StorefrontListing.id != listing_id,
            StorefrontListing.status == ACTIVE_STATUS,
            StorefrontListing.currency == currency,
            PriceSnapshot.currency == currency,
        )
        .ext(distinct_on(PriceSnapshot.listing_id))
        .order_by(
            PriceSnapshot.listing_id, PriceSnapshot.collected_at.desc(), PriceSnapshot.id.desc()
        )
        .subquery()
    )
    rows = await session.execute(
        select(
            StorefrontListing.storefront,
            StorefrontListing.store_url,
            latest.c.final_price_cents,
            latest.c.collected_at,
        )
        .join(latest, latest.c.listing_id == StorefrontListing.id)
        .where(
            latest.c.availability == AVAILABLE,
            latest.c.collected_at >= collected_at - CROSS_STORE_WINDOW,
            latest.c.collected_at <= now,
        )
    )
    return [
        CompetingQuote(
            storefront=row.storefront,
            final_price_cents=row.final_price_cents,
            store_url=row.store_url,
            collected_at=row.collected_at,
        )
        for row in rows
    ]


def _ensure_identity_matches(
    event: PriceCollectedEvent, currency: str, storefront: str, external_id: str
) -> None:
    """Raise when the event's currency, storefront, or external_id differs from the listing."""
    if currency != event.currency:
        logger.warning(
            "price_event_rejected_currency_mismatch",
            listing_id=str(event.listing_id),
            expected_currency=currency,
            received_currency=event.currency,
        )
        raise CurrencyMismatchError(event.listing_id, currency, event.currency)
    for field, expected, received in (
        ("storefront", storefront, event.storefront),
        ("external_id", external_id, event.external_id),
    ):
        if expected != received:
            logger.warning(
                "price_event_rejected_identity_mismatch",
                listing_id=str(event.listing_id),
                field=field,
            )
            raise ListingIdentityMismatchError(event.listing_id, field, expected, received)
