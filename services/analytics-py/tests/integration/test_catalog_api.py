"""PostgreSQL 16 integration tests for health and catalog endpoints (T026, US1, FR-001 to FR-004a).

Every catalog mutation must refresh the local ``active-listings.json`` fallback manifest after
the database commit (R-001).
"""

from __future__ import annotations

import json
import uuid
from pathlib import Path
from typing import Any

import httpx
import pytest
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from spawnops_analytics.db.models import StorefrontListing, TrackedGame

pytestmark = pytest.mark.integration

Factory = async_sessionmaker[AsyncSession]


def _listing(**overrides: Any) -> dict[str, Any]:
    return {
        "storefront": "steam",
        "external_id": "1245620",
        "store_url": "https://store.steampowered.com/app/1245620/",
        "currency": "BRL",
        **overrides,
    }


def _manifest_written(path: Path) -> bool:
    return path.exists()


def _manifest_ids(path: Path) -> set[str]:
    document = json.loads(path.read_text("utf-8"))
    return {item["listing_id"] for item in document["listings"]}


async def _create_game(
    client: httpx.AsyncClient, headers: dict[str, str], **payload: Any
) -> dict[str, Any]:
    body = {"title": "Elden Ring", "listings": [_listing()], **payload}
    response = await client.post("/api/v1/games", json=body, headers=headers)
    assert response.status_code == 201, response.text
    result: dict[str, Any] = response.json()
    return result


async def _count(factory: Factory, model: type[Any]) -> int:
    async with factory() as session:
        return int(await session.scalar(select(func.count()).select_from(model)) or 0)


# --------------------------------------------------------------------------- health


async def test_healthz_is_public_and_ok(api_client: httpx.AsyncClient) -> None:
    response = await api_client.get("/healthz")

    assert response.status_code == 200
    assert response.json() == {"status": "ok"}


async def test_health_alias_matches_healthz(api_client: httpx.AsyncClient) -> None:
    # The Google Front End answers public "/healthz" requests with its own 404 before they reach
    # Cloud Run, so "/health" is the externally reachable alias of the same liveness probe.
    alias = await api_client.get("/health")
    original = await api_client.get("/healthz")

    assert alias.status_code == original.status_code == 200
    assert alias.json() == original.json() == {"status": "ok"}


# --------------------------------------------------------------------------- POST /api/v1/games


async def test_create_game_requires_operator_token(
    api_client: httpx.AsyncClient, session_factory: Factory, manifest_path: Path
) -> None:
    response = await api_client.post("/api/v1/games", json={"title": "Elden Ring"})

    assert response.status_code == 401
    assert response.headers["www-authenticate"] == "Bearer"
    assert await _count(session_factory, TrackedGame) == 0
    assert not _manifest_written(manifest_path)


async def test_create_game_rejects_wrong_token_before_validating_body(
    api_client: httpx.AsyncClient,
) -> None:
    response = await api_client.post(
        "/api/v1/games", json={"bogus": True}, headers={"Authorization": "Bearer nope"}
    )
    assert response.status_code == 401


async def test_create_game_with_listings_returns_201_and_refreshes_manifest(
    api_client: httpx.AsyncClient, operator_headers: dict[str, str], manifest_path: Path
) -> None:
    game = await _create_game(
        api_client,
        operator_headers,
        listings=[
            _listing(target_price_cents=15000),
            _listing(
                storefront="gog",
                external_id="1207658930",
                currency="USD",
                store_url="https://www.gog.com/en/game/elden_ring",
            ),
        ],
    )

    assert game["title"] == "Elden Ring"
    assert game["is_active"] is True
    uuid.UUID(game["id"])
    assert {(item["storefront"], item["currency"]) for item in game["listings"]} == {
        ("steam", "BRL"),
        ("gog", "USD"),
    }
    steam = next(item for item in game["listings"] if item["storefront"] == "steam")
    assert steam["status"] == "active"
    assert steam["target_price_cents"] == 15000
    assert steam["game_id"] == game["id"]
    assert steam["last_availability"] is None
    assert _manifest_ids(manifest_path) == {item["id"] for item in game["listings"]}


async def test_create_game_without_listings_is_allowed(
    api_client: httpx.AsyncClient, operator_headers: dict[str, str], manifest_path: Path
) -> None:
    game = await _create_game(api_client, operator_headers, listings=[])

    assert game["listings"] == []
    assert _manifest_ids(manifest_path) == set()


