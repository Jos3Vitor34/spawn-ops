"""Unit tests for strict Pydantic v2 schemas: integer cents and ISO 4217 currency (T015).

Validation is exercised in both JSON mode (Pub/Sub ``message.data``) and Python mode
(FastAPI request bodies are parsed to Python objects before validation).
"""

from __future__ import annotations

import json
import uuid
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Literal, get_args

import pytest
from pydantic import BaseModel, TypeAdapter, ValidationError

from spawnops_analytics.schemas import common
from spawnops_analytics.schemas.catalog import (
    CreateGameRequest,
    CreateListingRequest,
    StorefrontListingResponse,
    TrackedGameResponse,
    UpdateListingRequest,
)
from spawnops_analytics.schemas.common import PG_INTEGER_MAX
from spawnops_analytics.schemas.deals import (
    AlertDeliveryResponse,
    CurrencyDealsGroup,
    DeliveryAckRequest,
    PriceAlertResponse,
    PriceSnapshotResponse,
)
from spawnops_analytics.schemas.events import (
    ActiveListingsManifest,
    PriceCollectedEvent,
    PubSubPushEnvelope,
)

CONTRACTS = Path(__file__).resolve().parents[4] / "specs" / "001-game-price-radar" / "contracts"
EVENT_SCHEMA = json.loads((CONTRACTS / "pubsub-raw-game-prices.schema.json").read_text("utf-8"))
MANIFEST_SCHEMA = json.loads((CONTRACTS / "catalog-manifest.schema.json").read_text("utf-8"))

Mode = Literal["json", "python"]
MODES: tuple[Mode, ...] = ("json", "python")


def _validate(model: type[BaseModel], payload: dict[str, Any], mode: Mode) -> BaseModel:
    if mode == "json":
        return model.model_validate_json(json.dumps(payload))
    return model.model_validate(payload)


def _event(**overrides: Any) -> dict[str, Any]:
    return {**EVENT_SCHEMA["examples"][0], **overrides}


# --------------------------------------------------------------------------- PriceCollectedEvent


@pytest.mark.parametrize("mode", MODES)
def test_contract_example_event_is_accepted(mode: Mode) -> None:
    event = _validate(PriceCollectedEvent, _event(), mode)

    assert isinstance(event, PriceCollectedEvent)
    assert event.event_id == uuid.UUID("3f8a4b2c-9d1e-4f7a-8b2e-1c5d6e7f8a9b")
    assert event.base_price_cents == 24990
    assert type(event.final_price_cents) is int
    assert event.collected_at == datetime(2026, 11, 23, 12, 0, 14, tzinfo=UTC)


def test_event_fields_match_json_schema_contract_exactly() -> None:
    assert set(PriceCollectedEvent.model_fields) == set(EVENT_SCHEMA["properties"])
    required = {n for n, f in PriceCollectedEvent.model_fields.items() if f.is_required()}
    assert required == set(EVENT_SCHEMA["required"])


@pytest.mark.parametrize("mode", MODES)
@pytest.mark.parametrize(
    "overrides",
    [
        pytest.param({"base_price_cents": 99.90}, id="float-base"),
        pytest.param({"final_price_cents": 99.90}, id="float-final"),
        pytest.param({"final_price_cents": 12495.0}, id="integral-float"),
        pytest.param({"final_price_cents": "12495"}, id="numeric-string"),
        pytest.param({"final_price_cents": True}, id="bool"),
        pytest.param({"discount_percent": 50.0}, id="float-discount"),
        pytest.param({"base_price_cents": -1, "final_price_cents": -1}, id="negative"),
        pytest.param({"final_price_cents": 24991}, id="final-gt-base"),
        pytest.param({"currency": "br"}, id="currency-br"),
        pytest.param({"currency": "USDT"}, id="currency-usdt"),
        pytest.param({"currency": "usd"}, id="currency-lowercase"),
        pytest.param({"event_id": "not-a-uuid"}, id="event-id-garbage"),
        pytest.param({"event_id": "6ba7b810-9dad-11d1-80b4-00c04fd430c8"}, id="event-id-v1"),
        pytest.param({"event_id": "3F8A4B2C-9D1E-4F7A-8B2E-1C5D6E7F8A9B"}, id="event-id-upper"),
        pytest.param({"discount_percent": 101}, id="discount-101"),
        pytest.param({"discount_percent": -1}, id="discount-negative"),
        pytest.param({"schema_version": "2.0"}, id="schema-version"),
        pytest.param({"storefront": "amazon"}, id="storefront"),
        pytest.param({"availability": "sold_out"}, id="availability"),
        pytest.param({"collected_at": "2026-11-23T12:00:14"}, id="naive-timestamp"),
        pytest.param({"trace_id": "short"}, id="trace-id-short"),
        pytest.param({"store_url": "not a url"}, id="url-garbage"),
        pytest.param({"store_url": "javascript:alert(1)"}, id="url-non-http"),
        pytest.param({"store_url": "https://x.dev/" + "a" * 2048}, id="url-too-long"),
        pytest.param({"unexpected": "field"}, id="additional-property"),
    ],
)
def test_invalid_events_are_rejected(mode: Mode, overrides: dict[str, Any]) -> None:
    with pytest.raises(ValidationError):
        _validate(PriceCollectedEvent, _event(**overrides), mode)


