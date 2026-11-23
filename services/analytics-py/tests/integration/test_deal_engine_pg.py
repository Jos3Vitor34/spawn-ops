"""PostgreSQL 16 integration tests for the transactional deal engine (T019).

``process_price_event`` runs inside a caller-managed transaction; these tests own the
transaction boundaries (``async with session.begin()``) exactly like the ingestion route will.
"""

from __future__ import annotations

import asyncio
import uuid
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, async_sessionmaker

from spawnops_analytics.db.models import (
    AlertDelivery,
    PriceAlert,
    PriceSnapshot,
    StorefrontListing,
    TrackedGame,
)
from spawnops_analytics.schemas.events import PriceCollectedEvent
from spawnops_analytics.services.deal_engine import (
    CurrencyMismatchError,
    IngestionResult,
    UnknownListingError,
    process_price_event,
)

pytestmark = pytest.mark.integration

THRESHOLD = 50
BASE_TIME = datetime(2026, 11, 23, 12, 0, tzinfo=UTC)
Factory = async_sessionmaker[AsyncSession]


async def _create_listing(
    factory: Factory,
    *,
    currency: str = "BRL",
    target_price_cents: int | None = None,
    game: TrackedGame | None = None,
) -> StorefrontListing:
    async with factory() as session, session.begin():
        if game is None:
            game = TrackedGame(title="Elden Ring")
            session.add(game)
            await session.flush()
        listing = StorefrontListing(
            game_id=game.id,
            storefront="steam",
            external_id="1245620",
            store_url="https://store.steampowered.com/app/1245620/",
            currency=currency,
            target_price_cents=target_price_cents,
        )
        session.add(listing)
    return listing


def _event(listing: StorefrontListing, minute: int = 0, **overrides: Any) -> PriceCollectedEvent:
    payload: dict[str, Any] = {
        "schema_version": "1.0",
        "event_id": str(uuid.uuid4()),
        "trace_id": "run-20261123T120000Z-7a9c1e2b",
        "listing_id": str(listing.id),
        "storefront": "steam",
        "external_id": listing.external_id,
        "currency": listing.currency,
        "base_price_cents": 24990,
        "final_price_cents": 24990,
        "discount_percent": 0,
        "availability": "available",
        "store_url": listing.store_url,
        "collected_at": (BASE_TIME + timedelta(minutes=minute)).isoformat(),
        **overrides,
    }
    return PriceCollectedEvent.model_validate(payload)


async def _process(factory: Factory, event: PriceCollectedEvent) -> IngestionResult:
    async with factory() as session, session.begin():
        return await process_price_event(session, event, major_discount_threshold=THRESHOLD)


async def _count(factory: Factory, model: type[Any]) -> int:
    async with factory() as session:
        return int(await session.scalar(select(func.count()).select_from(model)) or 0)


async def _listing_state(factory: Factory, listing_id: uuid.UUID) -> StorefrontListing:
    async with factory() as session:
        listing = await session.get(StorefrontListing, listing_id)
        assert listing is not None
        return listing


# --------------------------------------------------------------------------- validation


async def test_unknown_listing_is_rejected_without_writes(
    clean_db: AsyncEngine, session_factory: Factory
) -> None:
    listing = await _create_listing(session_factory)
    event = _event(listing, listing_id=str(uuid.uuid4()))

    with pytest.raises(UnknownListingError):
        await _process(session_factory, event)
    assert await _count(session_factory, PriceSnapshot) == 0


async def test_currency_mismatch_is_rejected_without_writes(
    clean_db: AsyncEngine, session_factory: Factory
) -> None:
    listing = await _create_listing(session_factory, currency="BRL")

    with pytest.raises(CurrencyMismatchError):
        await _process(session_factory, _event(listing, currency="USD"))
    assert await _count(session_factory, PriceSnapshot) == 0
    assert (await _listing_state(session_factory, listing.id)).last_availability is None


