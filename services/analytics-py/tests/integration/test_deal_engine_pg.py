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
    DealEngineError,
    FutureCollectedAtError,
    IngestionResult,
    ListingIdentityMismatchError,
    UnknownListingError,
    process_price_event,
)
from spawnops_analytics.services.queries import list_alerts, list_pending_alerts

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
    status: str = "active",
    last_alerted_price_cents: int | None = None,
    game_is_active: bool = True,
) -> StorefrontListing:
    async with factory() as session, session.begin():
        if game is None:
            game = TrackedGame(title="Elden Ring", is_active=game_is_active)
            session.add(game)
            await session.flush()
        listing = StorefrontListing(
            game_id=game.id,
            storefront="steam",
            external_id="1245620",
            store_url="https://store.steampowered.com/app/1245620/",
            currency=currency,
            target_price_cents=target_price_cents,
            status=status,
            last_alerted_price_cents=last_alerted_price_cents,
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


@pytest.mark.parametrize(
    ("field", "value"),
    [("storefront", "gog"), ("external_id", "999999")],
)
async def test_storefront_or_external_id_mismatch_is_rejected_without_writes(
    clean_db: AsyncEngine, session_factory: Factory, field: str, value: str
) -> None:
    listing = await _create_listing(session_factory)

    with pytest.raises(ListingIdentityMismatchError) as exc_info:
        await _process(session_factory, _event(listing, 0, **{field: value}))

    assert exc_info.value.field == field
    assert isinstance(exc_info.value, DealEngineError)
    assert await _count(session_factory, PriceSnapshot) == 0
    assert (await _listing_state(session_factory, listing.id)).last_availability is None


def test_currency_mismatch_is_a_listing_identity_mismatch() -> None:
    assert issubclass(CurrencyMismatchError, ListingIdentityMismatchError)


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


async def test_tie_of_prior_low_after_higher_price_flags_alert_as_historical_low(
    clean_db: AsyncEngine, session_factory: Factory
) -> None:
    """data-model.md §4.D invariant 3: the flag matches /deals; all_time_low stays strict."""
    listing = await _create_listing(session_factory)
    sale = {"final_price_cents": 12495, "discount_percent": 50}
    await _process(session_factory, _event(listing, 0))
    await _process(session_factory, _event(listing, 1, **sale))
    await _process(session_factory, _event(listing, 2))  # sale ended
    tie = await _process(session_factory, _event(listing, 3, **sale))

    assert tie.triggered_rules == ("major_discount_drop",)
    async with session_factory() as session:
        alert = await session.get(PriceAlert, tie.alert_id)
    assert alert is not None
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


# --------------------------------------------------------------------------- CR-001 out-of-order


async def test_out_of_order_event_is_recorded_without_state_change_or_alert(
    clean_db: AsyncEngine, session_factory: Factory
) -> None:
    listing = await _create_listing(session_factory)
    await _process(session_factory, _event(listing, 0))
    alerted = await _process(
        session_factory, _event(listing, 10, final_price_cents=12495, discount_percent=50)
    )
    assert alerted.alert_id is not None

    # Older full-price snapshot (e.g. Pub/Sub backlog): would reset suppression if applied.
    stale = await _process(session_factory, _event(listing, 5))

    assert stale.duplicate is False
    assert stale.stale is True
    assert stale.snapshot_id is not None
    assert stale.alert_id is None
    assert stale.triggered_rules == ()
    assert await _count(session_factory, PriceSnapshot) == 3
    state = await _listing_state(session_factory, listing.id)
    assert state.last_alerted_price_cents == 12495
    assert state.last_availability == "available"


async def test_out_of_order_lower_price_never_alerts(
    clean_db: AsyncEngine, session_factory: Factory
) -> None:
    listing = await _create_listing(session_factory, target_price_cents=15000)
    await _process(session_factory, _event(listing, 10))

    stale = await _process(
        session_factory, _event(listing, 5, final_price_cents=0, discount_percent=100)
    )

    assert stale.stale is True
    assert stale.alert_id is None
    assert await _count(session_factory, PriceAlert) == 0
    assert await _count(session_factory, AlertDelivery) == 0
    assert (await _listing_state(session_factory, listing.id)).last_alerted_price_cents is None


async def test_out_of_order_unavailable_event_keeps_last_availability(
    clean_db: AsyncEngine, session_factory: Factory
) -> None:
    listing = await _create_listing(session_factory)
    await _process(session_factory, _event(listing, 10))

    stale = await _process(
        session_factory,
        _event(
            listing,
            5,
            availability="delisted",
            base_price_cents=0,
            final_price_cents=0,
            discount_percent=0,
        ),
    )

    assert stale.stale is True
    assert (await _listing_state(session_factory, listing.id)).last_availability == "available"


async def test_event_with_same_collected_at_as_prior_max_is_not_stale(
    clean_db: AsyncEngine, session_factory: Factory
) -> None:
    listing = await _create_listing(session_factory)
    await _process(session_factory, _event(listing, 10))

    same_time = await _process(
        session_factory, _event(listing, 10, final_price_cents=12495, discount_percent=50)
    )

    assert same_time.stale is False
    assert same_time.alert_id is not None


async def test_duplicate_of_stale_event_is_still_absorbed(
    clean_db: AsyncEngine, session_factory: Factory
) -> None:
    listing = await _create_listing(session_factory)
    await _process(session_factory, _event(listing, 10))
    stale_event = _event(listing, 5)

    first = await _process(session_factory, stale_event)
    again = await _process(session_factory, stale_event)

    assert (first.stale, first.duplicate) == (True, False)
    assert again.duplicate is True
    assert await _count(session_factory, PriceSnapshot) == 2


# --------------------------------------------------------------------------- CR-001 paused/inactive


@pytest.mark.parametrize("last_alerted", [None, 15000])
async def test_paused_listing_records_snapshot_and_availability_without_alert(
    clean_db: AsyncEngine, session_factory: Factory, last_alerted: int | None
) -> None:
    listing = await _create_listing(
        session_factory,
        status="paused",
        target_price_cents=20000,
        last_alerted_price_cents=last_alerted,
    )

    result = await _process(
        session_factory, _event(listing, 0, final_price_cents=0, discount_percent=100)
    )

    assert result.duplicate is False
    assert result.stale is False
    assert result.monitoring_paused is True
    assert result.snapshot_id is not None
    assert result.alert_id is None
    assert result.triggered_rules == ()
    assert await _count(session_factory, PriceSnapshot) == 1
    assert await _count(session_factory, PriceAlert) == 0
    state = await _listing_state(session_factory, listing.id)
    assert state.last_availability == "available"
    assert state.last_alerted_price_cents == last_alerted


async def test_inactive_game_records_snapshot_and_availability_without_alert(
    clean_db: AsyncEngine, session_factory: Factory
) -> None:
    listing = await _create_listing(
        session_factory, game_is_active=False, last_alerted_price_cents=15000
    )

    result = await _process(
        session_factory,
        _event(
            listing,
            0,
            availability="unavailable",
            base_price_cents=0,
            final_price_cents=0,
            discount_percent=0,
        ),
    )

    assert result.monitoring_paused is True
    assert result.alert_id is None
    assert await _count(session_factory, PriceSnapshot) == 1
    state = await _listing_state(session_factory, listing.id)
    assert state.last_availability == "unavailable"
    assert state.last_alerted_price_cents == 15000


async def test_resumed_listing_alerts_again(
    clean_db: AsyncEngine, session_factory: Factory
) -> None:
    listing = await _create_listing(session_factory, status="paused")
    sale = {"final_price_cents": 12495, "discount_percent": 50}
    paused = await _process(session_factory, _event(listing, 0, **sale))
    assert paused.alert_id is None

    async with session_factory() as session, session.begin():
        row = await session.get(StorefrontListing, listing.id)
        assert row is not None
        row.status = "active"

    resumed = await _process(session_factory, _event(listing, 1, **sale))
    assert resumed.monitoring_paused is False
    assert resumed.alert_id is not None


# --------------------------------------------------------------------------- future collected_at


async def test_future_collected_at_is_rejected_without_writes(
    clean_db: AsyncEngine, session_factory: Factory
) -> None:
    listing = await _create_listing(session_factory)
    now = BASE_TIME
    event = _event(listing, collected_at=(now + timedelta(seconds=301)).isoformat())

    with pytest.raises(FutureCollectedAtError) as excinfo:
        async with session_factory() as session, session.begin():
            await process_price_event(
                session, event, major_discount_threshold=THRESHOLD, clock=lambda: now
            )

    assert isinstance(excinfo.value, DealEngineError)
    assert await _count(session_factory, PriceSnapshot) == 0


async def test_collected_at_within_clock_skew_tolerance_is_recorded(
    clean_db: AsyncEngine, session_factory: Factory
) -> None:
    listing = await _create_listing(session_factory)
    now = BASE_TIME
    event = _event(listing, collected_at=(now + timedelta(seconds=300)).isoformat())

    async with session_factory() as session, session.begin():
        result = await process_price_event(
            session, event, major_discount_threshold=THRESHOLD, clock=lambda: now
        )

    assert result.snapshot_id is not None
    assert await _count(session_factory, PriceSnapshot) == 1


# --------------------------------------------------------------------------- Phase 2 (T025)
# Same-currency 24-hour cross-store context frozen on the alert (FR-011, research.md R-005).

COMPETITOR_URLS = {
    "steam": "https://store.steampowered.com/app/{}",
    "gog": "https://www.gog.com/en/game/{}",
    "epic": "https://store.epicgames.com/p/{}",
}


async def _add_listing(
    factory: Factory,
    game_id: uuid.UUID,
    storefront: str,
    external_id: str,
    currency: str,
    *,
    status: str = "active",
) -> StorefrontListing:
    async with factory() as session, session.begin():
        listing = StorefrontListing(
            game_id=game_id,
            storefront=storefront,
            external_id=external_id,
            store_url=COMPETITOR_URLS[storefront].format(external_id),
            currency=currency,
            status=status,
        )
        session.add(listing)
    return listing


async def _snapshot(
    factory: Factory,
    listing: StorefrontListing,
    *,
    at: datetime,
    final: int,
    availability: str = "available",
) -> None:
    price = final if availability == "available" else 0
    result = await _process(
        factory,
        _event(
            listing,
            storefront=listing.storefront,
            base_price_cents=price,
            final_price_cents=price,
            discount_percent=0,
            availability=availability,
            collected_at=at.isoformat(),
        ),
    )
    assert result.alert_id is None  # competitor seeding never alerts on its own


async def _alerting_setup(factory: Factory) -> StorefrontListing:
    """Steam BRL listing whose BASE_TIME snapshot at 7990 reaches its 8000 target."""
    return await _create_listing(factory, currency="BRL", target_price_cents=8000)


async def _alert_on_steam(factory: Factory, steam: StorefrontListing) -> PriceAlert:
    result = await _process(
        factory,
        _event(steam, base_price_cents=7990, final_price_cents=7990, discount_percent=0),
    )
    assert result.alert_id is not None
    async with factory() as session:
        alert = await session.get(PriceAlert, result.alert_id)
        assert alert is not None
        return alert


async def test_alert_freezes_cheapest_same_currency_competitor(
    clean_db: AsyncEngine, session_factory: Factory
) -> None:
    steam = await _alerting_setup(session_factory)
    gog = await _add_listing(session_factory, steam.game_id, "gog", "1207658691", "BRL")
    epic = await _add_listing(session_factory, steam.game_id, "epic", "elden-ring", "BRL")
    gog_usd = await _add_listing(session_factory, steam.game_id, "gog", "1234567", "USD")
    await _snapshot(session_factory, gog, at=BASE_TIME - timedelta(hours=2), final=6990)
    await _snapshot(session_factory, epic, at=BASE_TIME - timedelta(hours=1), final=7490)
    # Cheaper in absolute digits but in another currency: never compared.
    await _snapshot(session_factory, gog_usd, at=BASE_TIME - timedelta(hours=1), final=1500)

    alert = await _alert_on_steam(session_factory, steam)

    assert alert.cross_store_context == {
        "is_best_tracked_price": False,
        "cheapest_competing_storefront": "gog",
        "cheapest_competing_price_cents": 6990,
        "cheapest_competing_store_url": "https://www.gog.com/en/game/1207658691",
        "cheapest_competing_collected_at": "2026-11-23T10:00:00Z",
    }


async def test_alert_is_best_tracked_price_when_competitors_cost_more(
    clean_db: AsyncEngine, session_factory: Factory
) -> None:
    steam = await _alerting_setup(session_factory)
    epic = await _add_listing(session_factory, steam.game_id, "epic", "elden-ring", "BRL")
    await _snapshot(session_factory, epic, at=BASE_TIME - timedelta(minutes=10), final=8990)

    alert = await _alert_on_steam(session_factory, steam)

    assert alert.cross_store_context is not None
    assert alert.cross_store_context["is_best_tracked_price"] is True
    assert alert.cross_store_context["cheapest_competing_storefront"] == "epic"
    assert alert.cross_store_context["cheapest_competing_price_cents"] == 8990


async def test_competitor_exactly_24_hours_old_is_included(
    clean_db: AsyncEngine, session_factory: Factory
) -> None:
    steam = await _alerting_setup(session_factory)
    epic = await _add_listing(session_factory, steam.game_id, "epic", "elden-ring", "BRL")
    await _snapshot(session_factory, epic, at=BASE_TIME - timedelta(hours=24), final=6990)

    alert = await _alert_on_steam(session_factory, steam)

    assert alert.cross_store_context is not None
    assert alert.cross_store_context["cheapest_competing_collected_at"] == "2026-11-22T12:00:00Z"


async def _stale(factory: Factory, steam: StorefrontListing) -> None:
    epic = await _add_listing(factory, steam.game_id, "epic", "elden-ring", "BRL")
    await _snapshot(factory, epic, at=BASE_TIME - timedelta(hours=24, seconds=1), final=6990)


async def _paused(factory: Factory, steam: StorefrontListing) -> None:
    epic = await _add_listing(factory, steam.game_id, "epic", "elden-ring", "BRL")
    await _snapshot(factory, epic, at=BASE_TIME - timedelta(hours=1), final=6990)
    async with factory() as session, session.begin():
        listing = await session.get(StorefrontListing, epic.id)
        assert listing is not None
        listing.status = "paused"


async def _now_unavailable(factory: Factory, steam: StorefrontListing) -> None:
    epic = await _add_listing(factory, steam.game_id, "epic", "elden-ring", "BRL")
    await _snapshot(factory, epic, at=BASE_TIME - timedelta(hours=3), final=6990)
    await _snapshot(
        factory, epic, at=BASE_TIME - timedelta(hours=1), final=0, availability="delisted"
    )


async def _cross_currency_only(factory: Factory, steam: StorefrontListing) -> None:
    gog = await _add_listing(factory, steam.game_id, "gog", "1234567", "USD")
    await _snapshot(factory, gog, at=BASE_TIME - timedelta(hours=1), final=1500)


async def _other_game(factory: Factory, steam: StorefrontListing) -> None:
    async with factory() as session, session.begin():
        game = TrackedGame(title="Hades", is_active=True)
        session.add(game)
    epic = await _add_listing(factory, game.id, "epic", "hades", "BRL")
    await _snapshot(factory, epic, at=BASE_TIME - timedelta(hours=1), final=990)


async def _no_snapshot(factory: Factory, steam: StorefrontListing) -> None:
    await _add_listing(factory, steam.game_id, "epic", "elden-ring", "BRL")


@pytest.mark.parametrize(
    "seed",
    [_stale, _paused, _now_unavailable, _cross_currency_only, _other_game, _no_snapshot],
    ids=["stale-24h", "paused", "latest-unavailable", "cross-currency", "other-game", "no-data"],
)
async def test_unqualified_competitors_yield_null_context(
    clean_db: AsyncEngine, session_factory: Factory, seed: Any
) -> None:
    steam = await _alerting_setup(session_factory)
    await seed(session_factory, steam)

    alert = await _alert_on_steam(session_factory, steam)

    assert alert.cross_store_context is None


async def test_cross_store_context_is_immutable_after_creation(
    clean_db: AsyncEngine, session_factory: Factory
) -> None:
    steam = await _alerting_setup(session_factory)
    epic = await _add_listing(session_factory, steam.game_id, "epic", "elden-ring", "BRL")
    await _snapshot(session_factory, epic, at=BASE_TIME - timedelta(hours=1), final=7490)
    alert = await _alert_on_steam(session_factory, steam)
    frozen = alert.cross_store_context

    # A cheaper competitor seen after the alert never rewrites the frozen context.
    gog = await _add_listing(session_factory, steam.game_id, "gog", "1207658691", "BRL")
    await _snapshot(session_factory, gog, at=BASE_TIME + timedelta(minutes=5), final=4990)

    async with session_factory() as session:
        reloaded = await session.get(PriceAlert, alert.id)
        assert reloaded is not None
        assert reloaded.cross_store_context == frozen


async def test_alert_queries_serialize_cross_store_context(
    clean_db: AsyncEngine, session_factory: Factory
) -> None:
    steam = await _alerting_setup(session_factory)
    gog = await _add_listing(session_factory, steam.game_id, "gog", "1207658691", "BRL")
    await _snapshot(session_factory, gog, at=BASE_TIME - timedelta(hours=2), final=6990)
    await _alert_on_steam(session_factory, steam)

    async with session_factory() as session:
        recent = await list_alerts(session, limit=10)
        pending = await list_pending_alerts(session, limit=10)

    for alerts in (recent, pending):
        assert len(alerts) == 1
        context = alerts[0].cross_store_context
        assert context is not None
        assert context.cheapest_competing_storefront == "gog"
        assert context.cheapest_competing_price_cents == 6990
        assert context.is_best_tracked_price is False
        assert context.cheapest_competing_collected_at == BASE_TIME - timedelta(hours=2)
        dumped = alerts[0].model_dump(mode="json")["cross_store_context"]
        assert dumped["cheapest_competing_store_url"] == ("https://www.gog.com/en/game/1207658691")


async def test_alert_queries_serialize_null_cross_store_context(
    clean_db: AsyncEngine, session_factory: Factory
) -> None:
    steam = await _alerting_setup(session_factory)
    await _alert_on_steam(session_factory, steam)

    async with session_factory() as session:
        (alert,) = await list_alerts(session, limit=10)

    assert alert.cross_store_context is None
    assert alert.model_dump(mode="json")["cross_store_context"] is None
