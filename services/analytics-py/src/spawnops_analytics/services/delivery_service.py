"""Per-channel delivery acknowledgements reported by n8n (``data-model.md`` §B, FR-019).

Transitions: ``pending -> delivered`` and ``failed -> delivered`` are terminal; ``pending ->
failed`` and ``failed -> failed`` record a retryable attempt. Any acknowledgement of an already
``delivered`` record is an idempotent no-op, so a channel is never reported twice.

``alert_deliveries.last_error`` is public (``GET /api/v1/alerts``), so every failure message is
sanitized before it is persisted, even though the n8n workflow already sends fixed summaries.
"""

from __future__ import annotations

import re
import unicodedata
import uuid

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from spawnops_analytics.core.logging import get_logger
from spawnops_analytics.db.models import AlertDelivery
from spawnops_analytics.schemas.common import DeliveryChannel
from spawnops_analytics.schemas.deals import AlertDeliveryResponse, DeliveryAckRequest

__all__ = [
    "MAX_LAST_ERROR_LENGTH",
    "DeliveryNotFoundError",
    "acknowledge_delivery",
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
    if delivery.status == "delivered":
        logger.info("alert_delivery_ack_ignored", alert_id=str(alert_id), channel=channel)
        return AlertDeliveryResponse.model_validate(delivery)

    delivery.attempt_count += 1
    delivery.updated_at = func.now()
    if ack.status == "delivered":
        delivery.status = "delivered"
        delivery.delivered_at = func.now()
        delivery.last_error = None
    else:
        delivery.status = "failed"
        delivery.last_error = sanitize_error_message(ack.error_message)
    await session.flush()
    await session.refresh(delivery)
    logger.info(
        "alert_delivery_acknowledged",
        alert_id=str(alert_id),
        channel=channel,
        status=delivery.status,
        attempt_count=delivery.attempt_count,
    )
    return AlertDeliveryResponse.model_validate(delivery)
