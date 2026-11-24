"""OIDC-protected Cloud Pub/Sub push consumer for ``raw-game-prices`` (US2).

Status codes encode Pub/Sub redelivery semantics:

* ``200`` acknowledges the message: recorded, duplicate ``event_id``, out-of-order, or a
  paused listing / inactive game.
* ``422`` is a permanent rejection (malformed envelope or event, inconsistent prices,
  ``collected_at`` beyond ``now + 5 min``, unknown listing, identity mismatch): Pub/Sub
  retries it up to ``max_delivery_attempts = 5`` and then routes it to ``raw-game-prices-dlq``.
* ``503`` is a transient database failure: Pub/Sub retries with exponential backoff.

The envelope is parsed by hand (not as a FastAPI body parameter) so that OIDC is verified
before any payload handling and every rejection is logged with its correlation identifiers.
Response bodies never echo payload values, exception messages, or stack traces.
"""

from __future__ import annotations

import base64
import binascii
from typing import Annotated, Any, Final, Literal

from fastapi import APIRouter, Depends, HTTPException, Request, status
from pydantic import ValidationError
from sqlalchemy.exc import SQLAlchemyError

from spawnops_analytics.api.deps import OidcClaims, get_app_settings, verify_pubsub_oidc_token
from spawnops_analytics.core.config import Settings
from spawnops_analytics.core.logging import correlation_context, get_logger
from spawnops_analytics.schemas.events import PriceCollectedEvent, PubSubPushEnvelope
from spawnops_analytics.services.deal_engine import (
    DealEngineError,
    FutureCollectedAtError,
    IngestionResult,
    ListingIdentityMismatchError,
    UnknownListingError,
    process_price_event,
)

router = APIRouter(tags=["ingestion"])
logger = get_logger(__name__)

IngestionOutcome = Literal["recorded", "duplicate", "out_of_order", "monitoring_paused"]
_UNPROCESSABLE: Final = "Unprocessable Pub/Sub message"


def _outcome(result: IngestionResult) -> IngestionOutcome:
    if result.duplicate:
        return "duplicate"
    if result.stale:
        return "out_of_order"
    if result.monitoring_paused:
        return "monitoring_paused"
    return "recorded"


def _error_summary(exc: ValidationError) -> list[dict[str, Any]]:
    """Locations and error types only: never the offending input values."""
    return [{"loc": list(error["loc"]), "type": error["type"]} for error in exc.errors()]


def _reject(reason: str, message_id: str | None, **fields: Any) -> HTTPException:
    logger.warning("pubsub_message_rejected", reason=reason, message_id=message_id, **fields)
    return HTTPException(
        status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
        detail={"message": _UNPROCESSABLE, "reason": reason},
    )


def _decode_event(envelope: PubSubPushEnvelope) -> PriceCollectedEvent:
    raw = base64.b64decode(envelope.message.data, validate=True)
    return PriceCollectedEvent.model_validate_json(raw)


@router.post(
    "/internal/pubsub/price-collected",
    summary="OIDC-authenticated Cloud Pub/Sub Push endpoint for raw-game-prices",
    responses={
        status.HTTP_401_UNAUTHORIZED: {"description": "Invalid or unauthorized Google OIDC JWT"},
        status.HTTP_422_UNPROCESSABLE_CONTENT: {"description": "Permanently invalid message"},
        status.HTTP_503_SERVICE_UNAVAILABLE: {"description": "Transient database error"},
    },
)
async def receive_price_collected(
    request: Request,
    _claims: Annotated[OidcClaims, Depends(verify_pubsub_oidc_token)],
    settings: Annotated[Settings, Depends(get_app_settings)],
) -> dict[str, str]:
    try:
        envelope = PubSubPushEnvelope.model_validate_json(await request.body())
    except ValidationError as exc:
        raise _reject("invalid_envelope", None, errors=_error_summary(exc)) from exc

    message_id = envelope.message.message_id
    attributes = envelope.message.attributes or {}
    with correlation_context(
        trace_id=attributes.get("trace_id"), event_id=attributes.get("event_id")
    ):
        try:
            event = _decode_event(envelope)
        except binascii.Error as exc:
            raise _reject("invalid_base64", message_id) from exc
        except ValidationError as exc:
            raise _reject("invalid_event", message_id, errors=_error_summary(exc)) from exc

    with correlation_context(trace_id=event.trace_id, event_id=str(event.event_id)):
        try:
            async with request.app.state.session_factory() as session, session.begin():
                result = await process_price_event(
                    session,
                    event,
                    major_discount_threshold=settings.major_discount_threshold,
                    clock=request.app.state.clock,
                )
        except FutureCollectedAtError as exc:
            raise _reject("future_collected_at", message_id) from exc
        except UnknownListingError as exc:
            raise _reject("unknown_listing", message_id) from exc
        except ListingIdentityMismatchError as exc:
            raise _reject("listing_identity_mismatch", message_id, field=exc.field) from exc
        except DealEngineError as exc:
            raise _reject("domain_validation_failed", message_id) from exc
        except (SQLAlchemyError, OSError) as exc:  # OSError: unreachable DB at connect
            logger.error(
                "pubsub_message_transient_failure",
                message_id=message_id,
                error_type=type(exc).__name__,
            )
            raise HTTPException(
                status_code=status.HTTP_503_SERVICE_UNAVAILABLE, detail="Service Unavailable"
            ) from exc

        outcome = _outcome(result)
        logger.info(
            "pubsub_message_processed",
            message_id=message_id,
            listing_id=str(event.listing_id),
            result=outcome,
            alert_id=str(result.alert_id) if result.alert_id else None,
        )
        return {"result": outcome, "event_id": str(event.event_id)}