async def test_create_game_with_duplicate_listing_returns_409_and_writes_nothing(
    api_client: httpx.AsyncClient, operator_headers: dict[str, str], session_factory: Factory
) -> None:
    await _create_game(api_client, operator_headers)

    response = await api_client.post(
        "/api/v1/games",
        json={"title": "Elden Ring (dup)", "listings": [_listing()]},
        headers=operator_headers,
    )

    assert response.status_code == 409
    assert await _count(session_factory, TrackedGame) == 1
    assert await _count(session_factory, StorefrontListing) == 1


async def test_create_game_with_duplicate_listings_in_same_payload_returns_409(
    api_client: httpx.AsyncClient, operator_headers: dict[str, str], session_factory: Factory
) -> None:
    response = await api_client.post(
        "/api/v1/games",
        json={"title": "Elden Ring", "listings": [_listing(), _listing()]},
        headers=operator_headers,
    )

    assert response.status_code == 409
    assert await _count(session_factory, TrackedGame) == 0


@pytest.mark.parametrize(
    "payload",
    [
        pytest.param({}, id="missing-title"),
        pytest.param({"title": ""}, id="empty-title"),
        pytest.param({"title": "Bad\x00Title"}, id="nul-in-title"),
        pytest.param({"title": "X", "listings": [_listing(currency="usd")]}, id="bad-currency"),
        pytest.param(
            {"title": "X", "listings": [_listing(target_price_cents=9.99)]}, id="float-target"
        ),
        pytest.param(
            {"title": "X", "listings": [_listing(external_id="12\x0034")]}, id="nul-in-external-id"
        ),
        pytest.param({"title": "X", "extra": 1}, id="additional-property"),
    ],
)
async def test_create_game_invalid_payload_returns_422_without_echoing_input(
    api_client: httpx.AsyncClient, operator_headers: dict[str, str], payload: dict[str, Any]
) -> None:
    response = await api_client.post("/api/v1/games", json=payload, headers=operator_headers)

    assert response.status_code == 422
    for error in response.json()["detail"]:
        assert "input" not in error


# --------------------------------------------------------------------------- GET /api/v1/games


async def test_list_games_is_public(
    api_client: httpx.AsyncClient, operator_headers: dict[str, str]
) -> None:
    created = await _create_game(api_client, operator_headers)

    response = await api_client.get("/api/v1/games")

    assert response.status_code == 200
    (game,) = response.json()
    assert game["id"] == created["id"]
    assert len(game["listings"]) == 1


async def test_list_games_filters_listings_by_status_storefront_and_currency(
    api_client: httpx.AsyncClient, operator_headers: dict[str, str]
) -> None:
    elden = await _create_game(
        api_client,
        operator_headers,
        listings=[_listing(), _listing(currency="USD")],
    )
    await _create_game(
        api_client,
        operator_headers,
        title="Cyberpunk 2077",
        listings=[
            _listing(
                storefront="gog",
                external_id="1423049311",
                store_url="https://www.gog.com/en/game/cyberpunk_2077",
            )
        ],
    )
    usd_listing = next(item for item in elden["listings"] if item["currency"] == "USD")
    paused = await api_client.patch(
        f"/api/v1/listings/{usd_listing['id']}",
        json={"status": "paused"},
        headers=operator_headers,
    )
    assert paused.status_code == 200

    by_currency = (await api_client.get("/api/v1/games", params={"currency": "USD"})).json()
    assert [g["title"] for g in by_currency] == ["Elden Ring"]
    assert [item["currency"] for item in by_currency[0]["listings"]] == ["USD"]

    by_store = (await api_client.get("/api/v1/games", params={"storefront": "gog"})).json()
    assert [g["title"] for g in by_store] == ["Cyberpunk 2077"]

    by_status = (await api_client.get("/api/v1/games", params={"status": "paused"})).json()
    assert [(g["title"], len(g["listings"])) for g in by_status] == [("Elden Ring", 1)]

    combined = (
        await api_client.get(
            "/api/v1/games", params={"status": "active", "currency": "BRL", "storefront": "steam"}
        )
    ).json()
    assert [g["title"] for g in combined] == ["Elden Ring"]
    assert [item["currency"] for item in combined[0]["listings"]] == ["BRL"]


@pytest.mark.parametrize(
    "params",
    [{"currency": "usd"}, {"storefront": "amazon"}, {"status": "deleted"}],
)
async def test_list_games_rejects_invalid_filters(
    api_client: httpx.AsyncClient, params: dict[str, str]
) -> None:
    response = await api_client.get("/api/v1/games", params=params)
    assert response.status_code == 422


# --------------------------------------------------------------------------- POST listings


