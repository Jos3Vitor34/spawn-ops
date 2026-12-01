"""Catalog endpoints: public game listing and operator-only catalog mutations (US1)."""

from __future__ import annotations

import uuid
from typing import Annotated, Any

from fastapi import APIRouter, Depends, HTTPException, Query, Request, Response, status

from spawnops_analytics.api.deps import require_operator_token
from spawnops_analytics.schemas.catalog import (
    CreateGameRequest,
    CreateListingRequest,
    StorefrontListingResponse,
    TrackedGameResponse,
    UpdateListingRequest,
    WatchListingRequest,
    WatchListingResponse,
)
from spawnops_analytics.schemas.common import CurrencyCode, ListingStatus, StorefrontSlug
from spawnops_analytics.services.catalog_service import (
    CatalogService,
    DuplicateListingError,
    GameNotFoundError,
    ListingNotFoundError,
)

router = APIRouter(prefix="/api/v1", tags=["catalog"])

_UNAUTHORIZED: dict[int | str, dict[str, Any]] = {
    status.HTTP_401_UNAUTHORIZED: {"description": "Missing or invalid operator token"}
}
_DUPLICATE = "Listing (storefront, external_id, currency) already exists"


def get_catalog_service(request: Request) -> CatalogService:
    service: CatalogService = request.app.state.catalog_service
    return service


Catalog = Annotated[CatalogService, Depends(get_catalog_service)]


@router.get("/games", response_model=list[TrackedGameResponse])
async def list_games(
    catalog: Catalog,
    listing_status: Annotated[ListingStatus | None, Query(alias="status")] = None,
    storefront: StorefrontSlug | None = None,
    currency: Annotated[CurrencyCode | None, Query(pattern=r"^[A-Z]{3}$")] = None,
) -> list[TrackedGameResponse]:
    return await catalog.list_games(status=listing_status, storefront=storefront, currency=currency)


@router.post(
    "/games",
    status_code=status.HTTP_201_CREATED,
    response_model=TrackedGameResponse,
    dependencies=[Depends(require_operator_token)],
    responses={**_UNAUTHORIZED, status.HTTP_409_CONFLICT: {"description": _DUPLICATE}},
)
async def create_game(payload: CreateGameRequest, catalog: Catalog) -> TrackedGameResponse:
    try:
        return await catalog.create_game(payload)
    except DuplicateListingError as exc:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=_DUPLICATE) from exc


@router.post(
    "/games/{game_id}/listings",
    status_code=status.HTTP_201_CREATED,
    response_model=StorefrontListingResponse,
    dependencies=[Depends(require_operator_token)],
    responses={
        **_UNAUTHORIZED,
        status.HTTP_404_NOT_FOUND: {"description": "Game not found"},
        status.HTTP_409_CONFLICT: {"description": _DUPLICATE},
    },
)
async def add_listing(
    game_id: uuid.UUID, payload: CreateListingRequest, catalog: Catalog
) -> StorefrontListingResponse:
    try:
        return await catalog.add_listing(game_id, payload)
    except GameNotFoundError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Game not found") from exc
    except DuplicateListingError as exc:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=_DUPLICATE) from exc


@router.post(
    "/catalog/watch",
    status_code=status.HTTP_201_CREATED,
    response_model=WatchListingResponse,
    dependencies=[Depends(require_operator_token)],
    responses={
        **_UNAUTHORIZED,
        status.HTTP_200_OK: {
            "description": "Existing listing reactivated / updated idempotently",
            "model": WatchListingResponse,
        },
    },
)
async def watch_listing(
    payload: WatchListingRequest, catalog: Catalog, response: Response
) -> WatchListingResponse:
    """Register (``201``) or idempotently reactivate/update (``200``) a watched listing."""
    result = await catalog.watch_listing(payload)
    if result.action == "updated":
        response.status_code = status.HTTP_200_OK
    return result


@router.patch(
    "/listings/{listing_id}",
    response_model=StorefrontListingResponse,
    dependencies=[Depends(require_operator_token)],
    responses={**_UNAUTHORIZED, status.HTTP_404_NOT_FOUND: {"description": "Listing not found"}},
)
async def update_listing(
    listing_id: uuid.UUID, payload: UpdateListingRequest, catalog: Catalog
) -> StorefrontListingResponse:
    try:
        return await catalog.update_listing(listing_id, payload)
    except ListingNotFoundError as exc:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND, detail="Listing not found"
        ) from exc
