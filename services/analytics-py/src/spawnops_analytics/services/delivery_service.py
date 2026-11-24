"""Per-channel delivery acknowledgements reported by n8n (``data-model.md`` §B, FR-019).

Transitions: ``pending -> delivered`` and ``failed -> delivered`` are terminal; ``pending ->
failed`` and ``failed -> failed`` record a retryable attempt. Any acknowledgement of an already
``delivered`` record is an idempotent no-op, so a channel is never reported twice.
"""

from __future__ import annotations

import uuid

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from spawnops_analytics.core.logging import get_logger
from spawnops_analytics.db.models import AlertDelivery
from spawnops_analytics.schemas.common import DeliveryChannel
from spawnops_analytics.schemas.deals import AlertDeliveryResponse, DeliveryAckRequest

__all__ = ["DeliveryNotFoundError", "acknowledge_delivery"]

logger = get_logger(__name__)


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
        delivery.last_error = ack.error_message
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
