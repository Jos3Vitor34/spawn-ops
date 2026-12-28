"""Unit tests for the application factory, trace middleware and error handlers (T032)."""

from __future__ import annotations

import io
import json
import re
from typing import Any

import httpx
import pytest
from fastapi import FastAPI
from pydantic import BaseModel, SecretStr
from sqlalchemy.exc import OperationalError

from spawnops_analytics.core.config import Settings, get_settings
from spawnops_analytics.core.logging import configure_logging, get_logger
from spawnops_analytics.main import create_app
from spawnops_analytics.services.collector_client import CollectorSearchClient


def _settings() -> Settings:
    return Settings(
        database_url=SecretStr("postgresql+asyncpg://u:p@127.0.0.1:5432/spawnops_test"),
        operator_api_token=SecretStr("token-for-unit-tests"),
        pubsub_oidc_verify=False,
        pubsub_oidc_audience=None,
        pubsub_push_sa_email=None,
        catalog_manifest_bucket=None,
        catalog_manifest_local_path=None,
    )


class Body(BaseModel):
    count: int


def _app_with_probe_routes() -> FastAPI:
    app = create_app(_settings())

    @app.get("/probe/log")
    async def log_probe() -> dict[str, str]:
        get_logger("probe").info("probe_called")
        return {"ok": "yes"}

    @app.get("/probe/boom")
    async def boom() -> None:
        msg = "secret-internal-detail"
        raise RuntimeError(msg)

    @app.get("/probe/db")
    async def db_down() -> None:
        raise OperationalError("SELECT 1", {}, ConnectionError("password=hunter2"))

    @app.post("/probe/body")
    async def body(payload: Body) -> dict[str, int]:
        return {"count": payload.count}

    return app


async def _request(method: str, path: str, **kwargs: Any) -> httpx.Response:
    transport = httpx.ASGITransport(app=_app_with_probe_routes(), raise_app_exceptions=False)
    async with httpx.AsyncClient(transport=transport, base_url="http://testserver") as client:
        return await client.request(method, path, **kwargs)


def _entries(stream: io.StringIO) -> list[dict[str, Any]]:
    return [json.loads(line) for line in stream.getvalue().splitlines() if line]


@pytest.fixture
def stream() -> io.StringIO:
    buffer = io.StringIO()
    configure_logging(level="INFO", stream=buffer)
    return buffer


async def test_trace_id_is_taken_from_cloud_trace_header(stream: io.StringIO) -> None:
    response = await _request(
        "GET",
        "/probe/log",
        headers={"X-Cloud-Trace-Context": "105445aa7843bc8bf206b12000100000/1;o=1"},
    )

    assert response.status_code == 200
    probe = next(e for e in _entries(stream) if e["event"] == "probe_called")
    assert probe["trace_id"] == "105445aa7843bc8bf206b12000100000"
    assert probe["event_id"] is None


async def test_trace_id_is_generated_when_header_missing_or_invalid(stream: io.StringIO) -> None:
    await _request("GET", "/probe/log")
    await _request("GET", "/probe/log", headers={"X-Cloud-Trace-Context": "not valid!"})

    trace_ids = [e["trace_id"] for e in _entries(stream) if e["event"] == "probe_called"]
    assert len(trace_ids) == 2
    assert all(re.fullmatch(r"[0-9a-f]{32}", t) for t in trace_ids)
    assert trace_ids[0] != trace_ids[1]


async def test_requests_emit_completion_log_with_status(stream: io.StringIO) -> None:
    await _request("GET", "/probe/log")

    completed = next(e for e in _entries(stream) if e["event"] == "http_request_completed")
    assert (completed["method"], completed["path"], completed["status_code"]) == (
        "GET",
        "/probe/log",
        200,
    )
    assert isinstance(completed["duration_ms"], int)


async def test_unhandled_error_returns_generic_500_without_details(stream: io.StringIO) -> None:
    response = await _request("GET", "/probe/boom")

    assert response.status_code == 500
    assert response.json() == {"detail": "Internal Server Error"}
    assert "secret-internal-detail" not in response.text
    errors = [e for e in _entries(stream) if e["event"] == "unhandled_exception"]
    assert errors
    assert errors[0]["severity"] == "ERROR"


async def test_database_error_returns_generic_503(stream: io.StringIO) -> None:
    response = await _request("GET", "/probe/db")

    assert response.status_code == 503
    assert response.json() == {"detail": "Service Unavailable"}
    assert "hunter2" not in response.text
    assert all("hunter2" not in line for line in stream.getvalue().splitlines())


async def test_validation_errors_do_not_echo_input() -> None:
    response = await _request("POST", "/probe/body", json={"count": "secret-value"})

    assert response.status_code == 422
    assert "secret-value" not in response.text
    (error,) = response.json()["detail"]
    assert set(error) == {"loc", "msg", "type"}
    assert error["loc"] == ["body", "count"]


@pytest.mark.parametrize("path", ["/health", "/healthz"])
async def test_health_paths_are_public_and_ok(path: str) -> None:
    response = await _request("GET", path)

    assert response.status_code == 200
    assert response.json() == {"status": "ok"}


async def test_openapi_lists_contract_paths() -> None:
    response = await _request("GET", "/openapi.json")

    paths = set(response.json()["paths"])
    assert {
        "/health",
        "/healthz",
        "/api/v1/games",
        "/api/v1/games/{game_id}/listings",
        "/api/v1/listings/{listing_id}",
        "/api/v1/games/{game_id}/history",
        "/api/v1/deals",
        "/api/v1/alerts",
        "/api/v1/alerts/pending",
        "/api/v1/alerts/{alert_id}/deliveries/{channel}",
        "/api/v1/prices/compare",
        "/internal/pubsub/price-collected",
    } <= paths


