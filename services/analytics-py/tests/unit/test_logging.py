"""Unit tests for structured JSON logging with mandatory correlation fields (T009)."""

from __future__ import annotations

import asyncio
import io
import json
import logging
from typing import Any

import pytest

from spawnops_analytics.core.logging import (
    bind_correlation,
    clear_correlation,
    configure_logging,
    correlation_context,
    get_logger,
)


@pytest.fixture
def stream() -> io.StringIO:
    buffer = io.StringIO()
    configure_logging(level="DEBUG", stream=buffer)
    clear_correlation()
    return buffer


def _entries(buffer: io.StringIO) -> list[dict[str, Any]]:
    return [json.loads(line) for line in buffer.getvalue().splitlines() if line]


def test_every_entry_is_json_with_trace_and_event_ids(stream: io.StringIO) -> None:
    get_logger("test").info("price_snapshot_recorded", listing_id="abc")

    (entry,) = _entries(stream)
    assert entry["event"] == "price_snapshot_recorded"
    assert entry["level"] == "info"
    assert entry["listing_id"] == "abc"
    assert entry["logger_name"] == "test"
    assert entry["trace_id"] is None
    assert entry["event_id"] is None
    assert entry["timestamp"].endswith("Z")


def test_bound_correlation_ids_appear_on_every_entry(stream: io.StringIO) -> None:
    bind_correlation(trace_id="run-1234abcd", event_id="3f8a4b2c-9d1e-4f7a-8b2e-1c5d6e7f8a9b")
    log = get_logger("test")
    log.info("first")
    log.warning("second")

    entries = _entries(stream)
    assert [e["trace_id"] for e in entries] == ["run-1234abcd", "run-1234abcd"]
    assert {e["event_id"] for e in entries} == {"3f8a4b2c-9d1e-4f7a-8b2e-1c5d6e7f8a9b"}


def test_correlation_context_restores_previous_values(stream: io.StringIO) -> None:
    log = get_logger("test")
    with correlation_context(trace_id="run-inner123", event_id="evt"):
        log.info("inside")
    log.info("outside")

    inside, outside = _entries(stream)
    assert inside["trace_id"] == "run-inner123"
    assert outside["trace_id"] is None
    assert outside["event_id"] is None


async def test_correlation_is_isolated_between_concurrent_tasks(stream: io.StringIO) -> None:
    log = get_logger("test")

    async def handle(trace_id: str) -> None:
        with correlation_context(trace_id=trace_id, event_id=f"evt-{trace_id}"):
            await asyncio.sleep(0)
            log.info("handled")

    await asyncio.gather(handle("trace-aaaa"), handle("trace-bbbb"))

    pairs = {(e["trace_id"], e["event_id"]) for e in _entries(stream)}
    assert pairs == {("trace-aaaa", "evt-trace-aaaa"), ("trace-bbbb", "evt-trace-bbbb")}


def test_level_filtering(stream: io.StringIO) -> None:
    configure_logging(level="WARNING", stream=stream)
    log = get_logger("test")
    log.info("dropped")
    log.error("kept")

    assert [e["event"] for e in _entries(stream)] == ["kept"]


def test_module_level_logger_honours_later_configuration() -> None:
    early = get_logger("module.level")
    buffer = io.StringIO()
    configure_logging(level="INFO", stream=buffer)
    early.info("after_configure")

    (entry,) = _entries(buffer)
    assert entry["logger_name"] == "module.level"


@pytest.mark.parametrize(
    ("method", "severity"),
    [
        ("debug", "DEBUG"),
        ("info", "INFO"),
        ("warning", "WARNING"),
        ("error", "ERROR"),
        ("critical", "CRITICAL"),
    ],
)
def test_entries_carry_google_cloud_logging_severity(
    stream: io.StringIO, method: str, severity: str
) -> None:
    getattr(get_logger("test"), method)("something_happened")

    (entry,) = _entries(stream)
    assert entry["severity"] == severity


def test_standard_library_records_are_json_with_correlation(stream: io.StringIO) -> None:
    """Libraries and uvicorn use ``logging``, not structlog: their entries need the same shape."""
    with correlation_context(trace_id="trace-stdlib", event_id="evt-stdlib"):
        logging.getLogger("some.library").warning("connection to %s lost", "host")

    (entry,) = _entries(stream)
    assert entry["event"] == "connection to host lost"
    assert (entry["level"], entry["severity"]) == ("warning", "WARNING")
    assert entry["logger_name"] == "some.library"
    assert (entry["trace_id"], entry["event_id"]) == ("trace-stdlib", "evt-stdlib")
    assert entry["timestamp"].endswith("Z")


def test_standard_library_exceptions_stay_on_one_line(stream: io.StringIO) -> None:
    try:
        raise ValueError("probe failure")
    except ValueError:
        logging.getLogger("some.library").exception("request failed")

    (entry,) = _entries(stream)
    assert entry["severity"] == "ERROR"
    assert entry["exception"].startswith("Traceback (most recent call last):")
    assert entry["exception"].endswith("ValueError: probe failure")


def test_reconfiguring_does_not_duplicate_standard_library_entries(stream: io.StringIO) -> None:
    configure_logging(level="DEBUG", stream=stream)
    logging.getLogger("some.library").error("once")

    assert [e["event"] for e in _entries(stream)] == ["once"]