# --------------------------------------------------------------------------- idempotency


async def test_triple_duplicate_delivery_is_absorbed_idempotently(
    clean_db: AsyncEngine, session_factory: Factory
) -> None:
    listing = await _create_listing(session_factory)
    event = _event(listing, final_price_cents=12495, discount_percent=50)

    results = [await _process(session_factory, event) for _ in range(3)]

    assert [r.duplicate for r in results] == [False, True, True]
    assert results[0].alert_id is not None
    assert all(r.alert_id is None for r in results[1:])
    assert await _count(session_factory, PriceSnapshot) == 1
    assert await _count(session_factory, PriceAlert) == 1
    assert await _count(session_factory, AlertDelivery) == 2


async def test_concurrent_duplicate_deliveries_record_one_snapshot(
    clean_db: AsyncEngine, session_factory: Factory
) -> None:
    listing = await _create_listing(session_factory)
    event = _event(listing, final_price_cents=12495, discount_percent=50)

    results = await asyncio.gather(*(_process(session_factory, event) for _ in range(3)))

    assert sorted(r.duplicate for r in results) == [False, True, True]
    assert await _count(session_factory, PriceSnapshot) == 1
    assert await _count(session_factory, PriceAlert) == 1


# --------------------------------------------------------------------------- alerts


async def test_qualifying_snapshot_creates_one_alert_and_two_pending_deliveries(
    clean_db: AsyncEngine, session_factory: Factory
) -> None:
    listing = await _create_listing(session_factory, target_price_cents=15000)

    result = await _process(
        session_factory, _event(listing, final_price_cents=12495, discount_percent=50)
    )

    assert result.triggered_rules == ("target_price_reached", "major_discount_drop")
    async with session_factory() as session:
        alert = (await session.scalars(select(PriceAlert))).one()
        deliveries = (await session.scalars(select(AlertDelivery))).all()
    assert alert.id == result.alert_id
    assert alert.snapshot_id == result.snapshot_id
    assert alert.triggered_rules == ["target_price_reached", "major_discount_drop"]
    assert alert.is_historical_low is False
    assert (alert.game_title, alert.storefront, alert.currency) == ("Elden Ring", "steam", "BRL")
    assert (alert.base_price_cents, alert.final_price_cents, alert.discount_percent) == (
        24990,
        12495,
        50,
    )
    assert alert.store_url == listing.store_url
    assert sorted((d.channel, d.status, d.attempt_count) for d in deliveries) == [
        ("discord", "pending", 0),
        ("telegram", "pending", 0),
    ]
    state = await _listing_state(session_factory, listing.id)
    assert state.last_alerted_price_cents == 12495
    assert state.last_availability == "available"


async def test_non_qualifying_snapshot_records_history_without_alert(
    clean_db: AsyncEngine, session_factory: Factory
) -> None:
    listing = await _create_listing(session_factory)

    result = await _process(session_factory, _event(listing))

    assert result.duplicate is False
    assert result.alert_id is None
    assert result.triggered_rules == ()
    assert await _count(session_factory, PriceSnapshot) == 1
    assert await _count(session_factory, PriceAlert) == 0


async def test_new_historical_low_alert_is_flagged(
    clean_db: AsyncEngine, session_factory: Factory
) -> None:
    listing = await _create_listing(session_factory)
    await _process(session_factory, _event(listing, 0))

    result = await _process(
        session_factory, _event(listing, 1, final_price_cents=19990, discount_percent=20)
    )

    assert result.triggered_rules == ("all_time_low",)
    async with session_factory() as session:
        alert = (await session.scalars(select(PriceAlert))).one()
    assert alert.is_historical_low is True


