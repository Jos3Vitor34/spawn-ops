"""Public price history, deals and alert queries, plus operator delivery acks (US3, FR-019)."""

from __future__ import annotations

import uuid
from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Query, status
from sqlalchemy.ext.asyncio import AsyncSession

from spawnops_analytics.api.deps import get_db_session, require_operator_token
from spawnops_analytics.schemas.common import CurrencyCode, DeliveryChannel, StorefrontSlug
from spawnops_analytics.schemas.deals import (
    AlertDeliveryResponse,
    CurrencyDealsGroup,
    DeliveryAckRequest,
    PriceAlertResponse,
    PriceSnapshotResponse,
)
from spawnops_analytics.services import queries
from spawnops_analytics.services.delivery_service import (
    DeliveryNotFoundError,
    acknowledge_delivery,
)

router = APIRouter(prefix="/api/v1", tags=["deals"])

Session = Annotated[AsyncSession, Depends(get_db_session)]
CurrencyFilter = Annotated[CurrencyCode | None, Query(pattern=r"^[A-Z]{3}$")]


@router.get(
    "/games/{game_id}/history",
    response_model=list[PriceSnapshotResponse],
    responses={status.HTTP_404_NOT_FOUND: {"description": "Game not found"}},
)
async def get_history(
    game_id: uuid.UUID,
    session: Session,
    storefront: StorefrontSlug | None = None,
    currency: CurrencyFilter = None,
) -> list[PriceSnapshotResponse]:
    if not await queries.game_exists(session, game_id):
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Game not found")
    return await queries.get_history(session, game_id, storefront=storefront, currency=currency)


@router.get("/deals", response_model=list[CurrencyDealsGroup])
async def get_deals(
    session: Session,
    currency: CurrencyFilter = None,
    min_discount: Annotated[int, Query(ge=1, le=100)] = 1,
) -> list[CurrencyDealsGroup]:
    return await queries.get_active_deals(session, currency=currency, min_discount=min_discount)


@router.get("/alerts", response_model=list[PriceAlertResponse])
async def list_alerts(
    session: Session,
    currency: CurrencyFilter = None,
    limit: Annotated[int, Query(ge=1, le=100)] = 50,
) -> list[PriceAlertResponse]:
    return await queries.list_alerts(session, currency=currency, limit=limit)


@router.get("/alerts/pending", response_model=list[PriceAlertResponse])
async def list_pending_alerts(
    session: Session,
    channel: DeliveryChannel | None = None,
    max_attempts: Annotated[int, Query(ge=1, le=20)] = 5,
    limit: Annotated[int, Query(ge=1, le=100)] = 20,
) -> list[PriceAlertResponse]:
    return await queries.list_pending_alerts(
        session, channel=channel, max_attempts=max_attempts, limit=limit
    )


@router.post(
    "/alerts/{alert_id}/deliveries/{channel}",
    response_model=AlertDeliveryResponse,
    dependencies=[Depends(require_operator_token)],
    responses={
        status.HTTP_401_UNAUTHORIZED: {"description": "Missing or invalid operator token"},
        status.HTTP_404_NOT_FOUND: {"description": "Alert or channel delivery record not found"},
    },
)
async def acknowledge(
    alert_id: uuid.UUID,
    channel: DeliveryChannel,
    payload: DeliveryAckRequest,
    session: Session,
) -> AlertDeliveryResponse:
    try:
        async with session.begin():
            return await acknowledge_delivery(session, alert_id, channel, payload)
    except DeliveryNotFoundError as exc:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND, detail="Delivery record not found"
        ) from exc
