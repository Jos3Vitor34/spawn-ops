"""PostgreSQL 16 integration tests for the OIDC-protected Pub/Sub push endpoint (T028, US2).

Status codes drive Pub/Sub delivery semantics: ``2xx`` acks, ``422`` is a permanent rejection
(retried up to ``max_delivery_attempts = 5`` then dead-lettered), and ``503`` is transient.
"""

from __future__ import annotations

import base64
import io
import json
import uuid
from collections.abc import AsyncIterator, Callable
from datetime import UTC, datetime, timedelta
from typing import Any

import httpx
import pytest
import pytest_asyncio
from sqlalchemy import func, select
from sqlalchemy.exc import OperationalError
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, async_sessionmaker

from spawnops_analytics.api.routes import ingestion
from spawnops_analytics.core.logging import configure_logging
from spawnops_analytics.db.models import (
    AlertDelivery,
    PriceAlert,
    PriceSnapshot,
    StorefrontListing,
    TrackedGame,
)
from spawnops_analytics.main import create_app

pytestmark = pytest.mark.integration

Factory = async_sessionmaker[AsyncSession]
PATH = "/internal/pubsub/price-collected"
T0 = datetime(2026, 11, 23, 12, 0, tzinfo=UTC)
TRACE_ID = "run-20261123T120000Z-7a9c1e2b"


@pytest_asyncio.fixture(loop_scope="session")
async def push_client(
    clean_db: AsyncEngine,
    session_factory: Factory,
    make_settings: Callable[..., Any],
    google_oidc: Any,
) -> AsyncIterator[httpx.AsyncClient]:
    settings = make_settings(
        pubsub_oidc_verify=True,
        pubsub_oidc_audience=google_oidc.audience,
        pubsub_push_sa_email=google_oidc.sa_email,
    )
    app = create_app(settings, session_factory=session_factory)
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://testserver") as client:
        yield client


async def _listing(factory: Factory, *, status: str = "active") -> StorefrontListing:
    async with factory() as session, session.begin():
        game = TrackedGame(title="Elden Ring")
        session.add(game)
        await session.flush()
        listing = StorefrontListing(
            game_id=game.id,
            storefront="steam",
            external_id="1245620",
            store_url="https://store.steampowered.com/app/1245620/",
            currency="BRL",
            status=status,
        )
        session.add(listing)
    return listing


def _event(listing: StorefrontListing, minute: int = 0, **overrides: Any) -> dict[str, Any]:
    return {
        "schema_version": "1.0",
        "event_id": str(uuid.uuid4()),
        "trace_id": TRACE_ID,
        "listing_id": str(listing.id),
        "storefront": "steam",
        "external_id": "1245620",
        "currency": "BRL",
        "base_price_cents": 24990,
        "final_price_cents": 12495,
        "discount_percent": 50,
        "availability": "available",
        "store_url": "https://store.steampowered.com/app/1245620/",
        "collected_at": (T0 + timedelta(minutes=minute)).isoformat().replace("+00:00", "Z"),
        **overrides,
    }


def _envelope(payload: bytes | str, **message: Any) -> dict[str, Any]:
    raw = payload if isinstance(payload, bytes) else payload.encode()
    return {
        "message": {
            "data": base64.b64encode(raw).decode(),
            "messageId": "1234567890",
            "publishTime": "2026-11-23T12:00:15Z",
            "attributes": {"trace_id": TRACE_ID},
            **message,
        },
        "subscription": "projects/spawnops-test/subscriptions/raw-game-prices-push",
        "deliveryAttempt": 1,
    }


def _push_body(event: dict[str, Any]) -> dict[str, Any]:
    return _envelope(json.dumps(event))


async def _count(factory: Factory, model: type[Any]) -> int:
    async with factory() as session:
        return int(await session.scalar(select(func.count()).select_from(model)) or 0)


# --------------------------------------------------------------------------- auth


@pytest.mark.parametrize(
    "header_factory",
    [
        pytest.param(lambda oidc: {}, id="missing"),
        pytest.param(lambda oidc: oidc.headers(aud="https://other.run.app/x"), id="audience"),
        pytest.param(
            lambda oidc: oidc.headers(email="intruder@x.iam.gserviceaccount.com"),
            id="service-account",
        ),
        pytest.param(lambda oidc: {"Authorization": "Bearer garbage"}, id="garbage"),
    ],
)
async def test_invalid_or_missing_oidc_token_returns_401_without_writes(
    push_client: httpx.AsyncClient,
    session_factory: Factory,
    google_oidc: Any,
    header_factory: Any,
) -> None:
    listing = await _listing(session_factory)

    response = await push_client.post(
        PATH, json=_push_body(_event(listing)), headers=header_factory(google_oidc)
    )

    assert response.status_code == 401
    assert await _count(session_factory, PriceSnapshot) == 0


async def test_oidc_is_checked_before_payload_validation(
    push_client: httpx.AsyncClient,
) -> None:
    response = await push_client.post(PATH, json={"not": "an envelope"})
    assert response.status_code == 401


# --------------------------------------------------------------------------- happy path


