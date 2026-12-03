"""PostgreSQL 16 integration tests for GET /api/v1/prices/compare (T014, US1, FR-006 to FR-010).

collector-go is replaced by an in-process fake; everything else (FastAPI app, 20-minute
``price_search_cache``, rate limiter, watchlist/historical-low enrichment) is real.
"""

from __future__ import annotations

import uuid
from collections.abc import AsyncIterator, Callable
from datetime import UTC, datetime, timedelta
from typing import Any

import httpx
import pytest
import pytest_asyncio
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, async_sessionmaker

from spawnops_analytics.db.models import (
    PriceSearchCache,
    PriceSnapshot,
    StorefrontListing,
    TrackedGame,
)
from spawnops_analytics.schemas.compare import CollectorSearchResult
from spawnops_analytics.services.collector_client import CollectorSearchError

pytestmark = pytest.mark.integration

Factory = async_sessionmaker[AsyncSession]

STORE_URLS = {
    "steam": "https://store.steampowered.com/app/",
    "gog": "https://www.gog.com/en/game/",
    "epic": "https://store.epicgames.com/p/",
}


def offer(
    storefront: str, external_id: str, currency: str, final: int, base: int | None = None
) -> dict[str, Any]:
    base = final if base is None else base
    return {
        "storefront": storefront,
        "external_id": external_id,
        "title": f"Hades ({storefront})",
        "currency": currency,
        "base_price_cents": base,
        "final_price_cents": final,
        "discount_percent": (base - final) * 100 // base if base else 0,
        "store_url": STORE_URLS[storefront] + external_id,
    }


def status(storefront: str, currency: str, code: str = "ok", count: int = 0) -> dict[str, Any]:
    return {
        "storefront": storefront,
        "currency": currency,
        "status": code,
        "offer_count": count,
        "latency_ms": 100,
        "error": None if code in {"ok", "skipped"} else "storefront search timed out",
    }


def full_search() -> dict[str, Any]:
    """All storefronts healthy: 3 BRL offers and 2 USD offers (unsorted on purpose)."""
    return {
        "trace_id": "t",
        "query": "hades",
        "partial_failure": False,
        "offers_by_currency": {
            "BRL": [
                offer("steam", "1145360", "BRL", 8500, 7399 * 2),
                offer("gog", "1207658691", "BRL", 6990),
                offer("epic", "hades", "BRL", 7399),
            ],
            "USD": [
                offer("gog", "1207658691", "USD", 2499),
                offer("steam", "1145360", "USD", 1249, 2499),
            ],
        },
        "storefront_statuses": [
            status("steam", "BRL", count=1),
            status("steam", "USD", count=1),
            status("gog", "BRL", count=1),
            status("gog", "USD", count=1),
            status("epic", "BRL", count=1),
            status("epic", "USD"),
        ],
        "duration_ms": 900,
    }


def partial_search() -> dict[str, Any]:
    body = full_search()
    body["partial_failure"] = True
    body["offers_by_currency"]["BRL"] = body["offers_by_currency"]["BRL"][:2]
    body["storefront_statuses"][4] = status("epic", "BRL", "timeout")
    return body


class FakeCollector:
    """Records searches and replays scripted collector-go responses."""

    def __init__(self, body: dict[str, Any] | None = None) -> None:
        self.body = body or full_search()
        self.error: Exception | None = None
        self.calls: list[tuple[str, str | None, str | None]] = []

    async def search(
        self, query: str, currency: str | None, *, trace_id: str | None
    ) -> CollectorSearchResult:
        self.calls.append((query, currency, trace_id))
        if self.error is not None:
            raise self.error
        body = dict(self.body)
        if currency is not None:
            body["offers_by_currency"] = {
                key: value for key, value in body["offers_by_currency"].items() if key == currency
            }
            body["storefront_statuses"] = [
                s for s in body["storefront_statuses"] if s["currency"] == currency
            ]
        return CollectorSearchResult.model_validate(body)


AppFactory = Callable[..., httpx.AsyncClient]


