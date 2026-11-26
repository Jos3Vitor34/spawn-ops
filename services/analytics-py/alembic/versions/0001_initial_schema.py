"""Initial schema: tracked games, storefront listings, price snapshots, alerts, deliveries.

Revision ID: 0001
Revises:
Create Date: 2026-11-23 00:00:00+00:00
"""

from __future__ import annotations

from collections.abc import Sequence
from datetime import datetime

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0001"
down_revision: str | None = None
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

ISO_4217_CHECK = "currency ~ '^[A-Z]{3}$'"
AVAILABILITY_VALUES = "('available', 'unavailable', 'delisted')"


def _created_at() -> sa.Column[datetime]:
    return sa.Column(
        "created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()
    )


def _updated_at() -> sa.Column[datetime]:
    return sa.Column(
        "updated_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()
    )


def upgrade() -> None:
    op.create_table(
        "tracked_games",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("title", sa.String(255), nullable=False),
        sa.Column("is_active", sa.Boolean(), nullable=False, server_default=sa.text("true")),
        _created_at(),
        _updated_at(),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_tracked_games")),
    )
    op.create_index(op.f("ix_tracked_games_title"), "tracked_games", ["title"])

    op.create_table(
        "storefront_listings",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("game_id", sa.Uuid(), nullable=False),
        sa.Column("storefront", sa.String(32), nullable=False),
        sa.Column("external_id", sa.String(128), nullable=False),
        sa.Column("store_url", sa.Text(), nullable=False),
        sa.Column("currency", sa.CHAR(3), nullable=False),
        sa.Column("status", sa.String(16), nullable=False, server_default=sa.text("'active'")),
        sa.Column("target_price_cents", sa.Integer(), nullable=True),
        sa.Column("last_alerted_price_cents", sa.Integer(), nullable=True),
        sa.Column("last_availability", sa.String(16), nullable=True),
        _created_at(),
        _updated_at(),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_storefront_listings")),
        sa.ForeignKeyConstraint(
            ["game_id"],
            ["tracked_games.id"],
            name=op.f("fk_storefront_listings_game_id_tracked_games"),
            ondelete="CASCADE",
        ),
        sa.UniqueConstraint(
            "storefront", "external_id", "currency", name=op.f("uq_storefront_listings_identity")
        ),
        sa.CheckConstraint(ISO_4217_CHECK, name=op.f("ck_storefront_listings_currency_iso4217")),
        sa.CheckConstraint(
            "status IN ('active', 'paused')", name=op.f("ck_storefront_listings_status_enum")
        ),
        sa.CheckConstraint(
            "target_price_cents IS NULL OR target_price_cents >= 0",
            name=op.f("ck_storefront_listings_target_price_non_negative"),
        ),
        sa.CheckConstraint(
            "last_alerted_price_cents IS NULL OR last_alerted_price_cents >= 0",
            name=op.f("ck_storefront_listings_last_alerted_price_non_negative"),
        ),
        sa.CheckConstraint(
            f"last_availability IS NULL OR last_availability IN {AVAILABILITY_VALUES}",
            name=op.f("ck_storefront_listings_last_availability_enum"),
        ),
    )
    op.create_index(op.f("ix_storefront_listings_game_id"), "storefront_listings", ["game_id"])
    op.create_index(
        op.f("ix_storefront_listings_active_currency"),
        "storefront_listings",
        ["status", "currency"],
    )

    op.create_table(
        "price_snapshots",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("event_id", sa.Uuid(), nullable=False),
        sa.Column("listing_id", sa.Uuid(), nullable=False),
        sa.Column("base_price_cents", sa.Integer(), nullable=False),
        sa.Column("final_price_cents", sa.Integer(), nullable=False),
        sa.Column("discount_percent", sa.SmallInteger(), nullable=False),
        sa.Column("currency", sa.CHAR(3), nullable=False),
        sa.Column("availability", sa.String(16), nullable=False),
        sa.Column("store_url", sa.Text(), nullable=False),
        sa.Column("collected_at", sa.DateTime(timezone=True), nullable=False),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_price_snapshots")),
        sa.ForeignKeyConstraint(
            ["listing_id"],
            ["storefront_listings.id"],
            name=op.f("fk_price_snapshots_listing_id_storefront_listings"),
            ondelete="CASCADE",
        ),
        sa.UniqueConstraint("event_id", name=op.f("uq_price_snapshots_event_id")),
        sa.CheckConstraint(
            "base_price_cents >= 0", name=op.f("ck_price_snapshots_base_price_non_negative")
        ),
        sa.CheckConstraint(
            "final_price_cents >= 0", name=op.f("ck_price_snapshots_final_price_non_negative")
        ),
        sa.CheckConstraint(
            "discount_percent BETWEEN 0 AND 100",
            name=op.f("ck_price_snapshots_discount_percent_range"),
        ),
        sa.CheckConstraint(ISO_4217_CHECK, name=op.f("ck_price_snapshots_currency_iso4217")),
        sa.CheckConstraint(
            f"availability IN {AVAILABILITY_VALUES}",
            name=op.f("ck_price_snapshots_availability_enum"),
        ),
        sa.CheckConstraint(
            "final_price_cents <= base_price_cents", name=op.f("ck_price_snapshots_price_order")
        ),
    )
    op.create_index(
        op.f("ix_price_snapshots_listing_collected_desc"),
        "price_snapshots",
        ["listing_id", sa.literal_column("collected_at DESC")],
    )
    op.create_index(
        op.f("ix_price_snapshots_listing_currency_min"),
        "price_snapshots",
        ["listing_id", "currency", "final_price_cents"],
        postgresql_where=sa.text("availability = 'available'"),
    )

    op.create_table(
        "price_alerts",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("snapshot_id", sa.Uuid(), nullable=False),
        sa.Column("listing_id", sa.Uuid(), nullable=False),
        sa.Column("triggered_rules", postgresql.JSONB(), nullable=False),
        sa.Column(
            "is_historical_low", sa.Boolean(), nullable=False, server_default=sa.text("false")
        ),
        sa.Column("game_title", sa.String(255), nullable=False),
        sa.Column("storefront", sa.String(32), nullable=False),
        sa.Column("currency", sa.CHAR(3), nullable=False),
        sa.Column("base_price_cents", sa.Integer(), nullable=False),
        sa.Column("final_price_cents", sa.Integer(), nullable=False),
        sa.Column("discount_percent", sa.SmallInteger(), nullable=False),
        sa.Column("store_url", sa.Text(), nullable=False),
        _created_at(),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_price_alerts")),
        sa.ForeignKeyConstraint(
            ["snapshot_id"],
            ["price_snapshots.id"],
            name=op.f("fk_price_alerts_snapshot_id_price_snapshots"),
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["listing_id"],
            ["storefront_listings.id"],
            name=op.f("fk_price_alerts_listing_id_storefront_listings"),
            ondelete="CASCADE",
        ),
        sa.UniqueConstraint("snapshot_id", name=op.f("uq_price_alerts_snapshot_id")),
        sa.CheckConstraint(
            "jsonb_typeof(triggered_rules) = 'array' AND jsonb_array_length(triggered_rules) > 0",
            name=op.f("ck_price_alerts_triggered_rules_non_empty"),
        ),
        sa.CheckConstraint(ISO_4217_CHECK, name=op.f("ck_price_alerts_currency_iso4217")),
        sa.CheckConstraint(
            "base_price_cents >= 0", name=op.f("ck_price_alerts_base_price_non_negative")
        ),
        sa.CheckConstraint(
            "final_price_cents >= 0", name=op.f("ck_price_alerts_final_price_non_negative")
        ),
        sa.CheckConstraint(
            "discount_percent BETWEEN 0 AND 100",
            name=op.f("ck_price_alerts_discount_percent_range"),
        ),
    )
    op.create_index(
        op.f("ix_price_alerts_created_at_desc"),
        "price_alerts",
        [sa.literal_column("created_at DESC")],
    )
    op.create_index(
        op.f("ix_price_alerts_listing_created"),
        "price_alerts",
        ["listing_id", sa.literal_column("created_at DESC")],
    )

    op.create_table(
        "alert_deliveries",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("alert_id", sa.Uuid(), nullable=False),
        sa.Column("channel", sa.String(32), nullable=False),
        sa.Column("status", sa.String(16), nullable=False, server_default=sa.text("'pending'")),
        sa.Column("attempt_count", sa.SmallInteger(), nullable=False, server_default=sa.text("0")),
        sa.Column("last_error", sa.Text(), nullable=True),
        sa.Column("delivered_at", sa.DateTime(timezone=True), nullable=True),
        _updated_at(),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_alert_deliveries")),
        sa.ForeignKeyConstraint(
            ["alert_id"],
            ["price_alerts.id"],
            name=op.f("fk_alert_deliveries_alert_id_price_alerts"),
            ondelete="CASCADE",
        ),
        sa.UniqueConstraint("alert_id", "channel", name=op.f("uq_alert_deliveries_alert_channel")),
        sa.CheckConstraint(
            "channel IN ('discord', 'telegram')", name=op.f("ck_alert_deliveries_channel_enum")
        ),
        sa.CheckConstraint(
            "status IN ('pending', 'delivered', 'failed')",
            name=op.f("ck_alert_deliveries_status_enum"),
        ),
        sa.CheckConstraint(
            "attempt_count >= 0", name=op.f("ck_alert_deliveries_attempt_count_non_negative")
        ),
    )
    op.create_index(
        op.f("ix_alert_deliveries_pending"),
        "alert_deliveries",
        ["status", "attempt_count", "updated_at"],
        postgresql_where=sa.text("status IN ('pending', 'failed')"),
    )


def downgrade() -> None:
    op.drop_table("alert_deliveries")
    op.drop_table("price_alerts")
    op.drop_table("price_snapshots")
    op.drop_table("storefront_listings")
    op.drop_table("tracked_games")
