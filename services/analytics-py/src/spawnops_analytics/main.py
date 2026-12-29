"""FastAPI application factory for analytics-py.

``uvicorn spawnops_analytics.main:app`` builds the app lazily on first attribute access, so
importing this module never requires runtime settings (tests build apps via ``create_app``).

Cross-cutting behavior wired here:

* ``TraceContextMiddleware`` binds a ``trace_id`` for every request (from Cloud Run's
  ``X-Cloud-Trace-Context`` header, or a generated one) and logs request completion.
* Error handlers never leak internals: request validation errors omit the offending input,
  database errors become a generic ``503`` and anything else a generic ``500``.
* ``SecurityHeadersMiddleware`` adds the browser security headers to every response.
* The public comparison API gets a per-instance per-caller rate limiter (``429`` with
  ``Retry-After``) and, when ``COLLECTOR_SEARCH_URL`` is set, an OIDC collector-go search client
  closed on shutdown.
"""

from __future__ import annotations

import re
import time
import uuid
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from typing import Any, Final

import structlog
from fastapi import FastAPI, Request, status
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, async_sessionmaker
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from spawnops_analytics.api.routes import catalog, compare, deals, health, ingestion
from spawnops_analytics.api.routes.compare import RateLimitExceededError
from spawnops_analytics.core.config import Settings, get_settings
from spawnops_analytics.core.logging import configure_logging, correlation_context, get_logger
from spawnops_analytics.core.security_headers import (
    API_SECURITY_HEADERS,
    SecurityHeadersMiddleware,
)
from spawnops_analytics.db.base import create_engine, create_session_factory
from spawnops_analytics.schemas.compare import RateLimitErrorResponse
from spawnops_analytics.services.catalog_service import CatalogService
from spawnops_analytics.services.collector_client import CollectorSearch, CollectorSearchClient
from spawnops_analytics.services.deal_engine import Clock, utc_now
from spawnops_analytics.services.manifest_exporter import ManifestWriter, build_manifest_writer
from spawnops_analytics.services.rate_limiter import SlidingWindowRateLimiter

__all__ = ["create_app"]

CLOUD_TRACE_HEADER: Final = b"x-cloud-trace-context"
TRACE_ID_STATE_KEY: Final = "trace_id"
# TimeoutError is a subclass of OSError.
TRANSIENT_ERRORS: Final[tuple[type[Exception], ...]] = (SQLAlchemyError, OSError)
_CLOUD_TRACE_ID: Final = re.compile(rb"^([0-9a-fA-F]{32})(?:/|$)")

logger = get_logger(__name__)


def _trace_id_from_headers(headers: list[tuple[bytes, bytes]]) -> str:
    for name, value in headers:
        if name.lower() == CLOUD_TRACE_HEADER:
            match = _CLOUD_TRACE_ID.match(value)
            if match:
                return match.group(1).decode().lower()
    return uuid.uuid4().hex


class TraceContextMiddleware:
    """Pure ASGI middleware binding ``trace_id`` to structlog contextvars per request."""

    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return

        status_code = status.HTTP_500_INTERNAL_SERVER_ERROR
        started = time.perf_counter()

        async def send_with_status(message: Message) -> None:
            nonlocal status_code
            if message["type"] == "http.response.start":
                status_code = message["status"]
            await send(message)

        trace_id = _trace_id_from_headers(scope["headers"])
        # Also kept on the request state: the generic 500 handler runs in Starlette's
        # ServerErrorMiddleware, outside this middleware's contextvars scope.
        scope.setdefault("state", {})[TRACE_ID_STATE_KEY] = trace_id
        with correlation_context(trace_id=trace_id, event_id=None):
            try:
                await self.app(scope, receive, send_with_status)
            finally:
                logger.info(
                    "http_request_completed",
                    method=scope["method"],
                    path=scope["path"],
                    status_code=status_code,
                    duration_ms=int((time.perf_counter() - started) * 1000),
                )


async def _validation_error_handler(_request: Request, exc: Exception) -> JSONResponse:
    assert isinstance(exc, RequestValidationError)  # noqa: S101 - registered for this type
    detail = [
        {"loc": list(error["loc"]), "msg": error["msg"], "type": error["type"]}
        for error in exc.errors()
    ]
    return JSONResponse(
        status_code=status.HTTP_422_UNPROCESSABLE_CONTENT, content={"detail": detail}
    )


