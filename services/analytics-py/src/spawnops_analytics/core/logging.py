"""Structured JSON logging (structlog) with mandatory ``trace_id`` / ``event_id`` correlation.

Correlation identifiers live in :mod:`contextvars`, so they are isolated per asyncio task
(i.e. per request / Pub/Sub delivery) and are rendered on every log entry, as ``null`` when
not yet known.

uvicorn and other libraries log through the standard library, and an uncaught exception is
printed by the interpreter: :func:`configure_logging` renders both in the same JSON shape.
"""

from __future__ import annotations

import logging
import sys
from collections.abc import Iterator, MutableMapping
from contextlib import contextmanager
from types import TracebackType
from typing import Any, Final, TextIO, cast

import structlog
from structlog.contextvars import bind_contextvars, bound_contextvars, unbind_contextvars
from structlog.stdlib import ProcessorFormatter
from structlog.typing import FilteringBoundLogger, Processor

CORRELATION_KEYS: tuple[str, ...] = ("trace_id", "event_id")
# ``uvicorn.access`` is left alone: production disables it (``--no-access-log``).
UVICORN_LOGGERS: Final[tuple[str, ...]] = ("uvicorn", "uvicorn.error")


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


def _add_stdlib_logger_name(
    _logger: Any, _method: str, event_dict: MutableMapping[str, Any]
) -> MutableMapping[str, Any]:
    event_dict["logger_name"] = event_dict["_record"].name
    return event_dict


class _JsonLogHandler(logging.StreamHandler[TextIO]):
    """The root handler owned by :func:`configure_logging`, which replaces it on every call."""


def _route_standard_library_logging(processors: list[Processor], stream: TextIO) -> None:
    """Render ``logging`` records with the structlog processors; logger levels do not change."""
    handler = _JsonLogHandler(stream)
    handler.setFormatter(
        ProcessorFormatter(
            foreign_pre_chain=[_add_stdlib_logger_name, *processors],
            processors=[
                ProcessorFormatter.remove_processors_meta,
                structlog.processors.JSONRenderer(),
            ],
        )
    )
    root = logging.getLogger()
    for previous in [h for h in root.handlers if isinstance(h, _JsonLogHandler)]:
        root.removeHandler(previous)
    root.addHandler(handler)
    # uvicorn installs its plain-text handlers before it imports the app.
    for name in UVICORN_LOGGERS:
        uvicorn_logger = logging.getLogger(name)
        uvicorn_logger.handlers.clear()
        uvicorn_logger.propagate = True


def _log_uncaught_exception(
    exc_type: type[BaseException], exc: BaseException, traceback: TracebackType | None
) -> None:
    """``sys.excepthook``: a failed startup (e.g. a missing setting) is one JSON entry."""
    get_logger(__name__).critical(
        "uncaught_exception",
        error_type=exc_type.__name__,
        exc_info=(exc_type, exc, traceback),
    )


def configure_logging(level: str = "INFO", stream: TextIO | None = None) -> None:
    """Make structlog, ``logging`` and uncaught exceptions emit one JSON object per line.

    ``level`` applies to structlog only.
    """
    output = stream or sys.stdout
    processors: list[Processor] = [
        structlog.contextvars.merge_contextvars,
        _ensure_correlation_fields,
        structlog.processors.add_log_level,
        _add_cloud_logging_severity,
        structlog.processors.TimeStamper(fmt="iso", utc=True),
        structlog.processors.StackInfoRenderer(),
        structlog.processors.format_exc_info,
    ]
    structlog.configure(
        processors=[*processors, structlog.processors.JSONRenderer()],
        wrapper_class=structlog.make_filtering_bound_logger(logging.getLevelName(level.upper())),
        logger_factory=structlog.PrintLoggerFactory(file=output),
        cache_logger_on_first_use=False,
    )
    _route_standard_library_logging(processors, output)
    sys.excepthook = _log_uncaught_exception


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
