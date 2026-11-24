"""Watchlist catalog use cases: games, storefront listings, and post-commit manifest export.

Every mutation commits its PostgreSQL transaction first and only then re-exports
``active-listings.json`` from the committed state (R-001). A failed export never turns a
committed mutation into an error response: it is logged at ``ERROR`` and self-heals on the next
catalog write, because each export rewrites the full manifest from the database.
"""

from __future__ import annotations

import uuid
from typing import Final

from sqlalchemy import and_, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker
from sqlalchemy.orm import selectinload

from spawnops_analytics.core.logging import get_logger
from spawnops_analytics.db.models import StorefrontListing, TrackedGame
from spawnops_analytics.schemas.catalog import (
    CreateGameRequest,
    CreateListingRequest,
    StorefrontListingResponse,
    TrackedGameResponse,
    UpdateListingRequest,
)
from spawnops_analytics.schemas.common import CurrencyCode, ListingStatus, StorefrontSlug
from spawnops_analytics.services.manifest_exporter import ManifestWriter, export_active_listings

__all__ = [
    "CatalogError",
    "CatalogService",
    "DuplicateListingError",
    "GameNotFoundError",
    "ListingNotFoundError",
]

LISTING_IDENTITY_CONSTRAINT: Final = "uq_storefront_listings_identity"

logger = get_logger(__name__)


class CatalogError(Exception):
    """Base class for catalog use-case failures mapped to HTTP 4xx responses."""


class GameNotFoundError(CatalogError):
    """The referenced tracked game does not exist (404)."""


class ListingNotFoundError(CatalogError):
    """The referenced storefront listing does not exist (404)."""


class DuplicateListingError(CatalogError):
    """A ``(storefront, external_id, currency)`` listing already exists (409, FR-003)."""


def _is_duplicate_listing(exc: IntegrityError) -> bool:
    return LISTING_IDENTITY_CONSTRAINT in str(exc.orig)


def _new_listing(game_id: uuid.UUID, request: CreateListingRequest) -> StorefrontListing:
    return StorefrontListing(
        game_id=game_id,
        storefront=request.storefront,
        external_id=request.external_id,
        store_url=request.store_url,
        currency=request.currency,
        target_price_cents=request.target_price_cents,
    )


def _sorted_listings(game: TrackedGame) -> list[StorefrontListingResponse]:
    listings = sorted(
        game.listings, key=lambda row: (row.storefront, row.currency, row.external_id)
    )
    return [StorefrontListingResponse.model_validate(row) for row in listings]


def _game_response(game: TrackedGame) -> TrackedGameResponse:
    return TrackedGameResponse(
        id=game.id,
        title=game.title,
        is_active=game.is_active,
        listings=_sorted_listings(game),
        created_at=game.created_at,
        updated_at=game.updated_at,
    )


class CatalogService:
    """Catalog operations bound to a session factory and an optional manifest destination."""

    def __init__(
        self,
        session_factory: async_sessionmaker[AsyncSession],
        manifest_writer: ManifestWriter | None,
    ) -> None:
        self._session_factory = session_factory
        self._manifest_writer = manifest_writer

    async def list_games(
        self,
        *,
        status: ListingStatus | None = None,
        storefront: StorefrontSlug | None = None,
        currency: CurrencyCode | None = None,
    ) -> list[TrackedGameResponse]:
        """List games; listing filters also drop games without any matching listing."""
        conditions = []
        if status is not None:
            conditions.append(StorefrontListing.status == status)
        if storefront is not None:
            conditions.append(StorefrontListing.storefront == storefront)
        if currency is not None:
            conditions.append(StorefrontListing.currency == currency)

        statement = select(TrackedGame).order_by(TrackedGame.title, TrackedGame.id)
        if conditions:
            matching = and_(*conditions)
            statement = statement.where(TrackedGame.listings.any(matching)).options(
                selectinload(TrackedGame.listings.and_(matching))
            )
        else:
            statement = statement.options(selectinload(TrackedGame.listings))

        async with self._session_factory() as session:
            games = (await session.scalars(statement)).all()
            return [_game_response(game) for game in games]

    async def create_game(self, request: CreateGameRequest) -> TrackedGameResponse:
        async with self._session_factory() as session:
            try:
                async with session.begin():
                    game = TrackedGame(title=request.title)
                    session.add(game)
                    await session.flush()
                    session.add_all(_new_listing(game.id, item) for item in request.listings)
                    await session.flush()
                    game_id = game.id
            except IntegrityError as exc:
                if _is_duplicate_listing(exc):
                    raise DuplicateListingError from exc
                raise
        logger.info("tracked_game_created", game_id=str(game_id), listings=len(request.listings))
        await self._refresh_manifest()
        return await self._get_game(game_id)

    async def add_listing(
        self, game_id: uuid.UUID, request: CreateListingRequest
    ) -> StorefrontListingResponse:
        async with self._session_factory() as session:
            try:
                async with session.begin():
                    if await session.get(TrackedGame, game_id) is None:
                        raise GameNotFoundError
                    listing = _new_listing(game_id, request)
                    session.add(listing)
                    await session.flush()
                    listing_id = listing.id
            except IntegrityError as exc:
                if _is_duplicate_listing(exc):
                    raise DuplicateListingError from exc
                raise
        logger.info("storefront_listing_created", game_id=str(game_id), listing_id=str(listing_id))
        await self._refresh_manifest()
        return await self._get_listing(listing_id)

    async def update_listing(
        self, listing_id: uuid.UUID, request: UpdateListingRequest
    ) -> StorefrontListingResponse:
        async with self._session_factory() as session, session.begin():
            listing = await session.scalar(
                select(StorefrontListing)
                .where(StorefrontListing.id == listing_id)
                .with_for_update()
            )
            if listing is None:
                raise ListingNotFoundError
            if request.status is not None:
                listing.status = request.status
            if request.clear_target_price:
                listing.target_price_cents = None
            elif request.target_price_cents is not None:
                listing.target_price_cents = request.target_price_cents
        logger.info(
            "storefront_listing_updated",
            listing_id=str(listing_id),
            status=request.status,
            target_price_changed=request.clear_target_price
            or request.target_price_cents is not None,
        )
        await self._refresh_manifest()
        return await self._get_listing(listing_id)

    async def _get_game(self, game_id: uuid.UUID) -> TrackedGameResponse:
        async with self._session_factory() as session:
            game = await session.scalar(
                select(TrackedGame)
                .where(TrackedGame.id == game_id)
                .options(selectinload(TrackedGame.listings))
            )
            if game is None:
                raise GameNotFoundError
            return _game_response(game)

    async def _get_listing(self, listing_id: uuid.UUID) -> StorefrontListingResponse:
        async with self._session_factory() as session:
            listing = await session.get(StorefrontListing, listing_id)
            if listing is None:
                raise ListingNotFoundError
            return StorefrontListingResponse.model_validate(listing)

    async def _refresh_manifest(self) -> None:
        if self._manifest_writer is None:
            logger.warning("catalog_manifest_export_skipped", reason="no_destination_configured")
            return
        try:
            await export_active_listings(self._session_factory, self._manifest_writer)
        except Exception:
            # The catalog write is already committed; the next mutation rewrites the manifest.
            logger.exception("catalog_manifest_export_failed")