async def _transient_error_handler(_request: Request, exc: Exception) -> JSONResponse:
    # SQLAlchemy errors, plus raw OSError/TimeoutError that asyncpg raises when the database
    # is unreachable at connect time (cold start, network blip).
    logger.error("database_unavailable", error_type=type(exc).__name__)
    return JSONResponse(
        status_code=status.HTTP_503_SERVICE_UNAVAILABLE, content={"detail": "Service Unavailable"}
    )


async def _rate_limit_handler(request: Request, exc: Exception) -> JSONResponse:
    assert isinstance(exc, RateLimitExceededError)  # noqa: S101 - registered for this type
    trace_id = getattr(request.state, TRACE_ID_STATE_KEY, None) or ""
    body = RateLimitErrorResponse(
        detail="Too Many Requests",
        retry_after_seconds=exc.retry_after_seconds,
        trace_id=trace_id,
    )
    return JSONResponse(
        status_code=status.HTTP_429_TOO_MANY_REQUESTS,
        content=body.model_dump(),
        headers={"Retry-After": str(exc.retry_after_seconds)},
    )


async def _unhandled_error_handler(request: Request, exc: Exception) -> JSONResponse:
    trace_id = getattr(request.state, TRACE_ID_STATE_KEY, None)
    with correlation_context(trace_id=trace_id, event_id=None):
        logger.error("unhandled_exception", error_type=type(exc).__name__, exc_info=exc)
    return JSONResponse(
        status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
        content={"detail": "Internal Server Error"},
        headers=API_SECURITY_HEADERS,
    )


def create_app(
    settings: Settings | None = None,
    *,
    session_factory: async_sessionmaker[AsyncSession] | None = None,
    manifest_writer: ManifestWriter | None = None,
    clock: Clock = utc_now,
    collector_client: CollectorSearch | None = None,
) -> FastAPI:
    """Build the analytics-py application.

    Tests inject ``session_factory`` (and optionally ``manifest_writer``, a fixed UTC ``clock``
    for ingestion timestamp checks and a fake ``collector_client``); otherwise an engine
    is created from ``DATABASE_URL`` (no connection is opened until the first query) and
    disposed on shutdown.
    """
    if not structlog.is_configured():
        configure_logging()
    settings = settings or get_settings()
    owned_engine: AsyncEngine | None = None
    if session_factory is None:
        owned_engine = create_engine(settings.database_url.get_secret_value())
        session_factory = create_session_factory(owned_engine)
    owned_collector: CollectorSearchClient | None = None
    if collector_client is None and settings.collector_search_url is not None:
        owned_collector = CollectorSearchClient(
            settings.collector_search_url,
            timeout_seconds=settings.collector_search_timeout_seconds,
            oidc_enabled=settings.collector_oidc_enabled,
        )
        collector_client = owned_collector

    @asynccontextmanager
    async def lifespan(_app: FastAPI) -> AsyncIterator[None]:
        yield
        if owned_collector is not None:
            await owned_collector.aclose()
        if owned_engine is not None:
            await owned_engine.dispose()

    app = FastAPI(
        title="SpawnOps Analytics, Price Comparison & Deal Intelligence API",
        version="2.0.0",
        lifespan=lifespan,
    )
    app.state.settings = settings
    app.state.session_factory = session_factory
    app.state.clock = clock
    app.state.catalog_service = CatalogService(
        session_factory, manifest_writer or build_manifest_writer(settings)
    )
    app.state.collector_client = collector_client
    app.state.compare_rate_limiter = SlidingWindowRateLimiter(
        settings.compare_rate_limit_requests, settings.compare_rate_limit_window_seconds
    )

    app.add_exception_handler(RequestValidationError, _validation_error_handler)
    app.add_exception_handler(RateLimitExceededError, _rate_limit_handler)
    for transient in TRANSIENT_ERRORS:
        app.add_exception_handler(transient, _transient_error_handler)
    app.add_exception_handler(Exception, _unhandled_error_handler)
    app.add_middleware(TraceContextMiddleware)
    app.add_middleware(
        SecurityHeadersMiddleware,
        docs_paths=(app.docs_url, app.redoc_url, app.swagger_ui_oauth2_redirect_url),
    )

    for router in (health.router, catalog.router, compare.router, deals.router, ingestion.router):
        app.include_router(router)
    return app


def __getattr__(name: str) -> Any:
    """Build the module-level ``app`` lazily for ``uvicorn spawnops_analytics.main:app``."""
    if name == "app":
        application = create_app()
        globals()["app"] = application
        return application
    msg = f"module {__name__!r} has no attribute {name!r}"
    raise AttributeError(msg)
