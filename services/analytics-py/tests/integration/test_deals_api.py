"""PostgreSQL 16 integration tests for history, deals, alerts and delivery acks (T027, US3, FR-019).

Fixtures are produced through the real deal engine so the read side is exercised against the
exact rows ingestion writes.
"""

from __future__ import annotations

import uuid
from datetime import UTC, datetime, timedelta
from typing import Any

import httpx
import pytest
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from spawnops_analytics.db.models import StorefrontListing, TrackedGame
from spawnops_analytics.schemas.events import PriceCollectedEvent
from spawnops_analytics.services import queries
from spawnops_analytics.services.deal_engine import IngestionResult, process_price_event

pytestmark = pytest.mark.integration

Factory = async_sessionmaker[AsyncSession]
T0 = datetime(2026, 11, 20, 12, 0, tzinfo=UTC)


async def _game(factory: Factory, title: str = "Elden Ring", *, active: bool = True) -> uuid.UUID:
    async with factory() as session, session.begin():
        game = TrackedGame(title=title, is_active=active)
        session.add(game)
        await session.flush()
        return game.id


async def _listing(
    factory: Factory,
    game_id: uuid.UUID,
    *,
    storefront: str = "steam",
    external_id: str = "1245620",
    currency: str = "BRL",
    status: str = "active",
) -> StorefrontListing:
    async with factory() as session, session.begin():
        listing = StorefrontListing(
            game_id=game_id,
            storefront=storefront,
            external_id=external_id,
            store_url=f"https://store.example.com/{storefront}/{external_id}",
            currency=currency,
            status=status,
        )
        session.add(listing)
    return listing


def _discount(base: int, final: int) -> int:
    return 0 if base == 0 else ((base - final) * 100) // base


async def _snapshot(
    factory: Factory,
    listing: StorefrontListing,
    hours: int,
    final: int,
    *,
    base: int = 10000,
    availability: str = "available",
) -> IngestionResult:
    event = PriceCollectedEvent.model_validate(
        {
            "schema_version": "1.0",
            "event_id": str(uuid.uuid4()),
            "trace_id": "run-20261120T120000Z-test",
            "listing_id": str(listing.id),
            "storefront": listing.storefront,
            "external_id": listing.external_id,
            "currency": listing.currency,
            "base_price_cents": base,
            "final_price_cents": final,
            "discount_percent": _discount(base, final),
            "availability": availability,
            "store_url": listing.store_url,
            "collected_at": (T0 + timedelta(hours=hours)).isoformat(),
        }
    )
    async with factory() as session, session.begin():
        return await process_price_event(session, event, major_discount_threshold=50)


# --------------------------------------------------------------------------- history


async def test_history_is_chronological_with_per_listing_currency_lows(
    api_client: httpx.AsyncClient, session_factory: Factory
) -> None:
    game_id = await _game(session_factory)
    brl = await _listing(session_factory, game_id)
    usd = await _listing(session_factory, game_id, currency="USD")
    gog = await _listing(session_factory, game_id, storefront="gog", external_id="77")
    await _snapshot(session_factory, brl, 0, 10000)
    await _snapshot(session_factory, usd, 1, 3000)  # numerically lower, other currency
    await _snapshot(session_factory, brl, 2, 5000)
    await _snapshot(session_factory, gog, 3, 9000)
    await _snapshot(session_factory, brl, 4, 0, base=0, availability="unavailable")
    await _snapshot(session_factory, brl, 5, 7000)

    response = await api_client.get(f"/api/v1/games/{game_id}/history")

    assert response.status_code == 200
    rows = response.json()
    assert [r["collected_at"] for r in rows] == sorted(r["collected_at"] for r in rows)
    summary = [
        (r["storefront"], r["currency"], r["final_price_cents"], r["is_historical_low"])
        for r in rows
    ]
    assert summary == [
        ("steam", "BRL", 10000, False),
        ("steam", "USD", 3000, False),  # only snapshot: no higher price was ever observed
        ("steam", "BRL", 5000, True),
        ("gog", "BRL", 9000, False),  # only snapshot of its listing
        ("steam", "BRL", 0, False),  # unavailable sentinel is never a low
        ("steam", "BRL", 7000, False),
    ]
    first = rows[0]
    assert set(first) == {
        "id",
        "event_id",
        "listing_id",
        "storefront",
        "currency",
        "base_price_cents",
        "final_price_cents",
        "discount_percent",
        "availability",
        "store_url",
        "is_historical_low",
        "collected_at",
    }


async def test_history_filters_by_storefront_and_currency(
    api_client: httpx.AsyncClient, session_factory: Factory
) -> None:
    game_id = await _game(session_factory)
    brl = await _listing(session_factory, game_id)
    usd = await _listing(session_factory, game_id, currency="USD")
    gog = await _listing(session_factory, game_id, storefront="gog", external_id="77")
    for hours, listing in enumerate((brl, usd, gog)):
        await _snapshot(session_factory, listing, hours, 9000)

    usd_rows = (
        await api_client.get(f"/api/v1/games/{game_id}/history", params={"currency": "USD"})
    ).json()
    gog_rows = (
        await api_client.get(f"/api/v1/games/{game_id}/history", params={"storefront": "gog"})
    ).json()

    assert [r["listing_id"] for r in usd_rows] == [str(usd.id)]
    assert [r["listing_id"] for r in gog_rows] == [str(gog.id)]


