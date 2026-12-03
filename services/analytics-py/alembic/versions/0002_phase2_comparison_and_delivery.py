"""Phase 2: comparison cache, cross-store alert context, delivery retry backoff.

Adds the ``price_search_cache`` table, the nullable ``price_alerts.cross_store_context``
JSONB column, and the ``alert_deliveries`` retry governance (``dead_letter`` status,
``max_attempts``, ``next_retry_at``), replacing ``ix_alert_deliveries_pending`` with
``ix_alert_deliveries_dispatchable`` (``specs/002-multistore-price-comparison/data-model.md``).

Revision ID: 0002
Revises: 0001
Create Date: 2026-11-30 00:00:00+00:00
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0002"
down_revision: str | None = "0001"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

DISPATCHABLE_STATUSES = "status IN ('pending', 'failed')"
# Highest max_attempts the Phase 1 GET /api/v1/alerts/pending accepted (Query le=10).
PHASE1_MAX_ATTEMPTS_QUERY_CAP = 10


def upgrade() -> None:
    op.create_table(
        "price_search_cache",
        sa.Column("normalized_query", sa.String(120), nullable=False),
        sa.Column("currency_scope", sa.String(3), nullable=False),
        sa.Column("offers_by_currency", postgresql.JSONB(), nullable=False),
        sa.Column("storefront_statuses", postgresql.JSONB(), nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.func.now(),
        ),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
        sa.PrimaryKeyConstraint(
            "normalized_query", "currency_scope", name=op.f("pk_price_search_cache")
        ),
        sa.CheckConstraint(
            "char_length(normalized_query) BETWEEN 1 AND 120",
            name=op.f("ck_price_search_cache_query_non_empty"),
        ),
        sa.CheckConstraint(
            "currency_scope IN ('BRL', 'USD', 'ALL')",
            name=op.f("ck_price_search_cache_currency_scope"),
        ),
        sa.CheckConstraint(
            "expires_at > created_at",
            name=op.f("ck_price_search_cache_expires_after_created"),
        ),
    )
    op.create_index(op.f("ix_price_search_cache_expires_at"), "price_search_cache", ["expires_at"])

    op.add_column(
        "price_alerts", sa.Column("cross_store_context", postgresql.JSONB(), nullable=True)
    )

    op.add_column(
        "alert_deliveries",
        sa.Column("max_attempts", sa.SmallInteger(), nullable=False, server_default=sa.text("5")),
    )
    op.add_column(
        "alert_deliveries",
        sa.Column("next_retry_at", sa.DateTime(timezone=True), nullable=True),
    )
    op.create_check_constraint(
        op.f("ck_alert_deliveries_max_attempts_positive"), "alert_deliveries", "max_attempts >= 1"
    )
    op.drop_constraint(op.f("ck_alert_deliveries_status_enum"), "alert_deliveries", type_="check")
    op.create_check_constraint(
        op.f("ck_alert_deliveries_status_enum"),
        "alert_deliveries",
        "status IN ('pending', 'delivered', 'failed', 'dead_letter')",
    )
    op.drop_index(op.f("ix_alert_deliveries_pending"), table_name="alert_deliveries")
    op.create_index(
        op.f("ix_alert_deliveries_dispatchable"),
        "alert_deliveries",
        ["status", "next_retry_at", "attempt_count", "updated_at"],
        postgresql_where=sa.text(DISPATCHABLE_STATUSES),
    )


def downgrade() -> None:
    op.drop_index(op.f("ix_alert_deliveries_dispatchable"), table_name="alert_deliveries")
    op.create_index(
        op.f("ix_alert_deliveries_pending"),
        "alert_deliveries",
        ["status", "attempt_count", "updated_at"],
        postgresql_where=sa.text(DISPATCHABLE_STATUSES),
    )
    op.drop_constraint(op.f("ck_alert_deliveries_status_enum"), "alert_deliveries", type_="check")
    # Phase 1 has no terminal status: exhausted deliveries become 'failed' with attempt_count
    # raised to the Phase 1 poll's max_attempts cap, so no Phase 1 poll can dispatch them again.
    op.execute(
        sa.text(
            "UPDATE alert_deliveries SET status = 'failed', "
            "attempt_count = GREATEST(attempt_count, :cap) WHERE status = 'dead_letter'"
        ).bindparams(cap=PHASE1_MAX_ATTEMPTS_QUERY_CAP)
    )
    op.create_check_constraint(
        op.f("ck_alert_deliveries_status_enum"),
        "alert_deliveries",
        "status IN ('pending', 'delivered', 'failed')",
    )
    op.drop_constraint(
        op.f("ck_alert_deliveries_max_attempts_positive"), "alert_deliveries", type_="check"
    )
    op.drop_column("alert_deliveries", "next_retry_at")
    op.drop_column("alert_deliveries", "max_attempts")

    op.drop_column("price_alerts", "cross_store_context")

    op.drop_index(op.f("ix_price_search_cache_expires_at"), table_name="price_search_cache")
    op.drop_table("price_search_cache")