@pytest.mark.parametrize("field", EVENT_SCHEMA["required"])
def test_missing_required_event_field_is_rejected(field: str) -> None:
    payload = _event()
    del payload[field]
    with pytest.raises(ValidationError):
        PriceCollectedEvent.model_validate_json(json.dumps(payload))


@pytest.mark.parametrize(
    ("base", "final", "discount"),
    [(0, 0, 0), (24990, 0, 100)],
    ids=["free-to-play-or-unavailable-sentinel", "giveaway"],
)
def test_zero_price_edge_cases_are_valid(base: int, final: int, discount: int) -> None:
    event = PriceCollectedEvent.model_validate_json(
        json.dumps(
            _event(base_price_cents=base, final_price_cents=final, discount_percent=discount)
        )
    )
    assert (event.base_price_cents, event.final_price_cents) == (base, final)


# CR-001 (T063): discount_percent must be consistent with base/final using integer-only bounds
# floor = savings * 100 // base, ceil = (savings * 100 + base - 1) // base.


@pytest.mark.parametrize("mode", MODES)
@pytest.mark.parametrize(
    ("base", "final", "discount"),
    [
        pytest.param(0, 0, 0, id="free-to-play"),
        pytest.param(24990, 24990, 0, id="no-discount"),
        pytest.param(24990, 0, 100, id="giveaway"),
        pytest.param(24990, 12495, 50, id="exact-half"),
        pytest.param(999, 666, 33, id="floor-bound"),
        pytest.param(999, 666, 34, id="ceil-bound"),
        pytest.param(10000, 9999, 0, id="tiny-discount-floors-to-zero"),
        pytest.param(10000, 9999, 1, id="tiny-discount-ceils-to-one"),
        pytest.param(10000, 1, 100, id="near-giveaway-ceils-to-100"),
        pytest.param(PG_INTEGER_MAX, 1, 100, id="large-values-integer-only"),
    ],
)
def test_consistent_discount_percent_is_accepted(
    mode: Mode, base: int, final: int, discount: int
) -> None:
    payload = _event(base_price_cents=base, final_price_cents=final, discount_percent=discount)
    event = _validate(PriceCollectedEvent, payload, mode)
    assert isinstance(event, PriceCollectedEvent)
    assert event.discount_percent == discount


@pytest.mark.parametrize("mode", MODES)
@pytest.mark.parametrize(
    ("base", "final", "discount"),
    [
        pytest.param(0, 0, 5, id="zero-base-with-discount"),
        pytest.param(0, 0, 100, id="zero-base-claimed-giveaway"),
        pytest.param(24990, 24990, 1, id="no-savings-with-discount"),
        pytest.param(24990, 0, 99, id="giveaway-not-100"),
        pytest.param(24990, 12495, 49, id="below-floor"),
        pytest.param(24990, 12495, 51, id="above-ceil"),
        pytest.param(999, 666, 32, id="below-floor-inexact"),
        pytest.param(999, 666, 35, id="above-ceil-inexact"),
        pytest.param(10000, 1, 98, id="near-giveaway-below-floor"),
    ],
)
def test_inconsistent_discount_percent_is_rejected(
    mode: Mode, base: int, final: int, discount: int
) -> None:
    payload = _event(base_price_cents=base, final_price_cents=final, discount_percent=discount)
    with pytest.raises(ValidationError, match="discount_percent"):
        _validate(PriceCollectedEvent, payload, mode)


