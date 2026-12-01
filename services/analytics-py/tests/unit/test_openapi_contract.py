"""OpenAPI contract parity (T046): FastAPI ``/openapi.json`` vs ``analytics-api.openapi.yaml``.

Every contract operation, parameter (location, required flag and bounds), response code,
security requirement and object schema (properties and required set) must exist in the generated
document. Builder extras that the v2.0.0 contract does not list yet are pinned explicitly below,
so any new drift in either direction fails this test.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any, Final

import pytest
import yaml  # type: ignore[import-untyped]  # PyYAML ships with uvicorn[standard]
from pydantic import SecretStr

from spawnops_analytics.core.config import Settings
from spawnops_analytics.main import create_app

CONTRACT_PATH: Final = (
    Path(__file__).resolve().parents[4]
    / "specs"
    / "002-multistore-price-comparison"
    / "contracts"
    / "analytics-api.openapi.yaml"
)
HTTP_METHODS: Final = frozenset({"get", "post", "put", "patch", "delete"})
BOUND_KEYS: Final = ("minimum", "maximum", "default", "minLength", "maxLength", "pattern", "enum")

# Escalated to the Architect: implemented and documented, but missing from the v2.0.0 contract.
# /health is the public alias of /healthz (the Cloud Run front end reserves /healthz); the
# query filters are Phase 1 (001 contract) features that v2.0.0 dropped; error_message is the
# US1 degraded-storefront notice.
KNOWN_EXTRA_OPERATIONS: Final = frozenset({("/health", "get")})
KNOWN_EXTRA_PARAMETERS: Final[dict[tuple[str, str], frozenset[str]]] = {
    ("/api/v1/alerts/pending", "get"): frozenset({"channel"}),
    ("/api/v1/deals", "get"): frozenset({"min_discount"}),
    ("/api/v1/games", "get"): frozenset({"status", "storefront", "currency"}),
    ("/api/v1/games/{game_id}/history", "get"): frozenset({"storefront"}),
}
KNOWN_EXTRA_PROPERTIES: Final[dict[str, frozenset[str]]] = {
    "PriceComparisonResponse": frozenset({"error_message"}),
}
# Escalated to the Architect: v2.0.0 marks ``currency`` required on history and deals while both
# operations claim "Phase 1 parity" (001 contract: optional; responses already group per
# currency). Kept optional to avoid a breaking change.
KNOWN_OPTIONAL_PARAMETERS: Final = frozenset(
    {
        (("/api/v1/games/{game_id}/history", "get"), "currency"),
        (("/api/v1/deals", "get"), "currency"),
    }
)


@pytest.fixture(scope="module")
def contract() -> dict[str, Any]:
    document: dict[str, Any] = yaml.safe_load(CONTRACT_PATH.read_text("utf-8"))
    return document


@pytest.fixture(scope="module")
def generated() -> dict[str, Any]:
    settings = Settings(
        database_url=SecretStr("postgresql+asyncpg://u:p@127.0.0.1:5432/spawnops_test"),
        operator_api_token=SecretStr("token"),
        pubsub_oidc_verify=False,
    )
    return create_app(settings).openapi()


def _operations(document: dict[str, Any]) -> dict[tuple[str, str], dict[str, Any]]:
    return {
        (path, method): operation
        for path, item in document["paths"].items()
        for method, operation in item.items()
        if method in HTTP_METHODS
    }


def _resolve(document: dict[str, Any], schema: dict[str, Any]) -> dict[str, Any]:
    """Follow a local ``$ref`` and unwrap FastAPI's ``anyOf [X, null]`` for optional values."""
    if "$ref" in schema:
        name = schema["$ref"].rsplit("/", 1)[-1]
        return _resolve(document, document["components"]["schemas"][name])
    branches = [branch for branch in schema.get("anyOf", []) if branch.get("type") != "null"]
    if len(branches) == 1:
        merged = {**_resolve(document, branches[0]), **schema}
        merged.pop("anyOf")
        return merged
    return schema


