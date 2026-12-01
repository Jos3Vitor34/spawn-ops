"""Async client for collector-go ``GET /internal/v1/search`` (R-001, Constitution v1.2.0 I).

This is the single bounded, read-only synchronous call analytics-py may make to collector-go,
and only on comparison cache misses. On Cloud Run every call carries a Google-signed OIDC ID
token minted from the metadata server for the collector-go URL (the audience), so the
``roles/run.invoker`` IAM check at the collector's edge authenticates analytics-py. The GCP
trace context is propagated in ``X-Cloud-Trace-Context`` so both services log the same
``trace_id``.

Every failure (token, transport, timeout, non-200, contract violation) becomes a
:class:`CollectorSearchError` with a fixed, sanitized reason: URLs, tokens and upstream bodies
never reach logs or API responses.
"""

from __future__ import annotations

import asyncio
from typing import Final, Protocol

import httpx
from google.auth.transport import requests as google_requests
from google.oauth2 import id_token
from pydantic import ValidationError

from spawnops_analytics.schemas.compare import MAX_OFFERS_PER_STOREFRONT, CollectorSearchResult

SEARCH_PATH: Final = "/internal/v1/search"
CLOUD_TRACE_HEADER: Final = "X-Cloud-Trace-Context"
USER_AGENT: Final = "spawnops-analytics/2.0"


class CollectorSearchError(Exception):
    """collector-go search failed; ``str(error)`` is a sanitized, URL-free reason."""


class CollectorSearch(Protocol):
    """What the comparison service needs from collector-go (fakes implement it in tests)."""

    async def search(
        self, query: str, currency: str | None, *, trace_id: str | None
    ) -> CollectorSearchResult: ...


class CollectorSearchClient:
    """``httpx.AsyncClient`` wrapper bound to one collector-go origin."""

    def __init__(
        self,
        base_url: str,
        *,
        timeout_seconds: float,
        oidc_enabled: bool,
        transport: httpx.AsyncBaseTransport | None = None,
    ) -> None:
        self._audience = base_url.rstrip("/")
        self._oidc_enabled = oidc_enabled
        self._http = httpx.AsyncClient(
            base_url=self._audience,
            timeout=httpx.Timeout(timeout_seconds),
            transport=transport,
            follow_redirects=False,
            headers={"Accept": "application/json", "User-Agent": USER_AGENT},
        )

    async def aclose(self) -> None:
        await self._http.aclose()

    async def search(
        self, query: str, currency: str | None, *, trace_id: str | None
    ) -> CollectorSearchResult:
        """Run one fan-out search (both currencies when ``currency`` is None)."""
        headers: dict[str, str] = {}
        if trace_id:
            headers[CLOUD_TRACE_HEADER] = f"{trace_id}/1"
        if self._oidc_enabled:
            headers["Authorization"] = f"Bearer {await self._fetch_id_token()}"
        params = {"q": query, "limit": str(MAX_OFFERS_PER_STOREFRONT)}
        if currency is not None:
            params["currency"] = currency

        try:
            response = await self._http.get(SEARCH_PATH, params=params, headers=headers)
        except httpx.TimeoutException:
            msg = "collector search timed out"
            raise CollectorSearchError(msg) from None
        except httpx.HTTPError:
            msg = "collector search unreachable"
            raise CollectorSearchError(msg) from None

        if response.status_code != httpx.codes.OK:
            msg = f"collector search returned HTTP {response.status_code}"
            raise CollectorSearchError(msg)
        try:
            return CollectorSearchResult.model_validate_json(response.content)
        except ValidationError:
            msg = "invalid collector search response"
            raise CollectorSearchError(msg) from None

    async def _fetch_id_token(self) -> str:
        """Mint an ID token for the collector audience (blocking metadata call off the loop)."""
        try:
            token: str = await asyncio.to_thread(
                id_token.fetch_id_token, google_requests.Request(), self._audience
            )
        except Exception:
            msg = "could not obtain a collector OIDC ID token"
            raise CollectorSearchError(msg) from None
        return token