# --------------------------------------------------------------------------- manifest & envelope


def _manifest(**listing_overrides: Any) -> dict[str, Any]:
    return {
        "schema_version": "1.0",
        "generated_at": "2026-11-23T12:00:00Z",
        "listings": [
            {
                "listing_id": "a1b2c3d4-e5f6-47a8-9b0c-1d2e3f4a5b6c",
                "storefront": "gog",
                "external_id": "1207658924",
                "currency": "USD",
                "store_url": "https://www.gog.com/en/game/the_witcher_3",
                **listing_overrides,
            }
        ],
    }


def test_manifest_fields_match_json_schema_contract() -> None:
    assert set(ActiveListingsManifest.model_fields) == set(MANIFEST_SCHEMA["properties"])
    item_schema = MANIFEST_SCHEMA["properties"]["listings"]["items"]
    item_model = ActiveListingsManifest.model_fields["listings"].annotation.__args__[0]  # type: ignore[union-attr]
    assert set(item_model.model_fields) == set(item_schema["properties"])


@pytest.mark.parametrize("mode", MODES)
def test_valid_manifest_is_accepted(mode: Mode) -> None:
    manifest = _validate(ActiveListingsManifest, _manifest(), mode)
    assert isinstance(manifest, ActiveListingsManifest)
    assert manifest.listings[0].currency == "USD"


@pytest.mark.parametrize(
    "overrides",
    [{"currency": "us"}, {"storefront": "steamy"}, {"external_id": ""}, {"extra": 1}],
)
def test_invalid_manifest_listing_is_rejected(overrides: dict[str, Any]) -> None:
    with pytest.raises(ValidationError):
        ActiveListingsManifest.model_validate_json(json.dumps(_manifest(**overrides)))


def test_pubsub_push_envelope_accepts_real_push_payload() -> None:
    payload = {
        "message": {
            "data": "eyJmb28iOiAiYmFyIn0=",
            "messageId": "1234567890",
            "message_id": "1234567890",
            "publishTime": "2026-11-23T12:00:15.123Z",
            "attributes": {"trace_id": "run-20261123T120000Z-7a9c1e2b"},
        },
        "subscription": "projects/spawnops/subscriptions/raw-game-prices-push",
        "deliveryAttempt": 1,
    }
    envelope = PubSubPushEnvelope.model_validate_json(json.dumps(payload))

    assert envelope.message.message_id == "1234567890"
    assert envelope.message.attributes == {"trace_id": "run-20261123T120000Z-7a9c1e2b"}


@pytest.mark.parametrize("missing", ["data", "messageId"])
def test_pubsub_push_envelope_requires_data_and_message_id(missing: str) -> None:
    message = {"data": "e30=", "messageId": "1"}
    del message[missing]
    with pytest.raises(ValidationError):
        PubSubPushEnvelope.model_validate({"message": message, "subscription": "s"})


# --------------------------------------------------------------------------- catalog requests


def _listing(**overrides: Any) -> dict[str, Any]:
    return {
        "storefront": "steam",
        "external_id": "1245620",
        "store_url": "https://store.steampowered.com/app/1245620/",
        "currency": "BRL",
        **overrides,
    }


@pytest.mark.parametrize("mode", MODES)
def test_valid_create_game_request(mode: Mode) -> None:
    request = _validate(
        CreateGameRequest,
        {"title": "Elden Ring", "listings": [_listing(target_price_cents=9990)]},
        mode,
    )
    assert isinstance(request, CreateGameRequest)
    assert request.listings[0].target_price_cents == 9990


def test_create_game_listings_default_to_empty() -> None:
    assert CreateGameRequest.model_validate({"title": "Hades"}).listings == []


@pytest.mark.parametrize("mode", MODES)
@pytest.mark.parametrize(
    "payload",
    [
        pytest.param({"title": ""}, id="empty-title"),
        pytest.param({"title": "x" * 256}, id="long-title"),
        pytest.param({"title": "G", "extra": True}, id="additional-property"),
        pytest.param({"title": "G", "listings": [_listing(currency="br")]}, id="nested-currency"),
        pytest.param(
            {"title": "G", "listings": [_listing(target_price_cents=99.90)]}, id="nested-float"
        ),
    ],
)
def test_invalid_create_game_request(mode: Mode, payload: dict[str, Any]) -> None:
    with pytest.raises(ValidationError):
        _validate(CreateGameRequest, payload, mode)