def _bounds(document: dict[str, Any], schema: dict[str, Any]) -> dict[str, Any]:
    resolved = _resolve(document, schema)
    return {key: resolved[key] for key in BOUND_KEYS if key in resolved}


def _schema(document: dict[str, Any], name: str) -> dict[str, Any]:
    schemas = document["components"]["schemas"]
    found: dict[str, Any] = schemas.get(name) or schemas[f"{name}-Output"]
    return found


def test_every_contract_operation_is_served_and_extras_are_known(
    contract: dict[str, Any], generated: dict[str, Any]
) -> None:
    expected, actual = set(_operations(contract)), set(_operations(generated))

    assert expected - actual == set()
    assert actual - expected == KNOWN_EXTRA_OPERATIONS


def test_phase2_operations_are_in_both_documents(
    contract: dict[str, Any], generated: dict[str, Any]
) -> None:
    for document in (contract, generated):
        operations = _operations(document)
        for key in (
            ("/healthz", "get"),
            ("/api/v1/prices/compare", "get"),
            ("/api/v1/catalog/watch", "post"),
            ("/api/v1/alerts/pending", "get"),
            ("/api/v1/alerts/{alert_id}/deliveries/{channel}", "post"),
        ):
            assert key in operations


def test_parameters_match_the_contract(contract: dict[str, Any], generated: dict[str, Any]) -> None:
    actual_operations = _operations(generated)
    for key, operation in _operations(contract).items():
        expected = {param["name"]: param for param in operation.get("parameters", [])}
        actual = {param["name"]: param for param in actual_operations[key].get("parameters", [])}

        assert set(actual) - set(expected) == KNOWN_EXTRA_PARAMETERS.get(key, frozenset()), key
        for name, param in expected.items():
            assert name in actual, (key, name)
            assert actual[name]["in"] == param["in"], (key, name)
            required = param.get("required", False) and (key, name) not in KNOWN_OPTIONAL_PARAMETERS
            assert actual[name].get("required", False) == required, (key, name)
            assert _bounds(generated, actual[name]["schema"]) == _bounds(
                contract, param["schema"]
            ), (key, name)


def test_response_codes_and_security_match_the_contract(
    contract: dict[str, Any], generated: dict[str, Any]
) -> None:
    actual_operations = _operations(generated)
    for key, operation in _operations(contract).items():
        actual = actual_operations[key]

        assert set(operation["responses"]) <= set(actual["responses"]), key
        assert bool(operation.get("security")) == bool(actual.get("security")), key


def test_object_schemas_match_the_contract(
    contract: dict[str, Any], generated: dict[str, Any]
) -> None:
    for name, schema in contract["components"]["schemas"].items():
        if "properties" not in schema:
            continue
        if name == "HealthResponse":  # /healthz returns a plain JSON object (not a model)
            continue
        actual = _schema(generated, name)

        expected_properties = set(schema["properties"]) | KNOWN_EXTRA_PROPERTIES.get(
            name, frozenset()
        )
        assert set(actual["properties"]) == expected_properties, name
        assert set(actual.get("required", [])) == set(schema.get("required", [])), name


def test_cross_store_context_and_dead_letter_are_exposed(generated: dict[str, Any]) -> None:
    alert = _schema(generated, "PriceAlertResponse")
    assert "cross_store_context" in alert["required"]
    context = _resolve(generated, alert["properties"]["cross_store_context"])
    assert set(context["properties"]) == {
        "is_best_tracked_price",
        "cheapest_competing_storefront",
        "cheapest_competing_price_cents",
        "cheapest_competing_store_url",
        "cheapest_competing_collected_at",
    }

    delivery = _schema(generated, "AlertDeliveryResponse")
    status = _resolve(generated, delivery["properties"]["status"])
    assert status["enum"] == ["pending", "delivered", "failed", "dead_letter"]
    assert {"max_attempts", "next_retry_at"} <= set(delivery["properties"])