async def test_free_to_play_snapshots_are_not_historical_lows(
    api_client: httpx.AsyncClient, session_factory: Factory
) -> None:
    game_id = await _game(session_factory)
    listing = await _listing(session_factory, game_id)
    await _snapshot(session_factory, listing, 0, 0, base=0)

    (row,) = (await api_client.get(f"/api/v1/games/{game_id}/history")).json()
    assert row["is_historical_low"] is False


async def test_history_lows_are_scoped_per_listing_not_per_storefront(
    api_client: httpx.AsyncClient, session_factory: Factory
) -> None:
    game_id = await _game(session_factory)
    standard = await _listing(session_factory, game_id, external_id="1245620")
    deluxe = await _listing(session_factory, game_id, external_id="1245621")
    await _snapshot(session_factory, standard, 0, 10000)
    await _snapshot(session_factory, standard, 1, 5000)
    await _snapshot(session_factory, deluxe, 2, 16000, base=16000)
    await _snapshot(session_factory, deluxe, 3, 8000, base=16000)  # above standard, own low

    rows = (await api_client.get(f"/api/v1/games/{game_id}/history")).json()

    assert [(r["listing_id"], r["is_historical_low"]) for r in rows] == [
        (str(standard.id), False),
        (str(standard.id), True),
        (str(deluxe.id), False),
        (str(deluxe.id), True),
    ]


async def test_never_discounted_snapshots_are_not_historical_lows(
    api_client: httpx.AsyncClient, session_factory: Factory
) -> None:
    game_id = await _game(session_factory)
    listing = await _listing(session_factory, game_id)
    await _snapshot(session_factory, listing, 0, 10000)
    await _snapshot(session_factory, listing, 1, 10000)

    rows = (await api_client.get(f"/api/v1/games/{game_id}/history")).json()

    assert [r["is_historical_low"] for r in rows] == [False, False]


async def test_ties_and_giveaways_at_the_listing_minimum_are_historical_lows(
    api_client: httpx.AsyncClient, session_factory: Factory
) -> None:
    game_id = await _game(session_factory)
    tied = await _listing(session_factory, game_id, external_id="1")
    giveaway = await _listing(session_factory, game_id, external_id="2")
    await _snapshot(session_factory, tied, 0, 5000)
    await _snapshot(session_factory, tied, 1, 7000)
    await _snapshot(session_factory, tied, 2, 5000)
    await _snapshot(session_factory, giveaway, 3, 10000)
    await _snapshot(session_factory, giveaway, 4, 0)

    rows = (await api_client.get(f"/api/v1/games/{game_id}/history")).json()

    assert [(r["final_price_cents"], r["is_historical_low"]) for r in rows] == [
        (5000, True),
        (7000, False),
        (5000, True),
        (10000, False),
        (0, True),
    ]


async def test_history_of_unknown_game_returns_404(api_client: httpx.AsyncClient) -> None:
    response = await api_client.get(f"/api/v1/games/{uuid.uuid4()}/history")
    assert response.status_code == 404


async def test_history_of_game_without_snapshots_is_empty(
    api_client: httpx.AsyncClient, session_factory: Factory
) -> None:
    game_id = await _game(session_factory)
    response = await api_client.get(f"/api/v1/games/{game_id}/history")
    assert response.status_code == 200
    assert response.json() == []


# ------------------------------------------- unified is_historical_low (data-model.md §4.D)


async def _alert_flags(
    api_client: httpx.AsyncClient, listing: StorefrontListing
) -> list[tuple[int, list[str], bool]]:
    """Alerts of one listing, oldest first: (final price, triggered rules, is_historical_low)."""
    alerts = (await api_client.get("/api/v1/alerts", params={"limit": 100})).json()
    return [
        (a["final_price_cents"], a["triggered_rules"], a["is_historical_low"])
        for a in reversed(alerts)
        if a["listing_id"] == str(listing.id)
    ]


async def _deal_flag(api_client: httpx.AsyncClient, listing: StorefrontListing) -> bool:
    groups = (await api_client.get("/api/v1/deals")).json()
    (deal,) = [d for g in groups for d in g["deals"] if d["listing_id"] == str(listing.id)]
    flag: bool = deal["is_historical_low"]
    return flag


async def test_first_snapshot_already_discounted_is_not_a_low_in_alerts_or_deals(
    api_client: httpx.AsyncClient, session_factory: Factory
) -> None:
    listing = await _listing(session_factory, await _game(session_factory))
    await _snapshot(session_factory, listing, 0, 4000)  # 60% off on the very first poll

    assert await _alert_flags(api_client, listing) == [(4000, ["major_discount_drop"], False)]
    assert await _deal_flag(api_client, listing) is False