@pytest_asyncio.fixture(loop_scope="session")
async def compare_client(
    clean_db: AsyncEngine,
    session_factory: Factory,
    make_settings: Callable[..., Any],
) -> AsyncIterator[Callable[..., httpx.AsyncClient]]:
    from spawnops_analytics.main import create_app  # noqa: PLC0415

    clients: list[httpx.AsyncClient] = []

    def factory(collector: FakeCollector | None, **settings: Any) -> httpx.AsyncClient:
        app = create_app(
            make_settings(**settings), session_factory=session_factory, collector_client=collector
        )
        client = httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="http://testserver"
        )
        clients.append(client)
        return client

    yield factory
    for client in clients:
        await client.aclose()


async def seed_listing(
    factory: Factory,
    *,
    storefront: str,
    external_id: str,
    currency: str,
    status_: str = "active",
    game_active: bool = True,
    snapshots: tuple[tuple[int, str], ...] = (),
) -> uuid.UUID:
    async with factory() as session, session.begin():
        game = TrackedGame(title="Hades", is_active=game_active)
        session.add(game)
        await session.flush()
        listing = StorefrontListing(
            game_id=game.id,
            storefront=storefront,
            external_id=external_id,
            store_url=STORE_URLS[storefront] + external_id,
            currency=currency,
            status=status_,
        )
        session.add(listing)
        await session.flush()
        collected = datetime(2026, 11, 1, tzinfo=UTC)
        for index, (final, availability) in enumerate(snapshots):
            session.add(
                PriceSnapshot(
                    event_id=uuid.uuid4(),
                    listing_id=listing.id,
                    base_price_cents=max(final, 20000),
                    final_price_cents=final,
                    discount_percent=0,
                    currency=currency,
                    availability=availability,
                    store_url=listing.store_url,
                    collected_at=collected + timedelta(hours=index),
                )
            )
        return listing.id


async def cache_rows(factory: Factory) -> list[PriceSearchCache]:
    async with factory() as session:
        return list((await session.scalars(select(PriceSearchCache))).all())


def flags(body: dict[str, Any], currency: str) -> dict[str, tuple[bool, bool, int | None]]:
    return {
        f"{o['storefront']}/{o['external_id']}": (
            o["is_tracked"],
            o["beats_historical_low"],
            o["historical_low_cents"],
        )
        for o in body["offers_by_currency"][currency]
    }


# --------------------------------------------------------------------------- cache miss / hit


async def test_cache_miss_queries_collector_and_returns_ranked_currency_groups(
    compare_client: AppFactory, session_factory: Factory
) -> None:
    collector = FakeCollector()
    client = compare_client(collector)

    response = await client.get(
        "/api/v1/prices/compare",
        params={"q": "  Hades  "},
        headers={"X-Cloud-Trace-Context": "0123456789abcdef0123456789abcdef/7;o=1"},
    )

    assert response.status_code == 200, response.text
    body = response.json()
    assert body["query"] == "Hades"
    assert body["normalized_query"] == "hades"
    assert body["currency_filter"] is None
    assert body["cache_hit"] is False
    assert body["partial_failure"] is False
    assert body["error_message"] is None
    assert set(body["offers_by_currency"]) == {"BRL", "USD"}
    brl = [o["final_price_cents"] for o in body["offers_by_currency"]["BRL"]]
    usd = [o["final_price_cents"] for o in body["offers_by_currency"]["USD"]]
    assert brl == [6990, 7399, 8500]
    assert usd == [1249, 2499]
    for currency, offers in body["offers_by_currency"].items():
        assert all(o["currency"] == currency for o in offers)
        assert all(isinstance(o["final_price_cents"], int) for o in offers)
    assert len(body["storefront_statuses"]) == 6
    assert collector.calls == [("hades", None, "0123456789abcdef0123456789abcdef")]

    rows = await cache_rows(session_factory)
    assert len(rows) == 1
    row = rows[0]
    assert (row.normalized_query, row.currency_scope) == ("hades", "ALL")
    ttl = row.expires_at - row.created_at
    assert timedelta(seconds=1199) <= ttl <= timedelta(seconds=1201)
    stored = row.offers_by_currency["BRL"][0]
    assert "is_tracked" not in stored
    assert "beats_historical_low" not in stored