@pytest.mark.parametrize("mode", MODES)
@pytest.mark.parametrize(
    "overrides",
    [
        pytest.param({"target_price_cents": 99.90}, id="float-target"),
        pytest.param({"target_price_cents": "9990"}, id="string-target"),
        pytest.param({"target_price_cents": -1}, id="negative-target"),
        pytest.param({"currency": "br"}, id="currency-br"),
        pytest.param({"currency": "USDT"}, id="currency-usdt"),
        pytest.param({"storefront": "itch"}, id="storefront"),
        pytest.param({"external_id": ""}, id="empty-external-id"),
        pytest.param({"external_id": "x" * 129}, id="long-external-id"),
        pytest.param({"store_url": "nope"}, id="url"),
        pytest.param({"discount_percent": 50}, id="additional-property"),
    ],
)
def test_invalid_create_listing_request(mode: Mode, overrides: dict[str, Any]) -> None:
    with pytest.raises(ValidationError):
        _validate(CreateListingRequest, _listing(**overrides), mode)


# Strict HTTPS per-storefront store_url allowlist (T036, FR-019, data-model.md §4.B).
ALLOWLISTED_URLS: dict[str, str] = {
    "steam": "https://store.steampowered.com/app/1245620/",
    "gog": "https://www.gog.com/en/game/the_witcher_3",
    "epic": "https://store.epicgames.com/p/hades",
}


@pytest.mark.parametrize("mode", MODES)
@pytest.mark.parametrize(("storefront", "url"), sorted(ALLOWLISTED_URLS.items()))
def test_create_listing_accepts_allowlisted_https_store_url(
    mode: Mode, storefront: str, url: str
) -> None:
    request = _validate(CreateListingRequest, _listing(storefront=storefront, store_url=url), mode)

    assert isinstance(request, CreateListingRequest)
    assert request.store_url == url


@pytest.mark.parametrize(
    "url",
    [
        pytest.param("HTTPS://store.steampowered.com/app/1/", id="uppercase-scheme"),
        pytest.param("https://Store.SteamPowered.com/app/1/", id="mixed-case-host"),
        pytest.param("https://store.steampowered.com/app/1/?l=brazilian#top", id="query"),
    ],
)
def test_create_listing_allowlist_is_case_insensitive_on_scheme_and_host(url: str) -> None:
    assert CreateListingRequest.model_validate(_listing(store_url=url)).store_url == url


@pytest.mark.parametrize(
    "url",
    [
        pytest.param("https://store.steampowered.com/app/1/Half.Life/", id="dot-in-segment"),
        pytest.param("https://store.steampowered.com/app/1/...", id="three-dots"),
        pytest.param("https://store.steampowered.com/app/1/Hollow%20Knight/", id="valid-percent"),
    ],
)
def test_create_listing_accepts_dots_that_are_not_dot_segments(url: str) -> None:
    assert CreateListingRequest.model_validate(_listing(store_url=url)).store_url == url