async def test_genuine_drop_is_a_low_in_alerts_and_stays_one_in_deals(
    api_client: httpx.AsyncClient, session_factory: Factory
) -> None:
    listing = await _listing(session_factory, await _game(session_factory))
    await _snapshot(session_factory, listing, 0, 10000)
    await _snapshot(session_factory, listing, 6, 4000)

    assert await _alert_flags(api_client, listing) == [
        (4000, ["all_time_low", "major_discount_drop"], True)
    ]
    assert await _deal_flag(api_client, listing) is True

    # Subsequent 6-hour polls during the same sale: no new alert, still a low in /deals.
    await _snapshot(session_factory, listing, 12, 4000)
    await _snapshot(session_factory, listing, 18, 4000)
    assert len(await _alert_flags(api_client, listing)) == 1
    assert await _deal_flag(api_client, listing) is True


async def test_exact_tie_of_prior_low_after_higher_price_is_a_low_in_alerts_and_deals(
    api_client: httpx.AsyncClient, session_factory: Factory
) -> None:
    listing = await _listing(session_factory, await _game(session_factory))
    await _snapshot(session_factory, listing, 0, 10000)
    await _snapshot(session_factory, listing, 6, 4000)
    await _snapshot(session_factory, listing, 12, 10000)  # sale ended: suppression resets
    await _snapshot(session_factory, listing, 18, 4000)  # same sale price again

    assert await _alert_flags(api_client, listing) == [
        (4000, ["all_time_low", "major_discount_drop"], True),
        (4000, ["major_discount_drop"], True),  # tie: all_time_low stays strict
    ]
    assert await _deal_flag(api_client, listing) is True


# --------------------------------------------------------------------------- deals


async def test_deals_are_grouped_strictly_by_currency(
    api_client: httpx.AsyncClient, session_factory: Factory
) -> None:
    elden = await _game(session_factory)
    hades = await _game(session_factory, "Hades")
    elden_brl = await _listing(session_factory, elden)
    elden_usd = await _listing(session_factory, elden, currency="USD")
    hades_brl = await _listing(session_factory, hades, external_id="1145360")
    await _snapshot(session_factory, elden_brl, 0, 10000)
    await _snapshot(session_factory, elden_brl, 1, 6000)  # 40% and a new low
    await _snapshot(session_factory, elden_usd, 1, 2500, base=5000)  # 50%
    await _snapshot(session_factory, hades_brl, 1, 2000, base=4000)  # 50%

    response = await api_client.get("/api/v1/deals")

    assert response.status_code == 200
    groups = response.json()
    assert [g["currency"] for g in groups] == ["BRL", "USD"]
    for group in groups:
        assert {deal["currency"] for deal in group["deals"]} == {group["currency"]}
    brl_deals = groups[0]["deals"]
    assert [(d["game_title"], d["discount_percent"]) for d in brl_deals] == [
        ("Hades", 50),
        ("Elden Ring", 40),
    ]
    elden_deal = brl_deals[1]
    assert elden_deal["is_historical_low"] is True
    assert elden_deal["listing_id"] == str(elden_brl.id)
    assert elden_deal["game_id"] == str(elden)
    assert (elden_deal["base_price_cents"], elden_deal["final_price_cents"]) == (10000, 6000)


async def test_deal_lows_are_per_listing_and_include_ties(
    api_client: httpx.AsyncClient, session_factory: Factory
) -> None:
    game_id = await _game(session_factory)
    standard = await _listing(session_factory, game_id, external_id="1245620")
    deluxe = await _listing(session_factory, game_id, external_id="1245621")
    rebounded = await _listing(session_factory, game_id, external_id="1245622")
    await _snapshot(session_factory, standard, 0, 10000)
    await _snapshot(session_factory, standard, 1, 5000)
    await _snapshot(session_factory, standard, 2, 5000)  # tie with the listing minimum
    await _snapshot(session_factory, deluxe, 0, 16000, base=16000)
    await _snapshot(session_factory, deluxe, 1, 9000, base=16000)  # above standard, own low
    await _snapshot(session_factory, rebounded, 0, 3000)
    await _snapshot(session_factory, rebounded, 1, 6000)  # still discounted, above its low

    (group,) = (await api_client.get("/api/v1/deals")).json()

    lows = {d["listing_id"]: d["is_historical_low"] for d in group["deals"]}
    assert lows == {str(standard.id): True, str(deluxe.id): True, str(rebounded.id): False}


async def test_deals_use_latest_snapshot_and_skip_ended_or_unavailable_or_paused(
    api_client: httpx.AsyncClient, session_factory: Factory
) -> None:
    game_id = await _game(session_factory)
    ended = await _listing(session_factory, game_id)
    gone = await _listing(session_factory, game_id, currency="USD")
    paused = await _listing(
        session_factory, game_id, storefront="gog", external_id="9", status="paused"
    )
    await _snapshot(session_factory, ended, 0, 5000)
    await _snapshot(session_factory, ended, 1, 10000)  # promotion ended
    await _snapshot(session_factory, gone, 0, 5000)
    await _snapshot(session_factory, gone, 1, 0, base=0, availability="delisted")
    await _snapshot(session_factory, paused, 0, 5000)
    # Out-of-order sale arriving late must not resurrect the ended promotion.
    await _snapshot(session_factory, ended, -5, 1000)

    assert (await api_client.get("/api/v1/deals")).json() == []