async def test_repeat_normalized_query_is_served_from_cache_without_collector(
    compare_client: AppFactory,
) -> None:
    collector = FakeCollector()
    client = compare_client(collector)
    first = await client.get("/api/v1/prices/compare", params={"q": "Hades"})
    second = await client.get("/api/v1/prices/compare", params={"q": "  HADES "})

    assert first.status_code == second.status_code == 200
    assert len(collector.calls) == 1
    assert second.json()["cache_hit"] is True
    assert second.json()["offers_by_currency"] == first.json()["offers_by_currency"]


async def test_offers_are_ranked_by_relevance_on_cache_miss_and_hit(
    compare_client: AppFactory,
) -> None:
    """data-model.md §4.C: a free unrelated add-on never outranks the searched game."""
    body = full_search()
    redmod = offer("gog", "2072035052", "BRL", 0)
    redmod["title"] = "REDmod"
    game = offer("steam", "1091500", "BRL", 19999)
    game["title"] = "Cyberpunk 2077"
    body["offers_by_currency"] = {"BRL": [redmod, game], "USD": []}
    collector = FakeCollector(body)
    client = compare_client(collector)

    miss = await client.get("/api/v1/prices/compare", params={"q": "Cyberpunk 2077"})
    hit = await client.get("/api/v1/prices/compare", params={"q": "  CYBERPUNK   2077 "})

    assert miss.json()["cache_hit"] is False
    assert hit.json()["cache_hit"] is True
    for response in (miss, hit):
        ranked = [o["external_id"] for o in response.json()["offers_by_currency"]["BRL"]]
        assert ranked == ["1091500", "2072035052"]


async def test_cache_is_keyed_by_currency_scope(compare_client: AppFactory) -> None:
    collector = FakeCollector()
    client = compare_client(collector)
    await client.get("/api/v1/prices/compare", params={"q": "hades"})
    filtered = await client.get("/api/v1/prices/compare", params={"q": "hades", "currency": "BRL"})
    again = await client.get("/api/v1/prices/compare", params={"q": "hades", "currency": "BRL"})

    assert [call[1] for call in collector.calls] == [None, "BRL"]
    body = filtered.json()
    assert body["currency_filter"] == "BRL"
    assert set(body["offers_by_currency"]) == {"BRL"}
    assert all(s["currency"] == "BRL" for s in body["storefront_statuses"])
    assert again.json()["cache_hit"] is True


async def test_partial_failure_is_returned_but_never_cached(
    compare_client: AppFactory, session_factory: Factory
) -> None:
    collector = FakeCollector(partial_search())
    client = compare_client(collector)

    first = await client.get("/api/v1/prices/compare", params={"q": "hades"})
    second = await client.get("/api/v1/prices/compare", params={"q": "hades"})

    assert first.status_code == 200
    body = first.json()
    assert body["partial_failure"] is True
    assert body["cache_hit"] is False
    assert "epic/BRL (timeout)" in body["error_message"]
    assert [o["storefront"] for o in body["offers_by_currency"]["BRL"]] == ["gog", "steam"]
    assert second.json()["cache_hit"] is False
    assert len(collector.calls) == 2
    assert await cache_rows(session_factory) == []


async def test_expired_entries_are_misses_and_pruned_on_write(
    compare_client: AppFactory, session_factory: Factory
) -> None:
    past = datetime.now(UTC) - timedelta(hours=1)
    async with session_factory() as session, session.begin():
        for query in ("hades", "stale other"):
            session.add(
                PriceSearchCache(
                    normalized_query=query,
                    currency_scope="ALL",
                    offers_by_currency={"BRL": [], "USD": []},
                    storefront_statuses=[status("steam", "BRL")],
                    created_at=past - timedelta(minutes=20),
                    expires_at=past,
                )
            )
    collector = FakeCollector()
    client = compare_client(collector)

    response = await client.get("/api/v1/prices/compare", params={"q": "hades"})

    assert response.json()["cache_hit"] is False
    assert len(collector.calls) == 1
    rows = await cache_rows(session_factory)
    assert [(r.normalized_query, r.expires_at > datetime.now(UTC)) for r in rows] == [
        ("hades", True)
    ]


async def test_cache_hit_survives_collector_outage(compare_client: AppFactory) -> None:
    collector = FakeCollector()
    client = compare_client(collector)
    await client.get("/api/v1/prices/compare", params={"q": "hades"})
    collector.error = CollectorSearchError("collector search unreachable")

    response = await client.get("/api/v1/prices/compare", params={"q": "hades"})

    assert response.status_code == 200
    assert response.json()["cache_hit"] is True


