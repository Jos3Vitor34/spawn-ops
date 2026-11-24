"""FastAPI dependencies: database sessions, Operator Bearer auth, and Google OIDC push auth.

* ``require_operator_token`` guards catalog mutations and delivery acks (FR-004a) with a
  constant-time comparison against ``OPERATOR_API_TOKEN``.
* ``verify_pubsub_oidc_token`` guards the Pub/Sub push endpoint (Constitution Principle IV):
  the Google-signed OIDC JWT must have a valid signature and expiry, a Google issuer, the
  configured audience, and a verified ``email`` equal to the authorized push service account.
  Verification is skipped only when ``PUBSUB_OIDC_VERIFY=false`` (local development).

Tokens are never logged or echoed back; rejections return a generic ``401``.
"""

from __future__ import annotations

import hmac
import re
import threading
import time
from collections.abc import AsyncIterator, Callable, Mapping
from typing import Annotated, Any, Final

from fastapi import Depends, HTTPException, Request, status
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from google.auth import exceptions as google_auth_exceptions
from google.auth.transport import requests as google_requests
from google.oauth2 import id_token
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker
from starlette.concurrency import run_in_threadpool

from spawnops_analytics.core.config import Settings
from spawnops_analytics.core.logging import get_logger

__all__ = [
    "CachingCertsRequest",
    "OidcClaims",
    "get_app_settings",
    "get_db_session",
    "require_operator_token",
    "verify_pubsub_oidc_token",
]

OidcClaims = Mapping[str, Any] | None

OIDC_CLOCK_SKEW_SECONDS: Final = 10
CERTS_FETCH_TIMEOUT_SECONDS: Final = 5.0
CERTS_CACHE_MAX_TTL_SECONDS: Final = 6 * 60 * 60
_MAX_AGE: Final = re.compile(r"(?:^|,)\s*max-age\s*=\s*(\d+)", re.IGNORECASE)
_UNAUTHORIZED_HEADERS: Final = {"WWW-Authenticate": "Bearer"}

logger = get_logger(__name__)
_bearer_scheme = HTTPBearer(auto_error=False)


class CachingCertsRequest:
    """``google.auth`` transport that caches successful GETs for their ``max-age``.

    Google's OIDC signing certificates rotate slowly and are served with
    ``Cache-Control: max-age``; caching them avoids an outbound HTTPS round trip on every push
    and the short timeout keeps a slow certificate endpoint from pinning threadpool workers.
    Responses without a positive ``max-age`` (or with ``no-store``) and non-200 responses are
    never cached. The TTL is capped at ``CERTS_CACHE_MAX_TTL_SECONDS``.
    """

    def __init__(
        self,
        inner: Callable[..., Any],
        *,
        timeout_seconds: float = CERTS_FETCH_TIMEOUT_SECONDS,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self._inner = inner
        self.timeout_seconds = timeout_seconds
        self._clock = clock
        self._lock = threading.Lock()
        self._cache: dict[str, tuple[float, Any]] = {}

    @staticmethod
    def _ttl_seconds(response: Any) -> int:
        if getattr(response, "status", None) != status.HTTP_200_OK:
            return 0
        headers = {str(k).lower(): str(v) for k, v in dict(response.headers or {}).items()}
        cache_control = headers.get("cache-control", "")
        if "no-store" in cache_control.lower():
            return 0
        match = _MAX_AGE.search(cache_control)
        return min(int(match.group(1)), CERTS_CACHE_MAX_TTL_SECONDS) if match else 0

    def __call__(
        self,
        url: str,
        method: str = "GET",
        body: Any = None,
        headers: Any = None,
        timeout: float | None = None,
        **kwargs: Any,
    ) -> Any:
        cacheable = method.upper() == "GET" and body is None
        if cacheable:
            with self._lock:
                cached = self._cache.get(url)
            if cached is not None and cached[0] > self._clock():
                return cached[1]
        response = self._inner(
            url,
            method=method,
            body=body,
            headers=headers,
            timeout=timeout if timeout is not None else self.timeout_seconds,
            **kwargs,
        )
        ttl = self._ttl_seconds(response) if cacheable else 0
        if ttl > 0:
            with self._lock:
                self._cache[url] = (self._clock() + ttl, response)
        return response


# One cached transport (and pooled ``requests.Session``) per process for certificate downloads.
google_certs_request = CachingCertsRequest(google_requests.Request())


def get_app_settings(request: Request) -> Settings:
    """Return the settings bound to the running application."""
    settings: Settings = request.app.state.settings
    return settings


async def get_db_session(request: Request) -> AsyncIterator[AsyncSession]:
    """Yield a session; callers own the transaction boundaries (``session.begin()``)."""
    factory: async_sessionmaker[AsyncSession] = request.app.state.session_factory
    async with factory() as session:
        yield session


def _unauthorized() -> HTTPException:
    return HTTPException(
        status_code=status.HTTP_401_UNAUTHORIZED,
        detail="Unauthorized",
        headers=_UNAUTHORIZED_HEADERS,
    )


BearerCredentials = Annotated[HTTPAuthorizationCredentials | None, Depends(_bearer_scheme)]
AppSettings = Annotated[Settings, Depends(get_app_settings)]


def require_operator_token(credentials: BearerCredentials, settings: AppSettings) -> None:
    """Reject the request with ``401`` unless it carries the operator Bearer token."""
    if credentials is None or not credentials.credentials:
        raise _unauthorized()
    expected = settings.operator_api_token.get_secret_value().encode()
    if not hmac.compare_digest(credentials.credentials.encode(), expected):
        logger.warning("operator_token_rejected")
        raise _unauthorized()


def _verify_google_id_token(token: str, audience: str) -> Mapping[str, Any]:
    claims: Mapping[str, Any] = id_token.verify_oauth2_token(  # type: ignore[no-untyped-call]
        token,
        google_certs_request,
        audience=audience,
        clock_skew_in_seconds=OIDC_CLOCK_SKEW_SECONDS,
    )
    return claims


async def verify_pubsub_oidc_token(
    credentials: BearerCredentials, settings: AppSettings
) -> OidcClaims:
    """Verify the Pub/Sub push OIDC JWT and return its claims (``None`` when disabled)."""
    if not settings.pubsub_oidc_verify:
        return None
    if credentials is None or not credentials.credentials:
        logger.warning("pubsub_oidc_token_rejected", reason="missing_bearer_token")
        raise _unauthorized()
    # Guaranteed by Settings validation whenever verification is enabled.
    audience = settings.pubsub_oidc_audience or ""
    expected_email = settings.pubsub_push_sa_email or ""
    try:
        claims = await run_in_threadpool(_verify_google_id_token, credentials.credentials, audience)
    except google_auth_exceptions.TransportError as exc:
        logger.error("pubsub_oidc_certs_unavailable", error_type=type(exc).__name__)
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE, detail="Service Unavailable"
        ) from exc
    except (ValueError, KeyError, google_auth_exceptions.GoogleAuthError) as exc:
        logger.warning(
            "pubsub_oidc_token_rejected", reason="invalid_token", error_type=type(exc).__name__
        )
        raise _unauthorized() from exc

    email = claims.get("email")
    if (
        not isinstance(email, str)
        or claims.get("email_verified") is not True
        or not hmac.compare_digest(email.encode(), expected_email.encode())
    ):
        logger.warning("pubsub_oidc_token_rejected", reason="unauthorized_service_account")
        raise _unauthorized()
    return claims