async def test_deals_filter_by_currency_and_min_discount(
    api_client: httpx.AsyncClient, session_factory: Factory
) -> None:
    game_id = await _game(session_factory)
    brl = await _listing(session_factory, game_id)
    usd = await _listing(session_factory, game_id, currency="USD")
    await _snapshot(session_factory, brl, 0, 9000)  # 10%
    await _snapshot(session_factory, usd, 0, 2000)  # 80%

    usd_only = (await api_client.get("/api/v1/deals", params={"currency": "USD"})).json()
    big = (await api_client.get("/api/v1/deals", params={"min_discount": 50})).json()

    assert [g["currency"] for g in usd_only] == ["USD"]
    assert [(g["currency"], len(g["deals"])) for g in big] == [("USD", 1)]


@pytest.mark.parametrize(
    "params", [{"min_discount": 0}, {"min_discount": 101}, {"currency": "brl"}]
)
async def test_deals_reject_invalid_params(
    api_client: httpx.AsyncClient, params: dict[str, Any]
) -> None:
    assert (await api_client.get("/api/v1/deals", params=params)).status_code == 422


# --------------------------------------------------------------------------- SC-007 index usage


async def _explain(factory: Factory, statement: Any) -> str:
    compiled = statement.compile(
        dialect=factory.kw["bind"].dialect, compile_kwargs={"literal_binds": True}
    )
    async with factory() as session, session.begin():
        await session.execute(text("SET LOCAL enable_seqscan = off"))
        rows = (await session.execute(text(f"EXPLAIN {compiled}"))).scalars().all()
    return "\n".join(rows)


async def test_history_query_uses_listing_collected_index(
    api_client: httpx.AsyncClient, session_factory: Factory
) -> None:
    plan = await _explain(session_factory, queries.history_statement(uuid.uuid4(), None, None))
    assert "ix_price_snapshots_listing_collected_desc" in plan


async def test_historical_low_query_uses_partial_min_index(
    api_client: httpx.AsyncClient, session_factory: Factory
) -> None:
    plan = await _explain(session_factory, queries.historical_low_statement())
    assert "ix_price_snapshots_listing_currency_min" in plan


async def test_deals_latest_snapshot_query_uses_listing_collected_index(
    api_client: httpx.AsyncClient, session_factory: Factory
) -> None:
    plan = await _explain(session_factory, queries.latest_snapshot_statement())
    assert "ix_price_snapshots_listing_collected_desc" in plan


# --------------------------------------------------------------------------- alerts


async def _make_retry_due(factory: Factory, alert_id: uuid.UUID | None) -> None:
    """Move every backed-off delivery of the alert into the past, as if its backoff elapsed."""
    async with factory() as session, session.begin():
        await session.execute(
            text(
                "UPDATE alert_deliveries SET next_retry_at = now() - interval '1 second' "
                "WHERE alert_id = :alert_id AND next_retry_at IS NOT NULL"
            ),
            {"alert_id": alert_id},
        )


async def _delivery_row(factory: Factory, alert_id: uuid.UUID | None, channel: str) -> Any:
    async with factory() as session:
        return (
            await session.execute(
                text(
                    "SELECT status, attempt_count, max_attempts, next_retry_at, updated_at, "
                    "now() AS db_now FROM alert_deliveries "
                    "WHERE alert_id = :alert_id AND channel = :channel"
                ),
                {"alert_id": alert_id, "channel": channel},
            )
        ).one()


async def _alerted_listing(factory: Factory, title: str = "Elden Ring") -> IngestionResult:
    game_id = await _game(factory, title)
    listing = await _listing(factory, game_id, external_id=str(uuid.uuid4())[:8])
    result = await _snapshot(factory, listing, 0, 4000)  # 60% -> major_discount_drop
    assert result.alert_id is not None
    return result


async def test_alerts_are_newest_first_with_embedded_deliveries(
    api_client: httpx.AsyncClient, session_factory: Factory
) -> None:
    older = await _alerted_listing(session_factory, "Old")
    newer = await _alerted_listing(session_factory, "New")

    response = await api_client.get("/api/v1/alerts")

    assert response.status_code == 200
    alerts = response.json()
    assert [a["id"] for a in alerts] == [str(newer.alert_id), str(older.alert_id)]
    alert = alerts[0]
    assert alert["triggered_rules"] == ["major_discount_drop"]
    assert alert["game_title"] == "New"
    assert sorted((d["channel"], d["status"], d["attempt_count"]) for d in alert["deliveries"]) == [
        ("discord", "pending", 0),
        ("telegram", "pending", 0),
    ]