# --------------------------------------------------------------------------- enrichment


async def test_tracked_offers_are_flagged_against_the_historical_low(
    compare_client: AppFactory, session_factory: Factory
) -> None:
    # US1 acceptance scenario 4: tracked BRL listing with an all-time low of 10000 cents.
    await seed_listing(
        session_factory,
        storefront="steam",
        external_id="1145360",
        currency="BRL",
        snapshots=((12000, "available"), (10000, "available"), (5000, "unavailable")),
    )
    # Tracked, but its low equals the offer price: not strictly beaten.
    await seed_listing(
        session_factory,
        storefront="epic",
        external_id="hades",
        currency="BRL",
        snapshots=((7399, "available"),),
    )
    # Tracked with no available history: tracked, nothing to beat.
    await seed_listing(session_factory, storefront="gog", external_id="1207658691", currency="USD")
    client = compare_client(FakeCollector())

    body = (await client.get("/api/v1/prices/compare", params={"q": "hades"})).json()

    assert flags(body, "BRL") == {
        "steam/1145360": (True, True, 10000),
        # The USD GOG listing never marks the BRL GOG offer as tracked (currency isolation).
        "gog/1207658691": (False, False, None),
        "epic/hades": (True, False, 7399),
    }
    # Currency isolation: the BRL Steam listing never marks the USD Steam offer as tracked.
    assert flags(body, "USD") == {
        "steam/1145360": (False, False, None),
        "gog/1207658691": (True, False, None),
    }


async def test_paused_listings_and_inactive_games_are_not_tracked(
    compare_client: AppFactory, session_factory: Factory
) -> None:
    await seed_listing(
        session_factory,
        storefront="steam",
        external_id="1145360",
        currency="BRL",
        status_="paused",
        snapshots=((10000, "available"),),
    )
    await seed_listing(
        session_factory,
        storefront="gog",
        external_id="1207658691",
        currency="BRL",
        game_active=False,
        snapshots=((10000, "available"),),
    )
    client = compare_client(FakeCollector())

    body = (await client.get("/api/v1/prices/compare", params={"q": "hades"})).json()

    tracked = flags(body, "BRL")
    assert tracked["steam/1145360"] == (False, False, None)
    assert tracked["gog/1207658691"] == (False, False, None)


async def test_cache_hits_reflect_current_watchlist_state(
    compare_client: AppFactory, session_factory: Factory
) -> None:
    collector = FakeCollector()
    client = compare_client(collector)
    before = (await client.get("/api/v1/prices/compare", params={"q": "hades"})).json()
    await seed_listing(
        session_factory,
        storefront="gog",
        external_id="1207658691",
        currency="BRL",
        snapshots=((9000, "available"),),
    )

    after = (await client.get("/api/v1/prices/compare", params={"q": "hades"})).json()

    assert after["cache_hit"] is True
    assert len(collector.calls) == 1
    assert flags(before, "BRL")["gog/1207658691"] == (False, False, None)
    assert flags(after, "BRL")["gog/1207658691"] == (True, True, 9000)


# --------------------------------------------------------------------------- validation & errors


@pytest.mark.parametrize(
    "params",
    [
        {},
        {"q": ""},
        {"q": "   "},
        {"q": "x" * 121},
        {"q": "hades", "currency": "EUR"},
        {"q": "hades", "currency": "brl"},
    ],
)
async def test_invalid_queries_are_rejected_with_422(
    compare_client: AppFactory, params: dict[str, str]
) -> None:
    collector = FakeCollector()
    client = compare_client(collector)
    response = await client.get("/api/v1/prices/compare", params=params)
    assert response.status_code == 422
    assert collector.calls == []


async def test_collector_failure_on_cache_miss_is_502(compare_client: AppFactory) -> None:
    collector = FakeCollector()
    collector.error = CollectorSearchError("collector search timed out")
    client = compare_client(collector)
    response = await client.get("/api/v1/prices/compare", params={"q": "hades"})
    assert response.status_code == 502
    assert response.json() == {"detail": "Upstream collector search service unavailable"}