@pytest.mark.parametrize("mode", MODES)
@pytest.mark.parametrize(
    ("storefront", "url"),
    [
        pytest.param("steam", "http://store.steampowered.com/app/1/", id="http-downgrade"),
        pytest.param("epic", "http://store.epicgames.com/p/x", id="http-downgrade-epic"),
        pytest.param(
            "steam", "https://store.steampowered.com.evil.com/app/1/", id="spoofed-suffix"
        ),
        pytest.param("epic", "https://store.steampowered.com.evil.com/item/x", id="spoofed-cross"),
        pytest.param("steam", "https://evilstore.steampowered.com/app/1/", id="spoofed-prefix"),
        pytest.param("steam", "https://steampowered.com/app/1/", id="parent-domain"),
        pytest.param("gog", "https://gog.com/en/game/x", id="bare-domain"),
        pytest.param("steam", "https://store.steampowered.com./app/1/", id="trailing-dot"),
        pytest.param("steam", "https://user:pw@store.steampowered.com/app/1/", id="userinfo"),
        pytest.param("steam", "https://store.steampowered.com@evil.com/app/1/", id="userinfo-host"),
        pytest.param("steam", "https://store.steampowered.com:8443/app/1/", id="custom-port"),
        pytest.param("steam", "https://store.steampowered.com:443/app/1/", id="explicit-port"),
        pytest.param("gog", "https://store.steampowered.com/app/1/", id="cross-storefront-gog"),
        pytest.param("epic", "https://www.nuuvem.com/br-pt/item/x", id="cross-storefront-epic"),
        pytest.param("steam", "https://store.epicgames.com/p/hades", id="cross-storefront-steam"),
        pytest.param("epic", "https://www.gog.com/en/game/x", id="cross-storefront-epic-gog"),
        pytest.param("steam", "https://store.steampowered.com", id="missing-path"),
        pytest.param("steam", "https://store.steampowered.com/", id="root-path"),
        pytest.param("steam", "javascript://store.steampowered.com/app/1", id="javascript"),
        pytest.param("steam", "ftp://store.steampowered.com/app/1/", id="ftp"),
        # urlsplit silently drops tab/CR/LF and strips leading C0/space, so these must be
        # rejected explicitly: collector-go's url.Parse refuses some of them (failing the whole
        # manifest) and the n8n dispatcher skips alerts whose URL contains whitespace.
        pytest.param("steam", " https://store.steampowered.com/app/1/", id="leading-space"),
        pytest.param("steam", "https://store.steampowered.com/app/1/ ", id="trailing-space"),
        pytest.param("steam", "\x01https://store.steampowered.com/app/1/", id="leading-c0"),
        pytest.param("steam", "https://store.steam\tpowered.com/app/1/", id="tab-in-host"),
        pytest.param("steam", "https://store.steampowered.com/app/1/\n", id="trailing-newline"),
        pytest.param("steam", "https://store.steampowered.com/app/1\r/", id="cr-in-path"),
        pytest.param("steam", "https://store.steampowered.com/app/1\x7f", id="del"),
        pytest.param("steam", "https://store.steampowered.com/app/\u202e1", id="rtl-override"),
        pytest.param("steam", "https://store.steampowered.com/app/\u00e91", id="non-ascii"),
        # Dot segments would resolve to a path outside the product page once normalized.
        pytest.param("steam", "https://store.steampowered.com/..", id="dot-dot-root"),
        pytest.param("steam", "https://store.steampowered.com/app/../../x", id="dot-dot-segments"),
        pytest.param("steam", "https://store.steampowered.com/app/1/..", id="dot-dot-trailing"),
        pytest.param("gog", "https://www.gog.com/./en/game/x", id="single-dot-segment"),
        pytest.param("epic", "https://store.epicgames.com/%2e%2e/p/x", id="encoded-dot-dot"),
        pytest.param("epic", "https://store.epicgames.com/p/%2E%2e", id="encoded-mixed-case"),
        pytest.param("epic", "https://store.epicgames.com/p/.%2e/x", id="half-encoded"),
        pytest.param("steam", "https://store.steampowered.com/app\\..\\x", id="backslash-dots"),
        # Malformed percent-escapes (R-007 parity with collector-go).
        pytest.param("steam", "https://store.steampowered.com/app/%zz", id="malformed-percent"),
        pytest.param("steam", "https://store.steampowered.com/app/1%", id="trailing-percent"),
        pytest.param("steam", "https://store.steampowered.com/app/1%2", id="truncated-percent"),
        pytest.param(
            "steam", "https://store.steampowered.com/app/1?q=%zz", id="malformed-percent-query"
        ),
    ],
)
def test_create_listing_rejects_non_allowlisted_store_url(
    mode: Mode, storefront: str, url: str
) -> None:
    with pytest.raises(ValidationError, match=r"allowlisted|URL"):
        _validate(CreateListingRequest, _listing(storefront=storefront, store_url=url), mode)


@pytest.mark.parametrize("mode", MODES)
def test_create_listing_rejects_removed_nuuvem_storefront(mode: Mode) -> None:
    """research.md R-002 (2026-12-03): Nuuvem is out of the storefront scope."""
    listing = _listing(storefront="nuuvem", store_url="https://www.nuuvem.com/br-pt/item/x")
    with pytest.raises(ValidationError, match="storefront"):
        _validate(CreateListingRequest, listing, mode)