async def test_alerts_limit(api_client: httpx.AsyncClient, session_factory: Factory) -> None:
    for title in ("A", "B", "C"):
        await _alerted_listing(session_factory, title)

    response = await api_client.get("/api/v1/alerts", params={"limit": 2})

    assert len(response.json()) == 2
    for bad in (0, 101):
        bad_response = await api_client.get("/api/v1/alerts", params={"limit": bad})
        assert bad_response.status_code == 422


async def test_alerts_filter_by_currency(
    api_client: httpx.AsyncClient, session_factory: Factory
) -> None:
    """Contract v2.0.0 ``GET /api/v1/alerts?currency=``: alerts never mix currencies."""
    brl = await _alerted_listing(session_factory, "BRL game")
    game_id = await _game(session_factory, "USD game")
    usd_listing = await _listing(session_factory, game_id, external_id="77", currency="USD")
    usd = await _snapshot(session_factory, usd_listing, 0, 4000)

    only_usd = await api_client.get("/api/v1/alerts", params={"currency": "USD"})
    only_brl = await api_client.get("/api/v1/alerts", params={"currency": "BRL"})
    everything = await api_client.get("/api/v1/alerts")

    assert [a["id"] for a in only_usd.json()] == [str(usd.alert_id)]
    assert [a["id"] for a in only_brl.json()] == [str(brl.alert_id)]
    assert len(everything.json()) == 2
    for bad in ("usd", "EURO", "1"):
        response = await api_client.get("/api/v1/alerts", params={"currency": bad})
        assert response.status_code == 422


async def test_pending_alerts_filter_by_channel_and_max_attempts(
    api_client: httpx.AsyncClient, session_factory: Factory, operator_headers: dict[str, str]
) -> None:
    first = await _alerted_listing(session_factory, "First")
    second = await _alerted_listing(session_factory, "Second")
    ack = "/api/v1/alerts/{}/deliveries/{}"
    # first: discord delivered, telegram failed twice.
    await api_client.post(
        ack.format(first.alert_id, "discord"),
        json={"status": "delivered"},
        headers=operator_headers,
    )
    for _ in range(2):
        await api_client.post(
            ack.format(first.alert_id, "telegram"),
            json={"status": "failed", "error_message": "HTTP 429"},
            headers=operator_headers,
        )
    await _make_retry_due(session_factory, first.alert_id)

    everything = (await api_client.get("/api/v1/alerts/pending")).json()
    # The never-attempted alert comes before the retried one (least-attempted first, SC-005).
    assert [a["id"] for a in everything] == [str(second.alert_id), str(first.alert_id)]
    first_entry = everything[1]
    assert [
        (d["channel"], d["status"], d["attempt_count"], d["last_error"])
        for d in first_entry["deliveries"]
    ] == [("telegram", "failed", 2, "HTTP 429")]

    discord = (await api_client.get("/api/v1/alerts/pending", params={"channel": "discord"})).json()
    assert [a["id"] for a in discord] == [str(second.alert_id)]
    assert {d["channel"] for d in discord[0]["deliveries"]} == {"discord"}

    capped = (await api_client.get("/api/v1/alerts/pending", params={"max_attempts": 2})).json()
    assert [a["id"] for a in capped] == [str(second.alert_id)]

    for bad in (
        {"max_attempts": 0},
        {"max_attempts": 21},
        {"channel": "slack"},
        {"limit": 0},
        {"limit": 101},
    ):
        assert (await api_client.get("/api/v1/alerts/pending", params=bad)).status_code == 422


async def test_pending_alerts_limit_returns_oldest_first(
    api_client: httpx.AsyncClient, session_factory: Factory
) -> None:
    created = [await _alerted_listing(session_factory, title) for title in ("A", "B", "C")]

    response = await api_client.get("/api/v1/alerts/pending", params={"limit": 2})

    assert response.status_code == 200
    assert [a["id"] for a in response.json()] == [str(r.alert_id) for r in created[:2]]


async def test_pending_alerts_query_params_match_the_contract(
    api_client: httpx.AsyncClient,
) -> None:
    spec = (await api_client.get("/openapi.json")).json()
    params = {p["name"]: p for p in spec["paths"]["/api/v1/alerts/pending"]["get"]["parameters"]}

    assert params["limit"]["in"] == "query"
    limit = params["limit"]["schema"]
    assert (limit["default"], limit["minimum"], limit["maximum"]) == (20, 1, 100)
    max_attempts = params["max_attempts"]["schema"]
    assert (max_attempts["default"], max_attempts["minimum"], max_attempts["maximum"]) == (5, 1, 20)


# --------------------------------------------------------------------------- delivery acks


async def test_delivery_ack_requires_operator_token(
    api_client: httpx.AsyncClient, session_factory: Factory
) -> None:
    alert = await _alerted_listing(session_factory)

    response = await api_client.post(
        f"/api/v1/alerts/{alert.alert_id}/deliveries/discord", json={"status": "delivered"}
    )
    assert response.status_code == 401


