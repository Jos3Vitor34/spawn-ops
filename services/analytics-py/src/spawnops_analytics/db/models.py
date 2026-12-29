"""SQLAlchemy 2.1+ ORM models for the Phase 1 tables plus the Phase 2 additions
(``price_search_cache``, ``price_alerts.cross_store_context`` and the ``alert_deliveries``
retry governance columns; see each feature's ``data-model.md``).

Monetary values are ``INTEGER`` minor units (cents); there are zero floating-point columns.
CHECK constraint names are short and expanded by the metadata naming convention to
``ck_<table>_<name>`` (e.g. ``ck_price_snapshots_price_order``).
"""

from __future__ import annotations

import uuid
from datetime import datetime
from typing import Any, Final

from sqlalchemy import (
    CHAR,
    Boolean,
    CheckConstraint,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    SmallInteger,
    String,
    Text,
    UniqueConstraint,
    Uuid,
    func,
    text,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column, relationship

from spawnops_analytics.db.base import Base

__all__ = [
    "AlertDelivery",
    "Base",
    "PriceAlert",
    "PriceSearchCache",
    "PriceSnapshot",
    "StorefrontListing",
    "TrackedGame",
]

ISO_4217_CHECK: Final = "currency ~ '^[A-Z]{3}$'"
# Phase 2 JSONB columns: an explicit Python ``None`` must persist as SQL NULL (so ``IS NULL``
# filters and NOT NULL constraints hold), never as the JSON scalar ``'null'``.
NullableJSONB: Final = JSONB(none_as_null=True)
AVAILABILITY_VALUES: Final = "('available', 'unavailable', 'delisted')"


def _uuid_pk() -> Mapped[uuid.UUID]:
    return mapped_column(Uuid, primary_key=True, default=uuid.uuid4)


def _created_at() -> Mapped[datetime]:
    return mapped_column(DateTime(timezone=True), nullable=False, server_default=func.now())


def _updated_at() -> Mapped[datetime]:
    return mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now(), onupdate=func.now()
    )


class TrackedGame(Base):
    """Canonical video game in the watchlist catalog."""

    __tablename__ = "tracked_games"
    __table_args__ = (Index("ix_tracked_games_title", "title"),)

    id: Mapped[uuid.UUID] = _uuid_pk()
    title: Mapped[str] = mapped_column(String(255), nullable=False)
    is_active: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=True, server_default=text("true")
    )
    created_at: Mapped[datetime] = _created_at()
    updated_at: Mapped[datetime] = _updated_at()

    listings: Mapped[list[StorefrontListing]] = relationship(
        back_populates="game", lazy="raise_on_sql", passive_deletes=True
    )


class StorefrontListing(Base):
    """A tracked game on one storefront, product ID, and ISO 4217 currency."""

    __tablename__ = "storefront_listings"
    __table_args__ = (
        UniqueConstraint(
            "storefront", "external_id", "currency", name="uq_storefront_listings_identity"
        ),
        CheckConstraint(ISO_4217_CHECK, name="currency_iso4217"),
        CheckConstraint("status IN ('active', 'paused')", name="status_enum"),
        CheckConstraint(
            "target_price_cents IS NULL OR target_price_cents >= 0",
            name="target_price_non_negative",
        ),
        CheckConstraint(
            "last_alerted_price_cents IS NULL OR last_alerted_price_cents >= 0",
            name="last_alerted_price_non_negative",
        ),
        CheckConstraint(
            f"last_availability IS NULL OR last_availability IN {AVAILABILITY_VALUES}",
            name="last_availability_enum",
        ),
        Index("ix_storefront_listings_game_id", "game_id"),
        Index("ix_storefront_listings_active_currency", "status", "currency"),
    )

    id: Mapped[uuid.UUID] = _uuid_pk()
    game_id: Mapped[uuid.UUID] = mapped_column(
        Uuid, ForeignKey("tracked_games.id", ondelete="CASCADE"), nullable=False
    )
    storefront: Mapped[str] = mapped_column(String(32), nullable=False)
    external_id: Mapped[str] = mapped_column(String(128), nullable=False)
    store_url: Mapped[str] = mapped_column(Text, nullable=False)
    currency: Mapped[str] = mapped_column(CHAR(3), nullable=False)
    status: Mapped[str] = mapped_column(
        String(16), nullable=False, default="active", server_default=text("'active'")
    )
    target_price_cents: Mapped[int | None] = mapped_column(Integer, nullable=True)
    last_alerted_price_cents: Mapped[int | None] = mapped_column(Integer, nullable=True)
    last_availability: Mapped[str | None] = mapped_column(String(16), nullable=True)
    created_at: Mapped[datetime] = _created_at()
    updated_at: Mapped[datetime] = _updated_at()

    game: Mapped[TrackedGame] = relationship(back_populates="listings", lazy="raise_on_sql")


