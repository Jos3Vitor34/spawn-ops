"""Async OIDC client for collector-go GET /internal/v1/search (T013, R-001)."""

from __future__ import annotations

import asyncio
import json
import time
from collections.abc import Callable
from typing import Any

import httpx
import pytest
from google.auth.credentials import TokenState
from google.oauth2 import id_token

from spawnops_analytics.services.collector_client import (
    CollectorSearchClient,
    CollectorSearchError,
)

BASE_URL = "https://collector-go-abc123-uc.a.run.app"
TRACE_ID = "0123456789abcdef0123456789abcdef"


def offer(**overrides: Any) -> dict[str, Any]:
    return {
        "storefront": "steam",
        "external_id": "1145360",
        "title": "Hades",
        "currency": "BRL",
        "base_price_cents": 7399,
        "final_price_cents": 3699,
        "discount_percent": 50,
        "store_url": "https://store.steampowered.com/app/1145360",
        **overrides,
    }


def search_body(**overrides: Any) -> dict[str, Any]:
    return {
        "trace_id": TRACE_ID,
        "query": "hades",
        "partial_failure": False,
        "offers_by_currency": {"BRL": [offer()], "USD": []},
        "storefront_statuses": [
            {
                "storefront": "steam",
                "currency": "BRL",
                "status": "ok",
                "offer_count": 1,
                "latency_ms": 120,
                "error": None,
            },
            {
                "storefront": "epic",
                "currency": "USD",
                "status": "skipped",
                "offer_count": 0,
                "latency_ms": 0,
                "error": None,
            },
        ],
        "duration_ms": 130,
        **overrides,
    }


Handler = Callable[[httpx.Request], httpx.Response]


def make_client(
    handler: Handler,
    *,
    oidc_enabled: bool = False,
    requests: list[httpx.Request] | None = None,
) -> CollectorSearchClient:
    def recording(request: httpx.Request) -> httpx.Response:
        if requests is not None:
            requests.append(request)
        return handler(request)

    return CollectorSearchClient(
        BASE_URL,
        timeout_seconds=5,
        oidc_enabled=oidc_enabled,
        transport=httpx.MockTransport(recording),
    )


def ok(body: Any) -> Handler:
    return lambda _request: httpx.Response(200, json=body)


async def test_search_sends_bounded_query_with_trace_context() -> None:
    requests: list[httpx.Request] = []
    client = make_client(ok(search_body()), requests=requests)

    result = await client.search("hades", "BRL", trace_id=TRACE_ID)
    await client.aclose()

    assert len(requests) == 1
    request = requests[0]
    assert request.method == "GET"
    assert request.url.scheme == "https"
    assert request.url.host == "collector-go-abc123-uc.a.run.app"
    assert request.url.path == "/internal/v1/search"
    assert dict(request.url.params) == {"q": "hades", "currency": "BRL", "limit": "5"}
    assert request.headers["X-Cloud-Trace-Context"].startswith(f"{TRACE_ID}/")
    assert "authorization" not in request.headers
    assert result.partial_failure is False
    assert result.offers_by_currency["BRL"][0].final_price_cents == 3699
    assert result.storefront_statuses[1].status == "skipped"


async def test_search_omits_currency_when_comparing_both_currencies() -> None:
    requests: list[httpx.Request] = []
    client = make_client(ok(search_body()), requests=requests)
    await client.search("hades", None, trace_id=None)
    assert dict(requests[0].url.params) == {"q": "hades", "limit": "5"}
    assert "X-Cloud-Trace-Context" not in requests[0].headers


class FakeIdTokenCredentials:
    """google-auth ID token credentials: ``refresh`` mints the next token and marks it fresh.

    ``refresh_error`` makes only the first refresh fail, like a transient metadata outage.
    """

    def __init__(self, tokens: list[str], *, refresh_error: Exception | None = None) -> None:
        self._tokens = iter(tokens)
        self._refresh_error = refresh_error
        self.token: str | None = None
        self.token_state = TokenState.INVALID
        self.refreshes = 0
        self.refresh_seconds = 0.0

    def refresh(self, _request: object) -> None:
        self.refreshes += 1
        if self._refresh_error is not None:
            error, self._refresh_error = self._refresh_error, None
            raise error
        time.sleep(self.refresh_seconds)
        self.token = next(self._tokens)
        self.token_state = TokenState.FRESH