def test_module_level_app_is_built_lazily(monkeypatch: pytest.MonkeyPatch) -> None:
    import spawnops_analytics.main as main_module  # noqa: PLC0415

    monkeypatch.setenv("DATABASE_URL", "postgresql+asyncpg://u:p@127.0.0.1:5432/x_test")
    monkeypatch.setenv("OPERATOR_API_TOKEN", "token")
    monkeypatch.setenv("PUBSUB_OIDC_VERIFY", "false")
    get_settings.cache_clear()
    try:
        assert isinstance(main_module.app, FastAPI)
    finally:
        get_settings.cache_clear()
        vars(main_module).pop("app", None)


# --------------------------------------------------------------------------- review fixes (I1)

UNREACHABLE_DB = "postgresql+asyncpg://u:p@127.0.0.1:1/spawnops_test"


async def test_unreachable_database_returns_503_for_api_reads(stream: io.StringIO) -> None:
    settings = _settings().model_copy(update={"database_url": SecretStr(UNREACHABLE_DB)})
    transport = httpx.ASGITransport(app=create_app(settings), raise_app_exceptions=False)
    async with httpx.AsyncClient(transport=transport, base_url="http://testserver") as client:
        response = await client.get("/api/v1/deals")

    assert response.status_code == 503
    assert response.json() == {"detail": "Service Unavailable"}


async def test_unhandled_error_log_keeps_request_trace_id(stream: io.StringIO) -> None:
    await _request(
        "GET",
        "/probe/boom",
        headers={"X-Cloud-Trace-Context": "105445aa7843bc8bf206b12000100000/1;o=1"},
    )

    (error,) = [e for e in _entries(stream) if e["event"] == "unhandled_exception"]
    assert error["trace_id"] == "105445aa7843bc8bf206b12000100000"


async def test_collector_search_client_is_built_from_settings_and_closed_on_shutdown() -> None:
    settings = _settings().model_copy(
        update={"collector_search_url": "https://collector-go.example.run.app"}
    )
    app = create_app(settings)
    client = app.state.collector_client
    assert isinstance(client, CollectorSearchClient)

    async with app.router.lifespan_context(app):
        assert not client._http.is_closed

    assert client._http.is_closed


def test_no_collector_client_without_collector_search_url() -> None:
    assert create_app(_settings()).state.collector_client is None


def test_compare_rate_limiter_uses_configured_limits() -> None:
    settings = _settings().model_copy(update={"compare_rate_limit_requests": 2})
    limiter = create_app(settings).state.compare_rate_limiter
    assert [limiter.hit("caller").allowed for _ in range(3)] == [True, True, False]


# --------------------------------------------------------------------------- security headers

COMMON_SECURITY_HEADERS = {
    "strict-transport-security": "max-age=31536000",
    "x-content-type-options": "nosniff",
    "x-frame-options": "DENY",
    "referrer-policy": "no-referrer",
}


def _csp(response: httpx.Response) -> dict[str, list[str]]:
    directives = [d.split() for d in response.headers["content-security-policy"].split(";")]
    return {name: sources for name, *sources in directives}


@pytest.mark.parametrize(
    ("method", "path", "status_code"),
    [
        ("GET", "/health", 200),
        ("GET", "/openapi.json", 200),
        ("GET", "/no-such-path", 404),
        ("POST", "/probe/body", 422),
        # Starlette builds this one outside every installed middleware.
        ("GET", "/probe/boom", 500),
        ("GET", "/probe/db", 503),
    ],
)
async def test_api_responses_carry_security_headers(
    stream: io.StringIO, method: str, path: str, status_code: int
) -> None:
    response = await _request(method, path)

    assert response.status_code == status_code
    assert {k: response.headers.get(k) for k in COMMON_SECURITY_HEADERS} == COMMON_SECURITY_HEADERS
    # JSON needs no sub-resources: deny everything a browser could load from it.
    assert _csp(response) == {
        "default-src": ["'none'"],
        "base-uri": ["'none'"],
        "form-action": ["'none'"],
        "frame-ancestors": ["'none'"],
    }


@pytest.mark.parametrize("path", ["/docs", "/redoc"])
async def test_docs_pages_may_load_only_the_assets_they_use(path: str) -> None:
    response = await _request("GET", path)

    assert response.status_code == 200
    assert {k: response.headers.get(k) for k in COMMON_SECURITY_HEADERS} == COMMON_SECURITY_HEADERS
    csp = _csp(response)
    links = re.findall(r"<link[^>]+>", response.text)
    used = {
        "script-src": re.findall(r'<script[^>]+src="(https://[^/"]+)', response.text),
        "style-src": re.findall(
            r'href="(https://[^/"]+)', "".join(tag for tag in links if "stylesheet" in tag)
        ),
        "img-src": re.findall(
            r'href="(https://[^/"]+)', "".join(tag for tag in links if "icon" in tag)
        ),
    }
    for directive, origins in used.items():
        assert origins, directive
        assert set(origins) <= set(csp[directive]), directive
    assert csp["default-src"] == ["'none'"]
    # The page reads the spec and "Try it out" calls this API, and nothing else.
    assert csp["connect-src"] == ["'self'"]
    assert csp["frame-ancestors"] == ["'none'"]
