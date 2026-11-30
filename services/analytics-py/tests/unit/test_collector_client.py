"""Async OIDC client for collector-go GET /internal/v1/search (T013, R-001)."""

from __future__ import annotations

import json
from collections.abc import Callable
from typing import Any

import httpx
import pytest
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
                "storefront": "nuuvem",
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


async def test_oidc_id_token_is_minted_for_the_collector_audience(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    audiences: list[str] = []

    def fake_fetch_id_token(_request: object, audience: str) -> str:
        audiences.append(audience)
        return "header.payload.signature"

    monkeypatch.setattr(id_token, "fetch_id_token", fake_fetch_id_token)
    requests: list[httpx.Request] = []
    client = make_client(ok(search_body()), oidc_enabled=True, requests=requests)

    await client.search("hades", "USD", trace_id=TRACE_ID)

    assert audiences == [BASE_URL]
    assert requests[0].headers["Authorization"] == "Bearer header.payload.signature"


async def test_oidc_token_failure_is_a_sanitized_collector_error(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def broken(_request: object, _audience: str) -> str:
        msg = "metadata server said secret-detail"
        raise RuntimeError(msg)

    monkeypatch.setattr(id_token, "fetch_id_token", broken)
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