def install_credentials(
    monkeypatch: pytest.MonkeyPatch, credentials: FakeIdTokenCredentials
) -> list[str]:
    audiences: list[str] = []

    def fake_fetch_id_token_credentials(
        audience: str, request: object = None
    ) -> FakeIdTokenCredentials:
        audiences.append(audience)
        return credentials

    monkeypatch.setattr(id_token, "fetch_id_token_credentials", fake_fetch_id_token_credentials)
    return audiences


async def test_oidc_id_token_is_minted_for_the_collector_audience(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    audiences = install_credentials(monkeypatch, FakeIdTokenCredentials(["header.payload.sig"]))
    requests: list[httpx.Request] = []
    client = make_client(ok(search_body()), oidc_enabled=True, requests=requests)

    await client.search("hades", "USD", trace_id=TRACE_ID)

    assert audiences == [BASE_URL]
    assert requests[0].headers["Authorization"] == "Bearer header.payload.sig"


async def test_oidc_id_token_is_reused_while_fresh(monkeypatch: pytest.MonkeyPatch) -> None:
    credentials = FakeIdTokenCredentials(["token-1", "token-2"])
    audiences = install_credentials(monkeypatch, credentials)
    requests: list[httpx.Request] = []
    client = make_client(ok(search_body()), oidc_enabled=True, requests=requests)

    await client.search("hades", "USD", trace_id=TRACE_ID)
    await client.search("celeste", "BRL", trace_id=TRACE_ID)

    assert audiences == [BASE_URL]
    assert credentials.refreshes == 1
    assert [r.headers["Authorization"] for r in requests] == ["Bearer token-1", "Bearer token-1"]


@pytest.mark.parametrize("state", [TokenState.STALE, TokenState.INVALID])
async def test_oidc_id_token_is_reminted_once_no_longer_fresh(
    monkeypatch: pytest.MonkeyPatch, state: TokenState
) -> None:
    credentials = FakeIdTokenCredentials(["token-1", "token-2"])
    install_credentials(monkeypatch, credentials)
    requests: list[httpx.Request] = []
    client = make_client(ok(search_body()), oidc_enabled=True, requests=requests)

    await client.search("hades", "USD", trace_id=TRACE_ID)
    credentials.token_state = state
    await client.search("hades", "USD", trace_id=TRACE_ID)

    assert credentials.refreshes == 2
    assert requests[1].headers["Authorization"] == "Bearer token-2"


async def test_oidc_concurrent_cache_misses_share_one_refresh(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    credentials = FakeIdTokenCredentials(["token-1", "token-2"])
    credentials.refresh_seconds = 0.05  # keeps the first refresh in flight while the second waits
    install_credentials(monkeypatch, credentials)
    requests: list[httpx.Request] = []
    client = make_client(ok(search_body()), oidc_enabled=True, requests=requests)

    await asyncio.gather(
        client.search("hades", "USD", trace_id=TRACE_ID),
        client.search("celeste", "USD", trace_id=TRACE_ID),
    )

    assert credentials.refreshes == 1
    assert {r.headers["Authorization"] for r in requests} == {"Bearer token-1"}


async def test_oidc_token_is_retried_after_a_failed_refresh(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    error = RuntimeError("metadata server unavailable")
    credentials = FakeIdTokenCredentials(["token-1"], refresh_error=error)
    install_credentials(monkeypatch, credentials)
    requests: list[httpx.Request] = []
    client = make_client(ok(search_body()), oidc_enabled=True, requests=requests)

    with pytest.raises(CollectorSearchError):
        await client.search("hades", "USD", trace_id=TRACE_ID)
    await client.search("hades", "USD", trace_id=TRACE_ID)

    assert credentials.refreshes == 2
    assert [r.headers["Authorization"] for r in requests] == ["Bearer token-1"]


async def test_oidc_credentials_are_retried_after_a_failed_lookup(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    credentials = FakeIdTokenCredentials(["token-1"])
    calls = 0

    def flaky(audience: str, request: object = None) -> FakeIdTokenCredentials:
        nonlocal calls
        calls += 1
        if calls == 1:
            msg = "metadata server unavailable"
            raise RuntimeError(msg)
        return credentials

    monkeypatch.setattr(id_token, "fetch_id_token_credentials", flaky)
    requests: list[httpx.Request] = []
    client = make_client(ok(search_body()), oidc_enabled=True, requests=requests)

    with pytest.raises(CollectorSearchError):
        await client.search("hades", "USD", trace_id=TRACE_ID)
    await client.search("hades", "USD", trace_id=TRACE_ID)

    assert calls == 2
    assert [r.headers["Authorization"] for r in requests] == ["Bearer token-1"]


async def test_oidc_credentials_failure_is_a_sanitized_collector_error(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def broken(_audience: str, request: object = None) -> FakeIdTokenCredentials:
        msg = "metadata server said secret-detail"
        raise RuntimeError(msg)

    monkeypatch.setattr(id_token, "fetch_id_token_credentials", broken)
    requests: list[httpx.Request] = []
    client = make_client(ok(search_body()), oidc_enabled=True, requests=requests)

    with pytest.raises(CollectorSearchError) as raised:
        await client.search("hades", "BRL", trace_id=TRACE_ID)
    assert "secret-detail" not in str(raised.value)
    assert requests == []


async def test_oidc_token_refresh_failure_is_a_sanitized_collector_error(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    error = RuntimeError("metadata server said secret-detail")
    install_credentials(monkeypatch, FakeIdTokenCredentials([], refresh_error=error))
    requests: list[httpx.Request] = []
    client = make_client(ok(search_body()), oidc_enabled=True, requests=requests)

    with pytest.raises(CollectorSearchError) as raised:
        await client.search("hades", "BRL", trace_id=TRACE_ID)
    assert "secret-detail" not in str(raised.value)
    assert requests == []


def _raise(exc: Exception) -> Handler:
    def handler(_request: httpx.Request) -> httpx.Response:
        raise exc

    return handler


@pytest.mark.parametrize(
    ("handler", "reason"),
    [
        (_raise(httpx.ReadTimeout("slow")), "timed out"),
        (_raise(httpx.ConnectError("refused")), "unreachable"),
        (lambda _r: httpx.Response(403, text="Forbidden"), "HTTP 403"),
        (lambda _r: httpx.Response(500, json={"error": "x", "trace_id": TRACE_ID}), "HTTP 500"),
        (lambda _r: httpx.Response(200, text="<html>not json</html>"), "invalid"),
    ],
)
async def test_transport_and_status_failures_map_to_collector_errors(
    handler: Handler, reason: str
) -> None:
    client = make_client(handler)
    with pytest.raises(CollectorSearchError, match=reason) as raised:
        await client.search("hades", "BRL", trace_id=TRACE_ID)
    assert BASE_URL not in str(raised.value)


@pytest.mark.parametrize(
    "body",
    [
        # Floating-point money is rejected (Constitution Principle II).
        search_body(offers_by_currency={"BRL": [offer(final_price_cents=36.99)]}),
        search_body(offers_by_currency={"BRL": [offer(base_price_cents="7399")]}),
        # Currency isolation: a USD offer filed under BRL.
        search_body(offers_by_currency={"BRL": [offer(currency="USD")]}),
        search_body(offers_by_currency={"EUR": []}),
        # Store URL allowlist: spoofed suffix host, plain http, wrong storefront host.
        search_body(
            offers_by_currency={
                "BRL": [offer(store_url="https://store.steampowered.com.evil.example/app/1")]
            }
        ),
        search_body(
            offers_by_currency={"BRL": [offer(store_url="http://store.steampowered.com/app/1")]}
        ),
        search_body(offers_by_currency={"BRL": [offer(store_url="https://www.gog.com/en/game/x")]}),
        search_body(offers_by_currency={"BRL": [offer(storefront="itch")]}),
        search_body(offers_by_currency={"BRL": [offer(final_price_cents=9000)]}),  # final > base
        search_body(offers_by_currency={"BRL": [offer() for _ in range(6)]}),  # > 5 per storefront
        search_body(storefront_statuses=[{"storefront": "steam", "currency": "BRL"}]),
        search_body(partial_failure="no"),
    ],
)
async def test_contract_violations_in_the_response_are_rejected(body: dict[str, Any]) -> None:
    client = make_client(lambda _r: httpx.Response(200, content=json.dumps(body).encode()))
    with pytest.raises(CollectorSearchError, match="invalid"):
        await client.search("hades", "BRL", trace_id=TRACE_ID)