async def test_add_listing_requires_operator_token(
    api_client: httpx.AsyncClient, operator_headers: dict[str, str]
) -> None:
    game = await _create_game(api_client, operator_headers, listings=[])

    response = await api_client.post(f"/api/v1/games/{game['id']}/listings", json=_listing())
    assert response.status_code == 401


async def test_add_listing_to_unknown_game_returns_404(
    api_client: httpx.AsyncClient, operator_headers: dict[str, str]
) -> None:
    response = await api_client.post(
        f"/api/v1/games/{uuid.uuid4()}/listings", json=_listing(), headers=operator_headers
    )
    assert response.status_code == 404


async def test_add_listing_with_invalid_game_id_returns_422(
    api_client: httpx.AsyncClient, operator_headers: dict[str, str]
) -> None:
    response = await api_client.post(
        "/api/v1/games/not-a-uuid/listings", json=_listing(), headers=operator_headers
    )
    assert response.status_code == 422


async def test_add_duplicate_listing_returns_409(
    api_client: httpx.AsyncClient, operator_headers: dict[str, str]
) -> None:
    game = await _create_game(api_client, operator_headers)

    response = await api_client.post(
        f"/api/v1/games/{game['id']}/listings", json=_listing(), headers=operator_headers
    )
    assert response.status_code == 409


async def test_add_listing_returns_201_and_refreshes_manifest(
    api_client: httpx.AsyncClient, operator_headers: dict[str, str], manifest_path: Path
) -> None:
    game = await _create_game(api_client, operator_headers)

    response = await api_client.post(
        f"/api/v1/games/{game['id']}/listings",
        json=_listing(currency="USD", target_price_cents=None),
        headers=operator_headers,
    )

    assert response.status_code == 201
    listing = response.json()
    assert listing["game_id"] == game["id"]
    assert listing["currency"] == "USD"
    assert listing["target_price_cents"] is None
    assert _manifest_ids(manifest_path) == {game["listings"][0]["id"], listing["id"]}


# --------------------------------------------------------------------------- store_url allowlist

NON_ALLOWLISTED_LISTINGS = [
    pytest.param(
        _listing(storefront="epic", store_url="https://store.steampowered.com.evil.com/item/x"),
        id="spoofed-suffix",
    ),
    pytest.param(
        _listing(storefront="epic", store_url="http://store.epicgames.com/p/x"),
        id="http-downgrade",
    ),
    pytest.param(
        _listing(store_url="https://attacker@store.steampowered.com/app/1245620/"), id="userinfo"
    ),
    pytest.param(
        _listing(storefront="gog", store_url="https://store.steampowered.com/app/1245620/"),
        id="cross-storefront",
    ),
]


@pytest.mark.parametrize("listing", NON_ALLOWLISTED_LISTINGS)
async def test_create_game_with_non_allowlisted_store_url_returns_422_and_writes_nothing(
    api_client: httpx.AsyncClient,
    operator_headers: dict[str, str],
    session_factory: Factory,
    manifest_path: Path,
    listing: dict[str, Any],
) -> None:
    response = await api_client.post(
        "/api/v1/games",
        json={"title": "Cyberpunk 2077", "listings": [listing]},
        headers=operator_headers,
    )

    assert response.status_code == 422
    assert "allowlisted" in response.text
    assert await _count(session_factory, TrackedGame) == 0
    assert await _count(session_factory, StorefrontListing) == 0
    assert not _manifest_written(manifest_path)


@pytest.mark.parametrize("listing", NON_ALLOWLISTED_LISTINGS)
async def test_add_listing_with_non_allowlisted_store_url_returns_422_and_writes_nothing(
    api_client: httpx.AsyncClient,
    operator_headers: dict[str, str],
    session_factory: Factory,
    listing: dict[str, Any],
) -> None:
    game = await _create_game(api_client, operator_headers)

    response = await api_client.post(
        f"/api/v1/games/{game['id']}/listings", json=listing, headers=operator_headers
    )

    assert response.status_code == 422
    assert await _count(session_factory, StorefrontListing) == 1


async def test_create_game_with_removed_nuuvem_storefront_returns_422_and_writes_nothing(
    api_client: httpx.AsyncClient,
    operator_headers: dict[str, str],
    session_factory: Factory,
) -> None:
    """research.md R-002 (2026-12-03): Nuuvem is out of the storefront scope."""
    listing = _listing(storefront="nuuvem", store_url="https://www.nuuvem.com/br-pt/item/x")

    response = await api_client.post(
        "/api/v1/games",
        json={"title": "Cyberpunk 2077", "listings": [listing]},
        headers=operator_headers,
    )

    assert response.status_code == 422
    assert response.json()["detail"][0]["loc"][-1] == "storefront"
    assert await _count(session_factory, StorefrontListing) == 0