def test_create_game_rejects_nested_listing_with_non_allowlisted_store_url() -> None:
    payload = {
        "title": "Cyberpunk 2077",
        "listings": [_listing(), _listing(storefront="gog", store_url=ALLOWLISTED_URLS["steam"])],
    }
    with pytest.raises(ValidationError, match="allowlisted"):
        CreateGameRequest.model_validate(payload)


def test_create_listing_target_price_is_optional_and_nullable() -> None:
    assert CreateListingRequest.model_validate(_listing()).target_price_cents is None
    assert (
        CreateListingRequest.model_validate(_listing(target_price_cents=None)).target_price_cents
        is None
    )


@pytest.mark.parametrize("mode", MODES)
def test_valid_update_listing_request(mode: Mode) -> None:
    request = _validate(UpdateListingRequest, {"status": "paused", "target_price_cents": 0}, mode)
    assert isinstance(request, UpdateListingRequest)
    assert request.clear_target_price is False
    assert request.target_price_cents == 0


@pytest.mark.parametrize("mode", MODES)
@pytest.mark.parametrize(
    "payload",
    [
        pytest.param({"status": "deleted"}, id="status"),
        pytest.param({"target_price_cents": 12.5}, id="float-target"),
        pytest.param({"target_price_cents": -10}, id="negative-target"),
        pytest.param({"clear_target_price": "yes"}, id="non-bool-clear"),
        pytest.param({"currency": "USD"}, id="additional-property"),
    ],
)
def test_invalid_update_listing_request(mode: Mode, payload: dict[str, Any]) -> None:
    with pytest.raises(ValidationError):
        _validate(UpdateListingRequest, payload, mode)


@pytest.mark.parametrize("mode", MODES)
@pytest.mark.parametrize("target", [0, 15000])
def test_update_listing_rejects_target_price_with_clear_flag(mode: Mode, target: int) -> None:
    payload = {"target_price_cents": target, "clear_target_price": True}
    with pytest.raises(ValidationError, match="mutually exclusive"):
        _validate(UpdateListingRequest, payload, mode)


@pytest.mark.parametrize("mode", MODES)
@pytest.mark.parametrize(
    "payload",
    [
        pytest.param({"target_price_cents": None, "clear_target_price": True}, id="null-and-clear"),
        pytest.param({"clear_target_price": True}, id="clear-only"),
        pytest.param({"target_price_cents": 15000, "clear_target_price": False}, id="set-only"),
    ],
)
def test_update_listing_allows_non_conflicting_target_changes(
    mode: Mode, payload: dict[str, Any]
) -> None:
    request = _validate(UpdateListingRequest, payload, mode)
    assert isinstance(request, UpdateListingRequest)


# --------------------------------------------------------------------------- delivery ack


@pytest.mark.parametrize("mode", MODES)
def test_valid_delivery_ack(mode: Mode) -> None:
    ack = _validate(DeliveryAckRequest, {"status": "failed", "error_message": "HTTP 429"}, mode)
    assert isinstance(ack, DeliveryAckRequest)
    assert ack.error_message == "HTTP 429"


@pytest.mark.parametrize("mode", MODES)
@pytest.mark.parametrize(
    "payload",
    [
        pytest.param({"status": "pending"}, id="pending-not-ackable"),
        pytest.param({"status": "delivered", "error_message": "x" * 1001}, id="long-error"),
        pytest.param({"status": "delivered", "attempt_count": 1}, id="additional-property"),
        pytest.param({}, id="missing-status"),
    ],
)
def test_invalid_delivery_ack(mode: Mode, payload: dict[str, Any]) -> None:
    with pytest.raises(ValidationError):
        _validate(DeliveryAckRequest, payload, mode)


# --------------------------------------------------------------------------- response schemas

NOW = datetime(2026, 11, 23, 12, 0, tzinfo=UTC)


def _delivery(**overrides: Any) -> dict[str, Any]:
    return {
        "id": uuid.uuid4(),
        "channel": "discord",
        "status": "pending",
        "attempt_count": 0,
        "max_attempts": 5,
        "updated_at": NOW,
        **overrides,
    }


class _Row:
    """Attribute bag standing in for an ORM row (``from_attributes``)."""

    def __init__(self, **values: Any) -> None:
        self.__dict__.update(values)