async def test_delivery_ack_unknown_alert_returns_404(
    api_client: httpx.AsyncClient, operator_headers: dict[str, str]
) -> None:
    response = await api_client.post(
        f"/api/v1/alerts/{uuid.uuid4()}/deliveries/discord",
        json={"status": "delivered"},
        headers=operator_headers,
    )
    assert response.status_code == 404


async def test_pending_to_delivered_is_terminal_and_idempotent(
    api_client: httpx.AsyncClient, session_factory: Factory, operator_headers: dict[str, str]
) -> None:
    alert = await _alerted_listing(session_factory)
    url = f"/api/v1/alerts/{alert.alert_id}/deliveries/discord"

    delivered = await api_client.post(url, json={"status": "delivered"}, headers=operator_headers)
    assert delivered.status_code == 200
    body = delivered.json()
    assert (body["channel"], body["status"], body["attempt_count"]) == ("discord", "delivered", 1)
    assert body["delivered_at"] is not None
    assert body["last_error"] is None

    again = await api_client.post(url, json={"status": "delivered"}, headers=operator_headers)
    late_failure = await api_client.post(
        url, json={"status": "failed", "error_message": "late"}, headers=operator_headers
    )
    assert again.status_code == 200
    assert again.json() == body
    assert late_failure.json() == body


async def test_pending_to_failed_to_delivered_retry(
    api_client: httpx.AsyncClient, session_factory: Factory, operator_headers: dict[str, str]
) -> None:
    alert = await _alerted_listing(session_factory)
    url = f"/api/v1/alerts/{alert.alert_id}/deliveries/telegram"

    failed = await api_client.post(
        url, json={"status": "failed", "error_message": "Bot API 502"}, headers=operator_headers
    )
    assert failed.status_code == 200
    assert (failed.json()["status"], failed.json()["attempt_count"]) == ("failed", 1)
    assert failed.json()["last_error"] == "Bot API 502"
    assert failed.json()["delivered_at"] is None

    delivered = await api_client.post(url, json={"status": "delivered"}, headers=operator_headers)
    body = delivered.json()
    assert (body["status"], body["attempt_count"], body["last_error"]) == ("delivered", 2, None)
    assert body["delivered_at"] is not None


async def test_failed_ack_persists_a_sanitized_last_error(
    api_client: httpx.AsyncClient, session_factory: Factory, operator_headers: dict[str, str]
) -> None:
    alert = await _alerted_listing(session_factory)
    url = f"/api/v1/alerts/{alert.alert_id}/deliveries/discord"
    webhook = "https://discord.com/api/webhooks/123456789012345678/AbCdEfGhIjKl_MnOpQr-StUv"
    bot_token = "123456789:AAH-abcdefghijklmnopqrstuvwxyz_0123"
    raw = (
        f"POST {webhook} failed\r\nAuthorization: Bearer op-secret-token\n"
        f"via https://api.telegram.org/bot{bot_token}/sendMessage\x1b[0m " + "z" * 400
    )

    failed = await api_client.post(
        url, json={"status": "failed", "error_message": raw}, headers=operator_headers
    )

    assert failed.status_code == 200
    last_error = failed.json()["last_error"]
    assert last_error.startswith(
        "POST [REDACTED_DISCORD_WEBHOOK] failed Authorization: Bearer [REDACTED] "
        "via https://api.telegram.org/bot[REDACTED_BOT_TOKEN]/sendMessage [0m z"
    )
    assert len(last_error) == 200
    for secret in (webhook, "op-secret-token", bot_token, "\n", "\r", "\x1b"):
        assert secret not in last_error

    public = await api_client.get("/api/v1/alerts")
    (entry,) = public.json()
    persisted = {d["channel"]: d["last_error"] for d in entry["deliveries"]}
    assert persisted["discord"] == last_error


async def test_failed_ack_with_blank_error_message_stores_null(
    api_client: httpx.AsyncClient, session_factory: Factory, operator_headers: dict[str, str]
) -> None:
    alert = await _alerted_listing(session_factory)
    url = f"/api/v1/alerts/{alert.alert_id}/deliveries/telegram"

    failed = await api_client.post(
        url, json={"status": "failed", "error_message": " \r\n\t "}, headers=operator_headers
    )

    assert failed.status_code == 200
    assert (failed.json()["status"], failed.json()["last_error"]) == ("failed", None)


async def test_delivery_ack_rejects_invalid_body(
    api_client: httpx.AsyncClient, session_factory: Factory, operator_headers: dict[str, str]
) -> None:
    alert = await _alerted_listing(session_factory)
    url = f"/api/v1/alerts/{alert.alert_id}/deliveries/discord"

    for body in ({"status": "pending"}, {"status": "failed", "error_message": "x" * 1001}, {}):
        response = await api_client.post(url, json=body, headers=operator_headers)
        assert response.status_code == 422


# --------------------------------------------------------------------------- retry backoff (US4)

BACKOFF_SCHEDULE = [
    timedelta(minutes=5),
    timedelta(minutes=30),
    timedelta(hours=2),
    timedelta(hours=6),
]


