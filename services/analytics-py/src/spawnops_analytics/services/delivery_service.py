"""Per-channel delivery acknowledgements reported by n8n (``data-model.md`` §3 and §4.A).

Every ack locks the row (``SELECT ... FOR UPDATE``) and increments ``attempt_count``:

* ``delivered`` (from ``pending`` or ``failed``) is terminal and clears ``next_retry_at``.
* ``failed`` below ``max_attempts`` backs off: ``next_retry_at = now() + retry_backoff(attempt)``
  (``5m -> 30m -> 2h -> 6h``, capped at 6h; FR-015), so ``GET /api/v1/alerts/pending`` skips the
  delivery until then and newer alerts are never blocked (FR-016).
* ``failed`` reaching ``max_attempts`` becomes the terminal ``dead_letter`` status (FR-017).

Acks of an already ``delivered`` or ``dead_letter`` record are idempotent no-ops, so a channel is
never reported twice and a dead-lettered delivery is never retried automatically.

``alert_deliveries.last_error`` is public (``GET /api/v1/alerts``), so every failure message is
sanitized before it is persisted, even though the n8n workflow already sends fixed summaries.
"""

from __future__ import annotations

import re
import unicodedata
import uuid
from datetime import timedelta
from typing import Final

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from spawnops_analytics.core.logging import get_logger
from spawnops_analytics.db.models import AlertDelivery
from spawnops_analytics.schemas.common import DeliveryChannel
from spawnops_analytics.schemas.deals import AlertDeliveryResponse, DeliveryAckRequest

__all__ = [
    "MAX_LAST_ERROR_LENGTH",
    "RETRY_BACKOFF_SCHEDULE",
    "TERMINAL_DELIVERY_STATUSES",
    "DeliveryNotFoundError",
    "acknowledge_delivery",
    "retry_backoff",
    "sanitize_error_message",
]

logger = get_logger(__name__)

MAX_LAST_ERROR_LENGTH = 200
_ELLIPSIS = "…"

# Order matters: webhook URLs and bearer tokens are redacted before the broader bot-token shape.
_REDACTIONS: tuple[tuple[re.Pattern[str], str], ...] = (
    (
        re.compile(
            r"https?://(?:[a-z0-9-]+\.)?discord(?:app)?\.com/api/(?:v\d+/)?webhooks/\S*",
            re.IGNORECASE,
        ),
        "[REDACTED_DISCORD_WEBHOOK]",
    ),
    # No word-boundary anchors: a secret glued to preceding text must still be redacted.
    (re.compile(r"(Bearer)\s+\S+", re.IGNORECASE), r"\1 [REDACTED]"),
    # Telegram bot tokens ("<bot id>:<secret>"), with or without the "bot" URL path prefix.
    (
        re.compile(r"(bot)?\d{5,}:[A-Za-z0-9_-]{20,}", re.IGNORECASE),
        r"\1[REDACTED_BOT_TOKEN]",
    ),
)
_WHITESPACE_RUN = re.compile(r"\s+")

# Delay after failed attempt 1, 2, 3, 4; later attempts (max_attempts > 5) reuse the last step.
RETRY_BACKOFF_SCHEDULE: Final[tuple[timedelta, ...]] = (
    timedelta(minutes=5),
    timedelta(minutes=30),
    timedelta(hours=2),
    timedelta(hours=6),
)
TERMINAL_DELIVERY_STATUSES: Final = frozenset({"delivered", "dead_letter"})


def retry_backoff(attempt: int) -> timedelta:
    """Delay before a delivery that failed its ``attempt``-th try (1-based) is polled again."""
    if attempt < 1:
        msg = f"attempt must be >= 1, got {attempt}"
        raise ValueError(msg)
    return RETRY_BACKOFF_SCHEDULE[min(attempt, len(RETRY_BACKOFF_SCHEDULE)) - 1]


def _strip_control_characters(message: str) -> str:
    # Control characters (Cc: newlines, tabs, ESC, DEL, C1) become spaces; invisible format
    # characters (Cf: zero-width, bidi overrides) are dropped so they cannot split a secret.
    kept: list[str] = []
    for char in message:
        category = unicodedata.category(char)
        if category == "Cc":
            kept.append(" ")
        elif category != "Cf":
            kept.append(char)
    return _WHITESPACE_RUN.sub(" ", "".join(kept)).strip()


def sanitize_error_message(message: str | None) -> str | None:
    """Return a single-line, secret-free ``last_error`` of at most 200 characters (or ``None``)."""
    if message is None:
        return None
    sanitized = _strip_control_characters(message)
    for pattern, replacement in _REDACTIONS:
        sanitized = pattern.sub(replacement, sanitized)
    if len(sanitized) > MAX_LAST_ERROR_LENGTH:
        sanitized = sanitized[: MAX_LAST_ERROR_LENGTH - len(_ELLIPSIS)].rstrip() + _ELLIPSIS
    return sanitized or None


class DeliveryNotFoundError(Exception):
    """No delivery record exists for the alert and channel (404)."""


async def acknowledge_delivery(
    session: AsyncSession,
    alert_id: uuid.UUID,
    channel: DeliveryChannel,
    ack: DeliveryAckRequest,
) -> AlertDeliveryResponse:
    """Apply one delivery outcome; the caller owns the transaction."""
    delivery = await session.scalar(
        select(AlertDelivery)
        .where(AlertDelivery.alert_id == alert_id, AlertDelivery.channel == channel)
        .with_for_update()
    )
    if delivery is None:
        raise DeliveryNotFoundError
    if delivery.status in TERMINAL_DELIVERY_STATUSES:
        logger.info(
            "alert_delivery_ack_ignored",
            alert_id=str(alert_id),
            channel=channel,
            status=delivery.status,
        )
        return AlertDeliveryResponse.model_validate(delivery)

    attempt = delivery.attempt_count + 1
    delivery.attempt_count = attempt
    # One transaction-wide now(): next_retry_at - updated_at is exactly the backoff step.
    delivery.updated_at = func.now()
    if ack.status == "delivered":
        delivery.status = "delivered"
        delivery.delivered_at = func.now()
        delivery.next_retry_at = None
        delivery.last_error = None
    else:
        delivery.last_error = sanitize_error_message(ack.error_message)
        if attempt >= delivery.max_attempts:
            delivery.status = "dead_letter"
            delivery.next_retry_at = None
        else:
            delivery.status = "failed"
            delivery.next_retry_at = func.now() + retry_backoff(attempt)
    await session.flush()
    await session.refresh(delivery)
    logger.info(
        "alert_delivery_acknowledged",
        alert_id=str(alert_id),
        channel=channel,
        status=delivery.status,
        attempt_count=delivery.attempt_count,
        max_attempts=delivery.max_attempts,
        next_retry_at=(
            None if delivery.next_retry_at is None else delivery.next_retry_at.isoformat()
        ),
    )
    return AlertDeliveryResponse.model_validate(delivery)
