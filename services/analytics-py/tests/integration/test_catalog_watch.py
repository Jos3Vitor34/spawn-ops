"""PostgreSQL 16 integration tests for ``POST /api/v1/catalog/watch`` (T030, US3, FR-014).

``/watch`` idempotently registers or reactivates a storefront listing. ``store_url`` and the game
title come from an explicit override, then from the newest non-expired ``price_search_cache`` row
holding the exact ``(storefront, external_id, currency)`` offer, and finally from the canonical
allowlisted URL template and ``<storefront>:<external_id>``. Every successful call re-exports the
catalog manifest (R-001).
"""

from __future__ import annotations

import asyncio
import json
import uuid
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import httpx
import pytest
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from spawnops_analytics.db.models import PriceSearchCache, StorefrontListing, TrackedGame

pytestmark = pytest.mark.integration

Factory = async_sessionmaker[AsyncSession]
WATCH = "/api/v1/catalog/watch"


def _watch(**overrides: Any) -> dict[str, Any]:
    return {
        "storefront": "nuuvem",
        "external_id": "cyberpunk-2077",
        "currency": "BRL",
        "target_price_cents": 7500,
        **overrides,
    }


def _offer(
    storefront: str, external_id: str, title: str, store_url: str, currency: str = "BRL"
) -> dict[str, Any]:
    return {
        "storefront": storefront,
        "external_id": external_id,
        "title": title,
        "currency": currency,
        "base_price_cents": 19990,
        "final_price_cents": 9995,
        "discount_percent": 50,
        "store_url": store_url,
    }


async def _cache(
    factory: Factory,
    query: str,
    offers_by_currency: dict[str, list[dict[str, Any]]],
    *,
    age: timedelta = timedelta(minutes=1),
    ttl: timedelta = timedelta(minutes=20),
    scope: str = "ALL",
) -> None:
    created = datetime.now(UTC) - age
    async with factory() as session, session.begin():
        session.add(
            PriceSearchCache(
                normalized_query=query,
                currency_scope=scope,
                offers_by_currency=offers_by_currency,
                storefront_statuses=[],
                created_at=created,
                expires_at=created + ttl,
            )
        )


async def _count(factory: Factory, model: type[Any]) -> int:
    async with factory() as session:
        return int(await session.scalar(select(func.count()).select_from(model)) or 0)


def _manifest_exists(path: Path) -> bool:
    return path.exists()


def _remove(path: Path) -> None:
    path.unlink()


def _manifest_ids(path: Path) -> set[str]:
    document = json.loads(path.read_text("utf-8"))
    return {item["listing_id"] for item in document["listings"]}


async def _post(
    client: httpx.AsyncClient, headers: dict[str, str], **overrides: Any
) -> httpx.Response:
    return await client.post(WATCH, json=_watch(**overrides), headers=headers)


# --------------------------------------------------------------------------- auth & validation


@pytest.mark.parametrize(
    "headers",
    [{}, {"Authorization": "Bearer wrong-token"}, {"Authorization": "Basic abc"}],
    ids=["missing", "wrong-token", "wrong-scheme"],
)
async def test_watch_requires_operator_token(
    api_client: httpx.AsyncClient,
    session_factory: Factory,
    manifest_path: Path,
    headers: dict[str, str],
) -> None:
    response = await api_client.post(WATCH, json=_watch(), headers=headers)

    assert response.status_code == 401
    assert await _count(session_factory, StorefrontListing) == 0
    assert not _manifest_exists(manifest_path)