async def _fail(
    client: httpx.AsyncClient,
    headers: dict[str, str],
    alert_id: uuid.UUID | None,
    channel: str = "telegram",
    message: str = "Telegram Bot API HTTP 400 (error_code=400)",
) -> dict[str, Any]:
    response = await client.post(
        f"/api/v1/alerts/{alert_id}/deliveries/{channel}",
        json={"status": "failed", "error_message": message},
        headers=headers,
    )
    assert response.status_code == 200, response.text
    body: dict[str, Any] = response.json()
    return body


async def _pending_ids(client: httpx.AsyncClient, **params: Any) -> list[str]:
    response = await client.get("/api/v1/alerts/pending", params=params)
    assert response.status_code == 200, response.text
    return [alert["id"] for alert in response.json()]


async def test_delivery_response_exposes_retry_governance_fields(
    api_client: httpx.AsyncClient, session_factory: Factory, operator_headers: dict[str, str]
) -> None:
    alert = await _alerted_listing(session_factory)

    (entry,) = (await api_client.get("/api/v1/alerts")).json()
    for delivery in entry["deliveries"]:
        assert uuid.UUID(delivery["id"])
        assert delivery["max_attempts"] == 5
        assert delivery["next_retry_at"] is None
        assert datetime.fromisoformat(delivery["updated_at"])

    body = await _fail(api_client, operator_headers, alert.alert_id)
    assert set(body) >= {"id", "max_attempts", "next_retry_at", "updated_at"}


async def test_failed_acks_back_off_5m_30m_2h_6h_then_dead_letter(
    api_client: httpx.AsyncClient, session_factory: Factory, operator_headers: dict[str, str]
) -> None:
    alert = await _alerted_listing(session_factory)
    # Discord succeeds, so only the telegram delivery keeps the alert dispatchable.
    await api_client.post(
        f"/api/v1/alerts/{alert.alert_id}/deliveries/discord",
        json={"status": "delivered"},
        headers=operator_headers,
    )

    for attempt, backoff in enumerate(BACKOFF_SCHEDULE, start=1):
        body = await _fail(api_client, operator_headers, alert.alert_id)

        assert (body["status"], body["attempt_count"]) == ("failed", attempt)
        assert body["last_error"] == "Telegram Bot API HTTP 400 (error_code=400)"
        next_retry_at = datetime.fromisoformat(body["next_retry_at"])
        assert next_retry_at - datetime.fromisoformat(body["updated_at"]) == backoff
        row = await _delivery_row(session_factory, alert.alert_id, "telegram")
        assert row.next_retry_at - row.updated_at == backoff
        assert row.next_retry_at > row.db_now
        # Still backing off: the alert is not polled again until next_retry_at.
        assert str(alert.alert_id) not in await _pending_ids(api_client)

        await _make_retry_due(session_factory, alert.alert_id)
        assert await _pending_ids(api_client) == [str(alert.alert_id)]

    dead = await _fail(api_client, operator_headers, alert.alert_id, message="HTTP 403")

    assert (dead["status"], dead["attempt_count"], dead["next_retry_at"]) == (
        "dead_letter",
        5,
        None,
    )
    assert dead["last_error"] == "HTTP 403"
    assert dead["delivered_at"] is None
    assert await _pending_ids(api_client) == []
    assert await _pending_ids(api_client, max_attempts=20) == []


async def test_acks_on_dead_letter_are_idempotent_no_ops(
    api_client: httpx.AsyncClient, session_factory: Factory, operator_headers: dict[str, str]
) -> None:
    alert = await _alerted_listing(session_factory)
    for _ in range(5):
        dead = await _fail(api_client, operator_headers, alert.alert_id)
    assert dead["status"] == "dead_letter"
    url = f"/api/v1/alerts/{alert.alert_id}/deliveries/telegram"

    late_success = await api_client.post(
        url, json={"status": "delivered"}, headers=operator_headers
    )
    late_failure = await _fail(api_client, operator_headers, alert.alert_id, message="other")

    assert late_success.status_code == 200
    assert late_success.json() == dead
    assert late_failure == dead
    row = await _delivery_row(session_factory, alert.alert_id, "telegram")
    assert (row.status, row.attempt_count, row.next_retry_at) == ("dead_letter", 5, None)


async def test_custom_max_attempts_dead_letters_at_that_attempt(
    api_client: httpx.AsyncClient, session_factory: Factory, operator_headers: dict[str, str]
) -> None:
    alert = await _alerted_listing(session_factory)
    async with session_factory() as session, session.begin():
        await session.execute(
            text("UPDATE alert_deliveries SET max_attempts = 2 WHERE alert_id = :alert_id"),
            {"alert_id": alert.alert_id},
        )

    first = await _fail(api_client, operator_headers, alert.alert_id)
    second = await _fail(api_client, operator_headers, alert.alert_id)

    assert (first["status"], first["max_attempts"]) == ("failed", 2)
    assert (second["status"], second["attempt_count"], second["next_retry_at"]) == (
        "dead_letter",
        2,
        None,
    )