# --------------------------------------------------------------------------- PATCH listing


async def test_update_listing_requires_operator_token(
    api_client: httpx.AsyncClient, operator_headers: dict[str, str]
) -> None:
    game = await _create_game(api_client, operator_headers)
    listing_id = game["listings"][0]["id"]

    response = await api_client.patch(f"/api/v1/listings/{listing_id}", json={"status": "paused"})
    assert response.status_code == 401


async def test_update_unknown_listing_returns_404(
    api_client: httpx.AsyncClient, operator_headers: dict[str, str]
) -> None:
    response = await api_client.patch(
        f"/api/v1/listings/{uuid.uuid4()}", json={"status": "paused"}, headers=operator_headers
    )
    assert response.status_code == 404


async def test_pause_and_resume_listing_updates_manifest(
    api_client: httpx.AsyncClient, operator_headers: dict[str, str], manifest_path: Path
) -> None:
    game = await _create_game(api_client, operator_headers)
    listing = game["listings"][0]

    paused = await api_client.patch(
        f"/api/v1/listings/{listing['id']}", json={"status": "paused"}, headers=operator_headers
    )
    assert paused.status_code == 200
    assert paused.json()["status"] == "paused"
    assert _manifest_ids(manifest_path) == set()

    resumed = await api_client.patch(
        f"/api/v1/listings/{listing['id']}", json={"status": "active"}, headers=operator_headers
    )
    assert resumed.json()["status"] == "active"
    assert resumed.json()["updated_at"] >= paused.json()["updated_at"]
    assert _manifest_ids(manifest_path) == {listing["id"]}


async def test_set_and_clear_target_price(
    api_client: httpx.AsyncClient, operator_headers: dict[str, str]
) -> None:
    game = await _create_game(api_client, operator_headers)
    url = f"/api/v1/listings/{game['listings'][0]['id']}"

    set_response = await api_client.patch(
        url, json={"target_price_cents": 9990}, headers=operator_headers
    )
    assert set_response.status_code == 200
    assert set_response.json()["target_price_cents"] == 9990

    untouched = await api_client.patch(url, json={"status": "active"}, headers=operator_headers)
    assert untouched.json()["target_price_cents"] == 9990

    null_without_clear = await api_client.patch(
        url, json={"target_price_cents": None}, headers=operator_headers
    )
    assert null_without_clear.json()["target_price_cents"] == 9990

    cleared = await api_client.patch(
        url, json={"clear_target_price": True}, headers=operator_headers
    )
    assert cleared.status_code == 200
    assert cleared.json()["target_price_cents"] is None


async def test_target_price_with_clear_flag_returns_422_and_changes_nothing(
    api_client: httpx.AsyncClient, operator_headers: dict[str, str], session_factory: Factory
) -> None:
    game = await _create_game(
        api_client, operator_headers, listings=[_listing(target_price_cents=5000)]
    )
    listing_id = game["listings"][0]["id"]

    response = await api_client.patch(
        f"/api/v1/listings/{listing_id}",
        json={"target_price_cents": 100, "clear_target_price": True},
        headers=operator_headers,
    )

    assert response.status_code == 422
    async with session_factory() as session:
        row = await session.get(StorefrontListing, uuid.UUID(listing_id))
    assert row is not None
    assert row.target_price_cents == 5000


# --------------------------------------------------------------------------- manifest failures


class _FailingWriter:
    def write(self, payload: bytes) -> None:
        msg = "GCS unavailable"
        raise OSError(msg)


async def test_manifest_export_failure_keeps_committed_mutation_and_logs_error(
    session_factory: Factory,
    make_settings: Any,
    operator_headers: dict[str, str],
    clean_db: Any,
) -> None:
    import io  # noqa: PLC0415

    from spawnops_analytics.core.logging import configure_logging  # noqa: PLC0415
    from spawnops_analytics.main import create_app  # noqa: PLC0415

    stream = io.StringIO()
    configure_logging(level="INFO", stream=stream)
    app = create_app(
        make_settings(), session_factory=session_factory, manifest_writer=_FailingWriter()
    )
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://testserver") as client:
        response = await client.post(
            "/api/v1/games", json={"title": "Elden Ring"}, headers=operator_headers
        )

    assert response.status_code == 201
    assert await _count(session_factory, TrackedGame) == 1
    failures = [
        json.loads(line)
        for line in stream.getvalue().splitlines()
        if '"catalog_manifest_export_failed"' in line
    ]
    assert len(failures) == 1
    assert failures[0]["severity"] == "ERROR"