@pytest.mark.parametrize(
    "overrides",
    [
        {"storefront": "itch"},
        {"currency": "EUR"},
        {"currency": "brl"},
        {"target_price_cents": -1},
        {"target_price_cents": 74.99},
        {"target_price_cents": "7500"},
        {"target_price_cents": None},
        {"external_id": ""},
        {"storefront": "steam", "external_id": "abc"},
        {"storefront": "steam", "external_id": "0123"},
        {"storefront": "gog", "external_id": "cyberpunk"},
        {"storefront": "epic", "external_id": "Cyberpunk-2077"},
        {"storefront": "nuuvem", "external_id": "../admin"},
        {"currency": "USD"},  # Nuuvem prices in BRL only
        {"store_url": "http://www.nuuvem.com/br-pt/item/cyberpunk-2077"},
        {"store_url": "https://www.nuuvem.com.evil.example/br-pt/item/cyberpunk-2077"},
        {"store_url": "https://store.steampowered.com/app/1091500"},
        {"store_url": "https://user:pass@www.nuuvem.com/br-pt/item/cyberpunk-2077"},
        {"title": ""},
        {"unexpected": True},
    ],
)
async def test_watch_rejects_invalid_payloads(
    api_client: httpx.AsyncClient,
    operator_headers: dict[str, str],
    session_factory: Factory,
    overrides: dict[str, Any],
) -> None:
    response = await _post(api_client, operator_headers, **overrides)

    assert response.status_code == 422, response.text
    assert await _count(session_factory, StorefrontListing) == 0


async def test_watch_rejects_missing_target_price(
    api_client: httpx.AsyncClient, operator_headers: dict[str, str]
) -> None:
    body = _watch()
    del body["target_price_cents"]

    response = await api_client.post(WATCH, json=body, headers=operator_headers)

    assert response.status_code == 422


# --------------------------------------------------------------------------- create


async def test_watch_creates_listing_with_canonical_fallbacks(
    api_client: httpx.AsyncClient,
    operator_headers: dict[str, str],
    session_factory: Factory,
    manifest_path: Path,
) -> None:
    response = await _post(api_client, operator_headers)

    assert response.status_code == 201, response.text
    body = response.json()
    assert body["action"] == "created"
    assert body["game_title"] == "nuuvem:cyberpunk-2077"
    listing = body["listing"]
    assert listing["game_id"] == body["game_id"]
    assert listing["storefront"] == "nuuvem"
    assert listing["external_id"] == "cyberpunk-2077"
    assert listing["currency"] == "BRL"
    assert listing["store_url"] == "https://www.nuuvem.com/br-pt/item/cyberpunk-2077"
    assert listing["status"] == "active"
    assert listing["target_price_cents"] == 7500
    assert _manifest_ids(manifest_path) == {listing["id"]}


@pytest.mark.parametrize(
    "case",
    [
        ("steam", "1091500", "USD", "https://store.steampowered.com/app/1091500"),
        ("gog", "1423049311", "BRL", "https://www.gog.com/en/game/1423049311"),
        ("epic", "cyberpunk-2077", "USD", "https://store.epicgames.com/p/cyberpunk-2077"),
    ],
)
async def test_watch_canonical_url_templates(
    api_client: httpx.AsyncClient,
    operator_headers: dict[str, str],
    case: tuple[str, str, str, str],
) -> None:
    storefront, external_id, currency, url = case
    response = await _post(
        api_client,
        operator_headers,
        storefront=storefront,
        external_id=external_id,
        currency=currency,
    )

    assert response.status_code == 201, response.text
    assert response.json()["listing"]["store_url"] == url
    assert response.json()["game_title"] == f"{storefront}:{external_id}"


async def test_watch_resolves_title_and_url_from_newest_live_cache_row(
    api_client: httpx.AsyncClient, operator_headers: dict[str, str], session_factory: Factory
) -> None:
    cached_url = "https://www.nuuvem.com/br-pt/item/cyberpunk-2077-ultimate"
    await _cache(
        session_factory,
        "cyberpunk old",
        {"BRL": [_offer("nuuvem", "cyberpunk-2077", "Old Title", cached_url)]},
        age=timedelta(minutes=10),
    )
    await _cache(
        session_factory,
        "cyberpunk",
        {
            "BRL": [
                _offer(
                    "steam",
                    "1091500",
                    "Cyberpunk 2077 (Steam)",
                    "https://store.steampowered.com/app/1091500",
                ),
                _offer("nuuvem", "cyberpunk-2077", "Cyberpunk 2077", cached_url),
            ]
        },
        age=timedelta(minutes=2),
    )
    # Newer, but expired: ignored.
    await _cache(
        session_factory,
        "cyberpunk expired",
        {"BRL": [_offer("nuuvem", "cyberpunk-2077", "Expired Title", cached_url)]},
        age=timedelta(minutes=1),
        ttl=timedelta(seconds=30),
    )

    response = await _post(api_client, operator_headers)

    assert response.status_code == 201, response.text
    assert response.json()["game_title"] == "Cyberpunk 2077"
    assert response.json()["listing"]["store_url"] == cached_url