async def test_backoff_beyond_the_fourth_attempt_is_capped_at_six_hours(
    api_client: httpx.AsyncClient, session_factory: Factory, operator_headers: dict[str, str]
) -> None:
    alert = await _alerted_listing(session_factory)
    async with session_factory() as session, session.begin():
        await session.execute(
            text("UPDATE alert_deliveries SET max_attempts = 7 WHERE alert_id = :alert_id"),
            {"alert_id": alert.alert_id},
        )

    for _ in range(6):
        body = await _fail(api_client, operator_headers, alert.alert_id)

    assert (body["status"], body["attempt_count"]) == ("failed", 6)
    delay = datetime.fromisoformat(body["next_retry_at"]) - datetime.fromisoformat(
        body["updated_at"]
    )
    assert delay == timedelta(hours=6)


async def test_delivered_after_failure_clears_next_retry_at(
    api_client: httpx.AsyncClient, session_factory: Factory, operator_headers: dict[str, str]
) -> None:
    alert = await _alerted_listing(session_factory)
    await _fail(api_client, operator_headers, alert.alert_id)

    delivered = await api_client.post(
        f"/api/v1/alerts/{alert.alert_id}/deliveries/telegram",
        json={"status": "delivered"},
        headers=operator_headers,
    )

    body = delivered.json()
    assert (body["status"], body["attempt_count"], body["next_retry_at"]) == ("delivered", 2, None)
    assert body["last_error"] is None
    assert body["delivered_at"] is not None


async def test_pending_skips_exhausted_or_dead_letter_deliveries_even_without_backoff(
    api_client: httpx.AsyncClient, session_factory: Factory
) -> None:
    exhausted = await _alerted_listing(session_factory, "Exhausted")
    dead = await _alerted_listing(session_factory, "Dead")
    fresh = await _alerted_listing(session_factory, "Fresh")
    async with session_factory() as session, session.begin():
        # Legacy Phase 1 rows: failed at the cap without next_retry_at.
        await session.execute(
            text(
                "UPDATE alert_deliveries SET status = 'failed', attempt_count = 5 "
                "WHERE alert_id = :alert_id"
            ),
            {"alert_id": exhausted.alert_id},
        )
        await session.execute(
            text(
                "UPDATE alert_deliveries SET status = 'dead_letter', attempt_count = 1 "
                "WHERE alert_id = :alert_id"
            ),
            {"alert_id": dead.alert_id},
        )

    assert await _pending_ids(api_client) == [str(fresh.alert_id)]
    # The query-side cap can only lower the per-row max_attempts, never raise it.
    assert await _pending_ids(api_client, max_attempts=20) == [str(fresh.alert_id)]


async def test_failing_older_alerts_do_not_block_newer_alerts(
    api_client: httpx.AsyncClient, session_factory: Factory, operator_headers: dict[str, str]
) -> None:
    """SC-005: 20 persistently failing older alerts never delay a newly generated alert."""
    older = [await _alerted_listing(session_factory, f"Old {index}") for index in range(20)]
    for result in older:
        for channel in ("discord", "telegram"):
            await _fail(api_client, operator_headers, result.alert_id, channel, "HTTP 502")
    newer = await _alerted_listing(session_factory, "New")

    response = await api_client.get("/api/v1/alerts/pending", params={"limit": 20})

    assert response.status_code == 200
    (entry,) = response.json()
    assert entry["id"] == str(newer.alert_id)
    assert sorted(d["channel"] for d in entry["deliveries"]) == ["discord", "telegram"]

    # The next 30-minute poll comes after the 5-minute backoff, so the 20 older alerts are due
    # again; the never-attempted alert must still be served first (SC-005), then the retries
    # oldest-first.
    for result in older:
        await _make_retry_due(session_factory, result.alert_id)
    assert await _pending_ids(api_client, limit=20) == [
        str(newer.alert_id),
        *(str(r.alert_id) for r in older[:19]),
    ]


async def test_pending_serves_fewer_attempted_alerts_before_older_retries(
    api_client: httpx.AsyncClient, session_factory: Factory, operator_headers: dict[str, str]
) -> None:
    """Within the limit, alerts are ordered by their least-attempted dispatchable delivery."""
    twice = await _alerted_listing(session_factory, "Failed twice")
    once = await _alerted_listing(session_factory, "Failed once")
    fresh = await _alerted_listing(session_factory, "Fresh")
    for _ in range(2):
        await _fail(api_client, operator_headers, twice.alert_id, "discord")
        await _fail(api_client, operator_headers, twice.alert_id, "telegram")
    await _fail(api_client, operator_headers, once.alert_id, "discord")
    await _fail(api_client, operator_headers, once.alert_id, "telegram")
    for result in (twice, once):
        await _make_retry_due(session_factory, result.alert_id)

    assert await _pending_ids(api_client) == [
        str(fresh.alert_id),  # never attempted
        str(once.alert_id),  # 1 failed attempt per channel
        str(twice.alert_id),  # 2 failed attempts per channel
    ]
    assert await _pending_ids(api_client, limit=1) == [str(fresh.alert_id)]