def test_tracked_game_response_from_orm_like_objects() -> None:
    listing = _Row(
        id=uuid.uuid4(),
        game_id=uuid.uuid4(),
        storefront="steam",
        external_id="1245620",
        store_url="https://store.steampowered.com/app/1245620/",
        currency="BRL",
        status="active",
        target_price_cents=None,
        last_availability=None,
        created_at=NOW,
        updated_at=NOW,
    )
    game = _Row(
        id=uuid.uuid4(),
        title="Elden Ring",
        is_active=True,
        listings=[listing],
        created_at=NOW,
        updated_at=NOW,
    )
    response = TrackedGameResponse.model_validate(game)
    assert isinstance(response.listings[0], StorefrontListingResponse)
    assert response.listings[0].currency == "BRL"


def test_alert_response_requires_non_empty_known_rules() -> None:
    base: dict[str, Any] = {
        "id": uuid.uuid4(),
        "snapshot_id": uuid.uuid4(),
        "listing_id": uuid.uuid4(),
        "game_title": "Elden Ring",
        "storefront": "steam",
        "currency": "BRL",
        "base_price_cents": 24990,
        "final_price_cents": 12495,
        "discount_percent": 50,
        "is_historical_low": True,
        "triggered_rules": ["all_time_low", "major_discount_drop"],
        "store_url": "https://store.steampowered.com/app/1245620/",
        "cross_store_context": None,
        "deliveries": [_delivery()],
        "created_at": NOW,
    }
    alert = PriceAlertResponse.model_validate(base)
    assert isinstance(alert.deliveries[0], AlertDeliveryResponse)

    # cross_store_context is required by the contract, even when null (Phase 2 FR-011).
    without_context = {key: value for key, value in base.items() if key != "cross_store_context"}
    with pytest.raises(ValidationError):
        PriceAlertResponse.model_validate(without_context)

    for rules in ([], ["cheap"]):
        with pytest.raises(ValidationError):
            PriceAlertResponse.model_validate({**base, "triggered_rules": rules})
    with pytest.raises(ValidationError):
        PriceAlertResponse.model_validate({**base, "final_price_cents": 124.95})


def test_snapshot_response_and_currency_group_reject_float_prices() -> None:
    snapshot: dict[str, Any] = {
        "id": uuid.uuid4(),
        "event_id": uuid.uuid4(),
        "listing_id": uuid.uuid4(),
        "storefront": "gog",
        "currency": "USD",
        "base_price_cents": 3999,
        "final_price_cents": 999,
        "discount_percent": 75,
        "availability": "available",
        "store_url": "https://www.gog.com/en/game/x",
        "is_historical_low": False,
        "collected_at": NOW,
    }
    assert PriceSnapshotResponse.model_validate(snapshot).final_price_cents == 999
    with pytest.raises(ValidationError):
        PriceSnapshotResponse.model_validate({**snapshot, "final_price_cents": 9.99})

    group = CurrencyDealsGroup.model_validate({"currency": "USD", "deals": []})
    assert group.deals == []
    with pytest.raises(ValidationError):
        CurrencyDealsGroup.model_validate({"currency": "usd", "deals": []})


# --------------------------------------------------------------------------- review fixes

INT32_MAX = 2_147_483_647


@pytest.mark.parametrize("mode", MODES)
def test_cents_are_bounded_by_postgres_integer_range(mode: Mode) -> None:
    at_limit = _event(base_price_cents=INT32_MAX, final_price_cents=INT32_MAX, discount_percent=0)
    assert isinstance(_validate(PriceCollectedEvent, at_limit, mode), PriceCollectedEvent)

    # discount_percent is kept consistent so only the INTEGER bound can fail.
    for overrides in (
        {"base_price_cents": INT32_MAX + 1, "final_price_cents": 0, "discount_percent": 100},
        {"base_price_cents": 3_000_000_000, "final_price_cents": 3_000_000_000},
    ):
        with pytest.raises(ValidationError):
            _validate(PriceCollectedEvent, _event(**overrides), mode)
    with pytest.raises(ValidationError):
        _validate(CreateListingRequest, _listing(target_price_cents=INT32_MAX + 1), mode)
    with pytest.raises(ValidationError):
        _validate(UpdateListingRequest, {"target_price_cents": INT32_MAX + 1}, mode)