class PriceSnapshot(Base):
    """Immutable price observation collected for a storefront listing."""

    __tablename__ = "price_snapshots"
    __table_args__ = (
        UniqueConstraint("event_id", name="uq_price_snapshots_event_id"),
        CheckConstraint("base_price_cents >= 0", name="base_price_non_negative"),
        CheckConstraint("final_price_cents >= 0", name="final_price_non_negative"),
        CheckConstraint("discount_percent BETWEEN 0 AND 100", name="discount_percent_range"),
        CheckConstraint(ISO_4217_CHECK, name="currency_iso4217"),
        CheckConstraint(f"availability IN {AVAILABILITY_VALUES}", name="availability_enum"),
        CheckConstraint("final_price_cents <= base_price_cents", name="price_order"),
    )

    id: Mapped[uuid.UUID] = _uuid_pk()
    event_id: Mapped[uuid.UUID] = mapped_column(Uuid, nullable=False)
    listing_id: Mapped[uuid.UUID] = mapped_column(
        Uuid, ForeignKey("storefront_listings.id", ondelete="CASCADE"), nullable=False
    )
    base_price_cents: Mapped[int] = mapped_column(Integer, nullable=False)
    final_price_cents: Mapped[int] = mapped_column(Integer, nullable=False)
    discount_percent: Mapped[int] = mapped_column(SmallInteger, nullable=False)
    currency: Mapped[str] = mapped_column(CHAR(3), nullable=False)
    availability: Mapped[str] = mapped_column(String(16), nullable=False)
    store_url: Mapped[str] = mapped_column(Text, nullable=False)
    collected_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)


Index(
    "ix_price_snapshots_listing_collected_desc",
    PriceSnapshot.listing_id,
    PriceSnapshot.collected_at.desc(),
)
Index(
    "ix_price_snapshots_listing_currency_min",
    PriceSnapshot.listing_id,
    PriceSnapshot.currency,
    PriceSnapshot.final_price_cents,
    postgresql_where=text("availability = 'available'"),
)


class PriceAlert(Base):
    """Consolidated deal alert generated from a single qualifying snapshot."""

    __tablename__ = "price_alerts"
    __table_args__ = (
        CheckConstraint(
            "jsonb_typeof(triggered_rules) = 'array' AND jsonb_array_length(triggered_rules) > 0",
            name="triggered_rules_non_empty",
        ),
        CheckConstraint(ISO_4217_CHECK, name="currency_iso4217"),
        CheckConstraint("base_price_cents >= 0", name="base_price_non_negative"),
        CheckConstraint("final_price_cents >= 0", name="final_price_non_negative"),
        CheckConstraint("discount_percent BETWEEN 0 AND 100", name="discount_percent_range"),
    )

    id: Mapped[uuid.UUID] = _uuid_pk()
    snapshot_id: Mapped[uuid.UUID] = mapped_column(
        Uuid,
        ForeignKey("price_snapshots.id", ondelete="CASCADE"),
        nullable=False,
        unique=True,
    )
    listing_id: Mapped[uuid.UUID] = mapped_column(
        Uuid, ForeignKey("storefront_listings.id", ondelete="CASCADE"), nullable=False
    )
    triggered_rules: Mapped[list[str]] = mapped_column(JSONB, nullable=False)
    is_historical_low: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=False, server_default=text("false")
    )
    game_title: Mapped[str] = mapped_column(String(255), nullable=False)
    storefront: Mapped[str] = mapped_column(String(32), nullable=False)
    currency: Mapped[str] = mapped_column(CHAR(3), nullable=False)
    base_price_cents: Mapped[int] = mapped_column(Integer, nullable=False)
    final_price_cents: Mapped[int] = mapped_column(Integer, nullable=False)
    discount_percent: Mapped[int] = mapped_column(SmallInteger, nullable=False)
    store_url: Mapped[str] = mapped_column(Text, nullable=False)
    # Same-currency 24-hour competing best price, frozen at alert creation (Phase 2 FR-011).
    cross_store_context: Mapped[dict[str, Any] | None] = mapped_column(NullableJSONB, nullable=True)
    created_at: Mapped[datetime] = _created_at()

    deliveries: Mapped[list[AlertDelivery]] = relationship(
        back_populates="alert", lazy="raise_on_sql", passive_deletes=True
    )