async def test_valid_event_creates_snapshot_alert_and_pending_deliveries(
    push_client: httpx.AsyncClient, session_factory: Factory, google_oidc: Any
) -> None:
    listing = await _listing(session_factory)
    event = _event(listing)

    response = await push_client.post(PATH, json=_push_body(event), headers=google_oidc.headers())

    assert response.status_code == 200
    assert response.json() == {"result": "recorded", "event_id": event["event_id"]}
    assert await _count(session_factory, PriceSnapshot) == 1
    async with session_factory() as session:
        alert = (await session.scalars(select(PriceAlert))).one()
        deliveries = (await session.scalars(select(AlertDelivery))).all()
    assert alert.triggered_rules == ["major_discount_drop"]
    assert sorted((d.channel, d.status) for d in deliveries) == [
        ("discord", "pending"),
        ("telegram", "pending"),
    ]


async def test_duplicate_event_id_is_absorbed_with_200(
    push_client: httpx.AsyncClient, session_factory: Factory, google_oidc: Any
) -> None:
    listing = await _listing(session_factory)
    body = _push_body(_event(listing))

    responses = [
        await push_client.post(PATH, json=body, headers=google_oidc.headers()) for _ in range(3)
    ]

    assert [r.status_code for r in responses] == [200, 200, 200]
    assert [r.json()["result"] for r in responses] == ["recorded", "duplicate", "duplicate"]
    assert await _count(session_factory, PriceSnapshot) == 1
    assert await _count(session_factory, PriceAlert) == 1


async def test_out_of_order_event_is_acknowledged_without_alert(
    push_client: httpx.AsyncClient, session_factory: Factory, google_oidc: Any
) -> None:
    listing = await _listing(session_factory)
    full_price = {"final_price_cents": 24990, "discount_percent": 0}
    await push_client.post(
        PATH, json=_push_body(_event(listing, 10, **full_price)), headers=google_oidc.headers()
    )

    response = await push_client.post(
        PATH, json=_push_body(_event(listing, 5)), headers=google_oidc.headers()
    )

    assert response.status_code == 200
    assert response.json()["result"] == "out_of_order"
    assert await _count(session_factory, PriceSnapshot) == 2
    assert await _count(session_factory, PriceAlert) == 0


async def test_paused_listing_event_is_acknowledged_without_alert(
    push_client: httpx.AsyncClient, session_factory: Factory, google_oidc: Any
) -> None:
    listing = await _listing(session_factory, status="paused")

    response = await push_client.post(
        PATH, json=_push_body(_event(listing)), headers=google_oidc.headers()
    )

    assert response.status_code == 200
    assert response.json()["result"] == "monitoring_paused"
    assert await _count(session_factory, PriceSnapshot) == 1
    assert await _count(session_factory, PriceAlert) == 0


# --------------------------------------------------------------------------- permanent rejections


@pytest.mark.parametrize(
    "body_factory",
    [
        pytest.param(lambda listing: {"subscription": "s"}, id="missing-message"),
        pytest.param(
            lambda listing: {"message": {"messageId": "1"}, "subscription": "s"}, id="missing-data"
        ),
        pytest.param(lambda listing: _envelope("x", data="%%%not-base64%%%"), id="bad-base64"),
        pytest.param(lambda listing: _envelope(b"{not json"), id="malformed-json"),
        pytest.param(lambda listing: _envelope(b"\xff\xfe"), id="non-utf8"),
        pytest.param(lambda listing: _envelope(b"[1, 2]"), id="json-not-object"),
        pytest.param(
            lambda listing: _push_body(_event(listing, base_price_cents=-1)), id="negative-price"
        ),
        pytest.param(
            lambda listing: _push_body(_event(listing, final_price_cents=12495.0)), id="float-price"
        ),
        pytest.param(
            lambda listing: _push_body(_event(listing, discount_percent=40)),
            id="inconsistent-discount",
        ),
        pytest.param(
            lambda listing: _push_body(_event(listing, external_id="12\x0045")), id="nul-character"
        ),
        pytest.param(
            lambda listing: _push_body(_event(listing, listing_id=str(uuid.uuid4()))),
            id="unknown-listing",
        ),
        pytest.param(
            lambda listing: _push_body(_event(listing, currency="USD")), id="currency-mismatch"
        ),
        pytest.param(
            lambda listing: _push_body(_event(listing, storefront="gog")), id="storefront-mismatch"
        ),
        pytest.param(
            lambda listing: _push_body(_event(listing, external_id="999")),
            id="external-id-mismatch",
        ),
    ],
)
async def test_permanently_invalid_messages_return_422_without_writes(
    push_client: httpx.AsyncClient,
    session_factory: Factory,
    google_oidc: Any,
    body_factory: Any,
) -> None:
    listing = await _listing(session_factory)

    response = await push_client.post(
        PATH, json=body_factory(listing), headers=google_oidc.headers()
    )

    assert response.status_code == 422, response.text
    assert await _count(session_factory, PriceSnapshot) == 0
    assert "Traceback" not in response.text


