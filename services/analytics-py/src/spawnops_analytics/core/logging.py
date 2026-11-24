"""Structured JSON logging (structlog) with mandatory ``trace_id`` / ``event_id`` correlation.

Correlation identifiers live in :mod:`contextvars`, so they are isolated per asyncio task
(i.e. per request / Pub/Sub delivery) and are rendered on every log entry, as ``null`` when
not yet known.
"""

from __future__ import annotations

import logging
import sys
from collections.abc import Iterator, MutableMapping
from contextlib import contextmanager
from typing import Any, TextIO, cast

import structlog
from structlog.contextvars import bind_contextvars, bound_contextvars, unbind_contextvars
from structlog.typing import FilteringBoundLogger

CORRELATION_KEYS: tuple[str, ...] = ("trace_id", "event_id")


def _ensure_correlation_fields(
    _logger: Any, _method: str, event_dict: MutableMapping[str, Any]
) -> MutableMapping[str, Any]:
    for key in CORRELATION_KEYS:
        event_dict.setdefault(key, None)
    return event_dict


def _add_cloud_logging_severity(
    _logger: Any, method: str, event_dict: MutableMapping[str, Any]
) -> MutableMapping[str, Any]:
    """Google Cloud Logging reads ``severity`` (not ``level``) from structured JSON entries."""
    level = event_dict.get("level", method)
    event_dict["severity"] = "WARNING" if level == "warn" else str(level).upper()
    return event_dict


def configure_logging(level: str = "INFO", stream: TextIO | None = None) -> None:
    """Configure structlog to emit one JSON object per line."""
    structlog.configure(
        processors=[
            structlog.contextvars.merge_contextvars,
            _ensure_correlation_fields,
            structlog.processors.add_log_level,
            _add_cloud_logging_severity,
            structlog.processors.TimeStamper(fmt="iso", utc=True),
            structlog.processors.StackInfoRenderer(),
            structlog.processors.format_exc_info,
            structlog.processors.JSONRenderer(),
        ],
        wrapper_class=structlog.make_filtering_bound_logger(logging.getLevelName(level.upper())),
        logger_factory=structlog.PrintLoggerFactory(file=stream or sys.stdout),
        cache_logger_on_first_use=False,
    )


def get_logger(name: str) -> FilteringBoundLogger:
    """Return a lazily configured JSON logger tagged with ``logger_name=<name>``."""
    return cast(FilteringBoundLogger, structlog.get_logger(logger_name=name))


def bind_correlation(*, trace_id: str | None, event_id: str | None) -> None:
    """Bind correlation identifiers for the current execution context."""
    bind_contextvars(trace_id=trace_id, event_id=event_id)


def clear_correlation() -> None:
    """Remove correlation identifiers from the current execution context."""
    unbind_contextvars(*CORRELATION_KEYS)


@contextmanager
def correlation_context(*, trace_id: str | None, event_id: str | None) -> Iterator[None]:
    """Bind correlation identifiers for a block, restoring the previous values afterwards."""
    with bound_contextvars(trace_id=trace_id, event_id=event_id):
        yield