async def test_price_rise_resets_suppression_and_next_drop_re_alerts(
    clean_db: AsyncEngine, session_factory: Factory
) -> None:
    listing = await _create_listing(session_factory)
    sale = {"final_price_cents": 12495, "discount_percent": 50}

    first = await _process(session_factory, _event(listing, 0, **sale))
    repeat = await _process(session_factory, _event(listing, 1, **sale))
    assert first.alert_id is not None
    assert repeat.alert_id is None
    assert (await _listing_state(session_factory, listing.id)).last_alerted_price_cents == 12495

    ended = await _process(session_factory, _event(listing, 2))
    assert ended.alert_id is None
    assert (await _listing_state(session_factory, listing.id)).last_alerted_price_cents is None

    again = await _process(session_factory, _event(listing, 3, **sale))
    assert again.alert_id is not None
    assert await _count(session_factory, PriceAlert) == 2
    assert await _count(session_factory, PriceSnapshot) == 4


# --------------------------------------------------------------------------- isolation & sentinels


async def test_currency_isolation_between_brl_and_usd_listings(
    clean_db: AsyncEngine, session_factory: Factory
) -> None:
    brl = await _create_listing(session_factory, currency="BRL")
    async with session_factory() as session:
        game = await session.get(TrackedGame, brl.game_id)
    assert game is not None
    usd = await _create_listing(session_factory, currency="USD", game=game)

    # BRL history is numerically far lower than anything in USD.
    await _process(
        session_factory,
        _event(brl, 0, base_price_cents=1000, final_price_cents=1000, discount_percent=0),
    )
    await _process(
        session_factory,
        _event(usd, 0, base_price_cents=5999, final_price_cents=5999, discount_percent=0),
    )

    result = await _process(
        session_factory,
        _event(usd, 1, base_price_cents=5999, final_price_cents=4999, discount_percent=17),
    )

    assert result.triggered_rules == ("all_time_low",)


@pytest.mark.parametrize("availability", ["unavailable", "delisted"])
async def test_unavailable_snapshot_is_recorded_without_touching_lows_or_suppression(
    clean_db: AsyncEngine, session_factory: Factory, availability: str
) -> None:
    listing = await _create_listing(session_factory)
    await _process(session_factory, _event(listing, 0))
    alerted = await _process(
        session_factory, _event(listing, 1, final_price_cents=12495, discount_percent=50)
    )
    assert alerted.alert_id is not None

    gone = await _process(
        session_factory,
        _event(
            listing,
            2,
            availability=availability,
            base_price_cents=0,
            final_price_cents=0,
            discount_percent=0,
        ),
    )

    assert gone.duplicate is False
    assert gone.alert_id is None
    state = await _listing_state(session_factory, listing.id)
    assert state.last_availability == availability
    assert state.last_alerted_price_cents == 12495

    # The 0-cent sentinel must not count as a historical low: 11990 is a new low.
    back = await _process(
        session_factory, _event(listing, 3, final_price_cents=11990, discount_percent=52)
    )
    assert back.triggered_rules == ("all_time_low", "major_discount_drop")
    assert back.alert_id is not None
    assert (await _listing_state(session_factory, listing.id)).last_availability == "available"


# --------------------------------------------------------------------------- row locking


async def test_listing_row_lock_serializes_concurrent_snapshots(
    clean_db: AsyncEngine, session_factory: Factory
) -> None:
    listing = await _create_listing(session_factory)
    sale = {"final_price_cents": 12495, "discount_percent": 50}

    async with session_factory() as first_session:
        await first_session.begin()
        first = await process_price_event(
            first_session, _event(listing, 0, **sale), major_discount_threshold=THRESHOLD
        )
        assert first.alert_id is not None

        second_task = asyncio.create_task(_process(session_factory, _event(listing, 1, **sale)))
        await asyncio.sleep(0.5)
        assert not second_task.done(), "second snapshot must wait on SELECT ... FOR UPDATE"

        await first_session.commit()

    second = await asyncio.wait_for(second_task, timeout=10)
    # Serialized: the second transaction sees last_alerted_price_cents=12495 and is suppressed.
    assert second.alert_id is None
    assert await _count(session_factory, PriceAlert) == 1