@pytest.mark.parametrize("mode", MODES)
@pytest.mark.parametrize("value", [1700000000, 1700000000.5])
def test_timestamps_must_be_rfc3339_strings_not_epoch_numbers(mode: Mode, value: float) -> None:
    with pytest.raises(ValidationError):
        _validate(PriceCollectedEvent, _event(collected_at=value), mode)
    manifest = {**_manifest(), "generated_at": value}
    with pytest.raises(ValidationError):
        _validate(ActiveListingsManifest, manifest, mode)


# m12: PostgreSQL TEXT/VARCHAR cannot store NUL; such input must fail validation (422), not the
# insert (5xx / endless Pub/Sub retries).


@pytest.mark.parametrize("mode", MODES)
@pytest.mark.parametrize(
    ("model", "payload"),
    [
        pytest.param(PriceCollectedEvent, _event(external_id="12\x0045"), id="event-external-id"),
        pytest.param(PriceCollectedEvent, _event(trace_id="run-\x00-1234"), id="event-trace-id"),
        pytest.param(
            PriceCollectedEvent,
            _event(store_url="https://store.steampowered.com/app/\x00/"),
            id="event-store-url",
        ),
        pytest.param(CreateGameRequest, {"title": "Elden\x00Ring"}, id="game-title"),
        pytest.param(
            CreateListingRequest,
            {
                "storefront": "steam",
                "external_id": "\x00",
                "store_url": "https://store.steampowered.com/app/1/",
                "currency": "BRL",
            },
            id="listing-external-id",
        ),
        pytest.param(
            DeliveryAckRequest,
            {"status": "failed", "error_message": "boom\x00"},
            id="ack-error-message",
        ),
    ],
)
def test_nul_characters_are_rejected(
    mode: Mode, model: type[BaseModel], payload: dict[str, Any]
) -> None:
    with pytest.raises(ValidationError, match="NUL"):
        _validate(model, payload, mode)


# --------------------------------------------------------------------------- Phase 2 enums (T006)


def test_phase2_shared_enums_match_analytics_api_contract() -> None:
    """``contracts/analytics-api.openapi.yaml`` v2.0.0 enum values, verbatim."""
    assert get_args(common.DeliveryStatus) == ("pending", "delivered", "failed", "dead_letter")
    assert get_args(common.StorefrontSearchStatusCode) == (
        "ok",
        "timeout",
        "rate_limited",
        "error",
        "skipped",
    )
    assert get_args(common.SupportedCompareCurrency) == ("BRL", "USD")
    assert get_args(common.StorefrontSlug) == ("steam", "gog", "epic")


@pytest.mark.parametrize("value", ["usd", "EUR", "ALL", ""])
def test_supported_compare_currency_rejects_other_codes(value: str) -> None:
    with pytest.raises(ValidationError):
        TypeAdapter(common.SupportedCompareCurrency).validate_python(value)


def test_dead_letter_delivery_status_is_serializable_in_alert_responses() -> None:
    delivery = AlertDeliveryResponse.model_validate(
        _delivery(channel="telegram", status="dead_letter", attempt_count=5)
    )
    assert delivery.status == "dead_letter"
    assert delivery.next_retry_at is None


def test_alert_delivery_response_exposes_retry_governance_fields() -> None:
    """T040: contract ``AlertDeliveryResponse`` requires id, max_attempts and updated_at."""
    retry_at = datetime(2026, 11, 23, 12, 5, tzinfo=UTC)
    delivery = AlertDeliveryResponse.model_validate(
        _delivery(status="failed", attempt_count=1, next_retry_at=retry_at)
    )
    assert (delivery.max_attempts, delivery.next_retry_at) == (5, retry_at)
    assert set(AlertDeliveryResponse.model_fields) == {
        "id",
        "channel",
        "status",
        "attempt_count",
        "max_attempts",
        "next_retry_at",
        "last_error",
        "delivered_at",
        "updated_at",
    }
    for required in ("id", "max_attempts", "updated_at"):
        payload = {key: value for key, value in _delivery().items() if key != required}
        with pytest.raises(ValidationError):
            AlertDeliveryResponse.model_validate(payload)
    with pytest.raises(ValidationError):
        AlertDeliveryResponse.model_validate(_delivery(max_attempts=0))


def test_delivery_ack_still_accepts_only_delivered_or_failed() -> None:
    with pytest.raises(ValidationError):
        DeliveryAckRequest.model_validate({"status": "dead_letter"})
