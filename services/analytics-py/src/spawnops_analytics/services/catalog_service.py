"""Watchlist catalog use cases: games, storefront listings, and post-commit manifest export.

Every mutation commits its PostgreSQL transaction first and only then re-exports
``active-listings.json`` from the committed state (R-001). A failed export never turns a
committed mutation into an error response: it is logged at ``ERROR`` and self-heals on the next
catalog write, because each export rewrites the full manifest from the database.
"""

from __future__ import annotations

import uuid
from typing import Any, Final, Literal

from sqlalchemy import and_, func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker
from sqlalchemy.orm import selectinload

from spawnops_analytics.core.logging import get_logger
from spawnops_analytics.db.models import PriceSearchCache, StorefrontListing, TrackedGame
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
from spawnops_analytics.schemas.compare import is_allowlisted_store_url
from spawnops_analytics.services.manifest_exporter import ManifestWriter, export_active_listings

__all__ = [
    "CatalogError",
    "CatalogService",
    "DuplicateListingError",
    "GameNotFoundError",
    "ListingNotFoundError",
]

LISTING_IDENTITY_CONSTRAINT: Final = "uq_storefront_listings_identity"
# Canonical allowlisted product page URL per storefront (data-model.md §4.B); the external_id is
# validated per storefront by WatchListingRequest before it is interpolated.
CANONICAL_STORE_URLS: Final[dict[str, str]] = {
    "steam": "https://store.steampowered.com/app/{}",
    "gog": "https://www.gog.com/en/game/{}",
    "nuuvem": "https://www.nuuvem.com/br-pt/item/{}",
    "epic": "https://store.epicgames.com/p/{}",
}
MAX_TITLE_LENGTH: Final = 255

WatchAction = Literal["created", "updated"]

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


def _cached_title(offer: dict[str, Any]) -> str | None:
    title = offer.get("title")
    if isinstance(title, str) and 0 < len(title) <= MAX_TITLE_LENGTH and "\x00" not in title:
        return title
    return None


async def _cached_offer(
    session: AsyncSession, request: WatchListingRequest
) -> dict[str, Any] | None:
    """The ``(storefront, external_id, currency)`` offer from the newest non-expired cache row."""
    identity = {"storefront": request.storefront, "external_id": request.external_id}
    offers_by_currency = await session.scalar(
        select(PriceSearchCache.offers_by_currency)
        .where(
            PriceSearchCache.expires_at > func.now(),
            PriceSearchCache.offers_by_currency.contains({request.currency: [identity]}),
        )
        .order_by(PriceSearchCache.created_at.desc())
        .limit(1)
    )
    if not isinstance(offers_by_currency, dict):
        return None
    for offer in offers_by_currency.get(request.currency) or []:
        if isinstance(offer, dict) and all(
            offer.get(key) == value for key, value in identity.items()
        ):
            return offer
    return None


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

    async def watch_listing(self, request: WatchListingRequest) -> WatchListingResponse:
        """Idempotently register or reactivate the ``(storefront, external_id, currency)`` listing.

        An existing listing is reactivated (listing ``active``, game active) with the new target
        price, keeping its title and URL unless ``store_url`` is overridden (``updated``).
        Otherwise the title and URL come from the overrides, then from the newest non-expired
        ``price_search_cache`` offer, then from ``<storefront>:<external_id>`` and the canonical
        URL template; the listing joins the oldest game with the same case-insensitive title or
        a new game (``created``). The manifest is re-exported after the commit.
        """
        try:
            action, listing_id = await self._watch_once(request)
        except IntegrityError as exc:
            if not _is_duplicate_listing(exc):
                raise
            # A concurrent /watch created the same listing first: apply this call as an update.
            action, listing_id = await self._watch_once(request)
        logger.info(
            "storefront_listing_watched",
            action=action,
            listing_id=str(listing_id),
            storefront=request.storefront,
            currency=request.currency,
        )
        await self._refresh_manifest()
        async with self._session_factory() as session:
            listing, game_title = (
                await session.execute(
                    select(StorefrontListing, TrackedGame.title)
                    .join(TrackedGame, TrackedGame.id == StorefrontListing.game_id)
                    .where(StorefrontListing.id == listing_id)
                )
            ).one()
            return WatchListingResponse(
                action=action,
                game_id=listing.game_id,
                game_title=game_title,
                listing=StorefrontListingResponse.model_validate(listing),
            )

    async def _watch_once(self, request: WatchListingRequest) -> tuple[WatchAction, uuid.UUID]:
        async with self._session_factory() as session, session.begin():
            listing = await session.scalar(
                select(StorefrontListing)
                .where(
                    StorefrontListing.storefront == request.storefront,
                    StorefrontListing.external_id == request.external_id,
                    StorefrontListing.currency == request.currency,
                )
                .with_for_update()
            )
            if listing is not None:
                listing.status = "active"
                listing.target_price_cents = request.target_price_cents
                if request.store_url is not None:
                    listing.store_url = request.store_url
                game = await session.get(TrackedGame, listing.game_id, with_for_update=True)
                if game is not None and not game.is_active:
                    game.is_active = True
                return "updated", listing.id

            offer = await _cached_offer(session, request)
            cached_title = _cached_title(offer) if offer else None
            cached_url = offer.get("store_url") if offer else None
            title = request.title or cached_title or f"{request.storefront}:{request.external_id}"
            store_url = request.store_url
            if (
                store_url is None
                and isinstance(cached_url, str)
                and is_allowlisted_store_url(request.storefront, cached_url)
            ):
                store_url = cached_url
            if store_url is None:
                store_url = CANONICAL_STORE_URLS[request.storefront].format(request.external_id)

            game = await session.scalar(
                select(TrackedGame)
                .where(func.lower(TrackedGame.title) == func.lower(title))
                .order_by(TrackedGame.created_at, TrackedGame.id)
                .limit(1)
                .with_for_update()
            )
            if game is None:
                game = TrackedGame(title=title)
                session.add(game)
                await session.flush()
            elif not game.is_active:
                game.is_active = True
            listing = StorefrontListing(
                game_id=game.id,
                storefront=request.storefront,
                external_id=request.external_id,
                store_url=store_url,
                currency=request.currency,
                target_price_cents=request.target_price_cents,
            )
            session.add(listing)
            await session.flush()
            return "created", listing.id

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