async def test_watch_cache_lookup_is_currency_isolated(
    api_client: httpx.AsyncClient, operator_headers: dict[str, str], session_factory: Factory
) -> None:
    await _cache(
        session_factory,
        "cyberpunk",
        {
            "USD": [
                _offer(
                    "epic",
                    "cyberpunk-2077",
                    "Cyberpunk 2077 USD",
                    "https://store.epicgames.com/p/cyberpunk-2077-usd",
                    currency="USD",
                )
            ]
        },
    )

    response = await _post(api_client, operator_headers, storefront="epic", currency="BRL")

    assert response.status_code == 201, response.text
    assert response.json()["game_title"] == "epic:cyberpunk-2077"
    assert response.json()["listing"]["store_url"] == "https://store.epicgames.com/p/cyberpunk-2077"


async def test_watch_ignores_non_allowlisted_cached_url(
    api_client: httpx.AsyncClient, operator_headers: dict[str, str], session_factory: Factory
) -> None:
    await _cache(
        session_factory,
        "cyberpunk",
        {"BRL": [_offer("nuuvem", "cyberpunk-2077", "Cyberpunk 2077", "https://evil.example/x")]},
    )

    response = await _post(api_client, operator_headers)

    assert response.status_code == 201, response.text
    assert response.json()["game_title"] == "Cyberpunk 2077"
    assert (
        response.json()["listing"]["store_url"]
        == "https://www.nuuvem.com/br-pt/item/cyberpunk-2077"
    )


async def test_watch_explicit_overrides_win_over_cache(
    api_client: httpx.AsyncClient, operator_headers: dict[str, str], session_factory: Factory
) -> None:
    await _cache(
        session_factory,
        "cyberpunk",
        {
            "BRL": [
                _offer("nuuvem", "cyberpunk-2077", "Cached", "https://www.nuuvem.com/br-pt/item/a")
            ]
        },
    )

    response = await _post(
        api_client,
        operator_headers,
        title="Cyberpunk 2077: Phantom Liberty",
        store_url="https://www.nuuvem.com/br-pt/item/cyberpunk-2077-phantom-liberty",
    )

    assert response.status_code == 201, response.text
    assert response.json()["game_title"] == "Cyberpunk 2077: Phantom Liberty"
    assert response.json()["listing"]["store_url"] == (
        "https://www.nuuvem.com/br-pt/item/cyberpunk-2077-phantom-liberty"
    )


async def test_watch_attaches_to_existing_game_with_same_title(
    api_client: httpx.AsyncClient, operator_headers: dict[str, str], session_factory: Factory
) -> None:
    created = await api_client.post(
        "/api/v1/games",
        json={
            "title": "Cyberpunk 2077",
            "listings": [
                {
                    "storefront": "steam",
                    "external_id": "1091500",
                    "store_url": "https://store.steampowered.com/app/1091500",
                    "currency": "BRL",
                }
            ],
        },
        headers=operator_headers,
    )
    assert created.status_code == 201, created.text

    response = await _post(api_client, operator_headers, title="cyberpunk 2077")

    assert response.status_code == 201, response.text
    assert response.json()["game_id"] == created.json()["id"]
    assert response.json()["game_title"] == "Cyberpunk 2077"
    assert await _count(session_factory, TrackedGame) == 1
    assert await _count(session_factory, StorefrontListing) == 2


# --------------------------------------------------------------------------- idempotent update