Index("ix_price_alerts_created_at_desc", PriceAlert.created_at.desc())
Index("ix_price_alerts_listing_created", PriceAlert.listing_id, PriceAlert.created_at.desc())


class AlertDelivery(Base):
    """Outbound notification delivery state per alert and channel.

    Phase 2 (FR-015..FR-017): failed deliveries back off until ``next_retry_at`` and become the
    terminal ``dead_letter`` status once ``attempt_count`` reaches ``max_attempts``.
    """

    __tablename__ = "alert_deliveries"
    __table_args__ = (
        UniqueConstraint("alert_id", "channel", name="uq_alert_deliveries_alert_channel"),
        CheckConstraint("channel IN ('discord', 'telegram')", name="channel_enum"),
        CheckConstraint(
            "status IN ('pending', 'delivered', 'failed', 'dead_letter')", name="status_enum"
        ),
        CheckConstraint("attempt_count >= 0", name="attempt_count_non_negative"),
        CheckConstraint("max_attempts >= 1", name="max_attempts_positive"),
        Index(
            "ix_alert_deliveries_dispatchable",
            "status",
            "next_retry_at",
            "attempt_count",
            "updated_at",
            postgresql_where=text("status IN ('pending', 'failed')"),
        ),
    )

    id: Mapped[uuid.UUID] = _uuid_pk()
    alert_id: Mapped[uuid.UUID] = mapped_column(
        Uuid, ForeignKey("price_alerts.id", ondelete="CASCADE"), nullable=False
    )
    channel: Mapped[str] = mapped_column(String(32), nullable=False)
    status: Mapped[str] = mapped_column(
        String(16), nullable=False, default="pending", server_default=text("'pending'")
    )
    attempt_count: Mapped[int] = mapped_column(
        SmallInteger, nullable=False, default=0, server_default=text("0")
    )
    max_attempts: Mapped[int] = mapped_column(
        SmallInteger, nullable=False, default=5, server_default=text("5")
    )
    next_retry_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    last_error: Mapped[str | None] = mapped_column(Text, nullable=True)
    delivered_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    updated_at: Mapped[datetime] = _updated_at()

    alert: Mapped[PriceAlert] = relationship(back_populates="deliveries", lazy="raise_on_sql")


class PriceSearchCache(Base):
    """Short-lived normalized multi-store comparison result (Phase 2 FR-007, 20-minute TTL).

    Offers are stored raw (integer cents, grouped by currency) without ``is_tracked`` /
    ``beats_historical_low`` flags, which are computed on every read.
    """

    __tablename__ = "price_search_cache"
    __table_args__ = (
        CheckConstraint("char_length(normalized_query) BETWEEN 1 AND 120", name="query_non_empty"),
        CheckConstraint("currency_scope IN ('BRL', 'USD', 'ALL')", name="currency_scope"),
        CheckConstraint("expires_at > created_at", name="expires_after_created"),
        Index("ix_price_search_cache_expires_at", "expires_at"),
    )

    normalized_query: Mapped[str] = mapped_column(String(120), primary_key=True)
    currency_scope: Mapped[str] = mapped_column(String(3), primary_key=True)
    offers_by_currency: Mapped[dict[str, Any]] = mapped_column(NullableJSONB, nullable=False)
    storefront_statuses: Mapped[list[dict[str, Any]]] = mapped_column(NullableJSONB, nullable=False)
    created_at: Mapped[datetime] = _created_at()
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