async def test_missing_collector_configuration_is_502(compare_client: AppFactory) -> None:
    client = compare_client(None, collector_search_url=None)
    response = await client.get("/api/v1/prices/compare", params={"q": "hades"})
    assert response.status_code == 502


# --------------------------------------------------------------------------- rate limiting


async def test_eleventh_request_within_a_minute_is_rate_limited(
    compare_client: AppFactory,
) -> None:
    collector = FakeCollector()
    client = compare_client(collector, compare_rate_limit_requests=10)
    for index in range(10):
        response = await client.get("/api/v1/prices/compare", params={"q": f"game {index}"})
        assert response.status_code == 200, response.text

    limited = await client.get("/api/v1/prices/compare", params={"q": "one more"})

    assert limited.status_code == 429
    retry_after = int(limited.headers["Retry-After"])
    assert 1 <= retry_after <= 60
    body = limited.json()
    assert body["detail"]
    assert body["retry_after_seconds"] == retry_after
    assert len(body["trace_id"]) == 32
    assert len(collector.calls) == 10


async def test_rate_limit_is_per_caller(compare_client: AppFactory) -> None:
    client = compare_client(FakeCollector(), compare_rate_limit_requests=1)
    first = await client.get(
        "/api/v1/prices/compare", params={"q": "hades"}, headers={"X-Forwarded-For": "203.0.113.1"}
    )
    other = await client.get(
        "/api/v1/prices/compare", params={"q": "hades"}, headers={"X-Forwarded-For": "203.0.113.2"}
    )
    again = await client.get(
        "/api/v1/prices/compare", params={"q": "hades"}, headers={"X-Forwarded-For": "203.0.113.1"}
    )
    assert (first.status_code, other.status_code, again.status_code) == (200, 200, 429)


async def test_ipv6_callers_share_one_budget_per_64(compare_client: AppFactory) -> None:
    """R-004: rotating host bits inside one /64 must not mint a fresh rate-limit budget."""
    client = compare_client(FakeCollector(), compare_rate_limit_requests=1)

    async def compare_from(address: str) -> int:
        response = await client.get(
            "/api/v1/prices/compare", params={"q": "hades"}, headers={"X-Forwarded-For": address}
        )
        return response.status_code

    first = await compare_from("2001:db8:1:2::1")
    rotated = await compare_from("2001:db8:1:2::ffff")
    other_64 = await compare_from("2001:db8:1:3::1")
    assert (first, rotated, other_64) == (200, 429, 200)


async def test_rate_limit_is_enforced_before_validation_and_storage(
    compare_client: AppFactory, session_factory: Factory
) -> None:
    collector = FakeCollector()
    client = compare_client(collector, compare_rate_limit_requests=1)
    assert (await client.get("/api/v1/prices/compare", params={"q": ""})).status_code == 422
    limited = await client.get("/api/v1/prices/compare", params={"q": "hades"})
    assert limited.status_code == 429
    assert collector.calls == []
    assert await cache_rows(session_factory) == []


# --------------------------------------------------------------------------- review hardening


@pytest.mark.parametrize("q", ["\x00abc", "İ" * 120])
async def test_queries_that_cannot_be_stored_or_searched_are_422(
    compare_client: AppFactory, q: str
) -> None:
    # NUL cannot be stored in PostgreSQL text; "İ".lower() doubles in length past 120 chars.
    collector = FakeCollector()
    client = compare_client(collector)
    response = await client.get("/api/v1/prices/compare", params={"q": q})
    assert response.status_code == 422
    assert collector.calls == []


async def test_cache_write_failure_still_returns_the_live_result(
    compare_client: AppFactory, monkeypatch: pytest.MonkeyPatch
) -> None:
    from sqlalchemy.exc import OperationalError  # noqa: PLC0415

    from spawnops_analytics.services import compare_service  # noqa: PLC0415

    async def failing_write(*_args: object, **_kwargs: object) -> None:
        raise OperationalError("INSERT", {}, Exception("connection reset"))

    monkeypatch.setattr(compare_service, "_write_cache", failing_write)
    client = compare_client(FakeCollector())

    response = await client.get("/api/v1/prices/compare", params={"q": "hades"})

    assert response.status_code == 200
    assert response.json()["cache_hit"] is False
    assert len(response.json()["offers_by_currency"]["BRL"]) == 3