async def test_repeat_watch_updates_target_idempotently(
    api_client: httpx.AsyncClient,
    operator_headers: dict[str, str],
    session_factory: Factory,
    manifest_path: Path,
) -> None:
    first = await _post(api_client, operator_headers)
    _remove(manifest_path)

    second = await _post(api_client, operator_headers, target_price_cents=6500)

    assert second.status_code == 200, second.text
    body = second.json()
    assert body["action"] == "updated"
    assert body["listing"]["id"] == first.json()["listing"]["id"]
    assert body["listing"]["target_price_cents"] == 6500
    assert body["game_title"] == "nuuvem:cyberpunk-2077"
    assert await _count(session_factory, StorefrontListing) == 1
    assert await _count(session_factory, TrackedGame) == 1
    assert _manifest_ids(manifest_path) == {body["listing"]["id"]}


async def test_watch_reactivates_paused_listing_and_inactive_game(
    api_client: httpx.AsyncClient, operator_headers: dict[str, str], session_factory: Factory
) -> None:
    first = await _post(api_client, operator_headers)
    listing_id = uuid.UUID(first.json()["listing"]["id"])
    async with session_factory() as session, session.begin():
        listing = await session.get(StorefrontListing, listing_id)
        assert listing is not None
        listing.status = "paused"
        game = await session.get(TrackedGame, listing.game_id)
        assert game is not None
        game.is_active = False

    response = await _post(api_client, operator_headers, target_price_cents=7000)

    assert response.status_code == 200, response.text
    assert response.json()["listing"]["status"] == "active"
    async with session_factory() as session:
        game = await session.get(TrackedGame, uuid.UUID(response.json()["game_id"]))
        assert game is not None
        assert game.is_active is True


async def test_watch_update_keeps_existing_title_and_url_without_overrides(
    api_client: httpx.AsyncClient, operator_headers: dict[str, str], session_factory: Factory
) -> None:
    await _post(api_client, operator_headers, title="Cyberpunk 2077")
    await _cache(
        session_factory,
        "cyberpunk",
        {
            "BRL": [
                _offer("nuuvem", "cyberpunk-2077", "Other", "https://www.nuuvem.com/br-pt/item/b")
            ]
        },
    )

    response = await _post(api_client, operator_headers, target_price_cents=6000)

    assert response.status_code == 200, response.text
    assert response.json()["game_title"] == "Cyberpunk 2077"
    assert (
        response.json()["listing"]["store_url"]
        == "https://www.nuuvem.com/br-pt/item/cyberpunk-2077"
    )


async def test_watch_update_applies_explicit_store_url_override(
    api_client: httpx.AsyncClient, operator_headers: dict[str, str]
) -> None:
    await _post(api_client, operator_headers)
    new_url = "https://www.nuuvem.com/br-pt/item/cyberpunk-2077-ultimate"

    response = await _post(api_client, operator_headers, store_url=new_url)

    assert response.status_code == 200, response.text
    assert response.json()["listing"]["store_url"] == new_url


async def test_concurrent_watch_calls_converge_on_one_listing(
    api_client: httpx.AsyncClient, operator_headers: dict[str, str], session_factory: Factory
) -> None:
    responses = await asyncio.gather(
        *(_post(api_client, operator_headers, target_price_cents=7000 + i) for i in range(4))
    )

    assert sorted(response.status_code for response in responses) == [200, 200, 200, 201]
    assert len({response.json()["listing"]["id"] for response in responses}) == 1
    assert await _count(session_factory, StorefrontListing) == 1
    assert await _count(session_factory, TrackedGame) == 1


async def test_watch_reactivates_inactive_game_matched_by_title(
    api_client: httpx.AsyncClient, operator_headers: dict[str, str], session_factory: Factory
) -> None:
    async with session_factory() as session, session.begin():
        game = TrackedGame(title="Cyberpunk 2077", is_active=False)
        session.add(game)

    response = await _post(api_client, operator_headers, title="CYBERPUNK 2077")

    assert response.status_code == 201, response.text
    assert response.json()["game_id"] == str(game.id)
    async with session_factory() as session:
        reloaded = await session.get(TrackedGame, game.id)
        assert reloaded is not None
        assert reloaded.is_active is True