async def test_rejection_detail_does_not_echo_payload_values(
    push_client: httpx.AsyncClient, session_factory: Factory, google_oidc: Any
) -> None:
    listing = await _listing(session_factory)
    secret_like = "external-id-that-must-not-be-echoed"

    response = await push_client.post(
        PATH,
        json=_push_body(_event(listing, external_id=secret_like)),
        headers=google_oidc.headers(),
    )

    assert response.status_code == 422
    assert secret_like not in response.text


# --------------------------------------------------------------------------- transient errors


async def test_transient_database_error_returns_503_without_details(
    push_client: httpx.AsyncClient,
    session_factory: Factory,
    google_oidc: Any,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    listing = await _listing(session_factory)

    async def broken(*_args: Any, **_kwargs: Any) -> Any:
        raise OperationalError(
            "SELECT 1", {}, ConnectionResetError("password=hunter2 connection reset")
        )

    monkeypatch.setattr(ingestion, "process_price_event", broken)
    response = await push_client.post(
        PATH, json=_push_body(_event(listing)), headers=google_oidc.headers()
    )

    assert response.status_code == 503
    assert response.json() == {"detail": "Service Unavailable"}
    assert "hunter2" not in response.text


# --------------------------------------------------------------------------- observability


async def test_logs_are_json_with_trace_id_event_id_and_severity(
    push_client: httpx.AsyncClient, session_factory: Factory, google_oidc: Any
) -> None:
    stream = io.StringIO()
    configure_logging(level="INFO", stream=stream)
    listing = await _listing(session_factory)
    event = _event(listing)

    response = await push_client.post(PATH, json=_push_body(event), headers=google_oidc.headers())

    assert response.status_code == 200
    entries = [json.loads(line) for line in stream.getvalue().splitlines() if line]
    recorded = [e for e in entries if e["event"] == "price_snapshot_recorded"]
    assert len(recorded) == 1
    assert recorded[0]["trace_id"] == TRACE_ID
    assert recorded[0]["event_id"] == event["event_id"]
    assert recorded[0]["severity"] == "INFO"
    processed = [e for e in entries if e["event"] == "pubsub_message_processed"]
    assert processed
    assert processed[0]["trace_id"] == TRACE_ID
    assert processed[0]["event_id"] == event["event_id"]
    assert all(google_oidc.token() not in line for line in stream.getvalue().splitlines())


async def test_rejected_message_logs_trace_id_from_attributes(
    push_client: httpx.AsyncClient, session_factory: Factory, google_oidc: Any
) -> None:
    stream = io.StringIO()
    configure_logging(level="INFO", stream=stream)

    response = await push_client.post(
        PATH, json=_envelope(b"{not json"), headers=google_oidc.headers()
    )

    assert response.status_code == 422
    entries = [json.loads(line) for line in stream.getvalue().splitlines() if line]
    rejected = [e for e in entries if e["event"] == "pubsub_message_rejected"]
    assert len(rejected) == 1
    assert rejected[0]["trace_id"] == TRACE_ID
    assert rejected[0]["severity"] == "WARNING"
    assert rejected[0]["message_id"] == "1234567890"


async def test_unreachable_database_returns_503(
    session_factory: Factory, make_settings: Callable[..., Any], clean_db: AsyncEngine
) -> None:
    from spawnops_analytics.db.base import create_engine, create_session_factory  # noqa: PLC0415

    listing = await _listing(session_factory)
    engine = create_engine("postgresql+asyncpg://u:p@127.0.0.1:1/spawnops_test")
    app = create_app(make_settings(), session_factory=create_session_factory(engine))
    transport = httpx.ASGITransport(app=app)
    try:
        async with httpx.AsyncClient(transport=transport, base_url="http://testserver") as client:
            response = await client.post(PATH, json=_push_body(_event(listing)))
    finally:
        await engine.dispose()

    assert response.status_code == 503
    assert response.json() == {"detail": "Service Unavailable"}


# --------------------------------------------------------------------------- future collected_at


@pytest_asyncio.fixture(loop_scope="session")
async def frozen_push_client(
    clean_db: AsyncEngine, session_factory: Factory, make_settings: Callable[..., Any]
) -> AsyncIterator[httpx.AsyncClient]:
    app = create_app(make_settings(), session_factory=session_factory, clock=lambda: T0)
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://testserver") as client:
        yield client


async def test_future_collected_at_returns_422_without_writes(
    frozen_push_client: httpx.AsyncClient, session_factory: Factory
) -> None:
    listing = await _listing(session_factory)
    event = _event(listing, collected_at=(T0 + timedelta(minutes=5, seconds=1)).isoformat())

    response = await frozen_push_client.post(PATH, json=_push_body(event))

    assert response.status_code == 422, response.text
    assert response.json()["detail"]["reason"] == "future_collected_at"
    assert await _count(session_factory, PriceSnapshot) == 0


async def test_collected_at_at_skew_tolerance_is_accepted(
    frozen_push_client: httpx.AsyncClient, session_factory: Factory
) -> None:
    listing = await _listing(session_factory)
    event = _event(listing, minute=5)

    response = await frozen_push_client.post(PATH, json=_push_body(event))

    assert response.status_code == 200, response.text
    assert response.json()["result"] == "recorded"
