"""PostgreSQL 16 integration tests for the Alembic schema (T012, Phase 2 T009).

Verifies that ``alembic upgrade head`` produces exactly the schema in the Phase 1 and Phase 2
``data-model.md`` documents: 6 tables, integer-cent money columns (no floating point),
CHECK / UNIQUE / FK constraints, performance and partial indexes, clean downgrade/upgrade
cycles (``base`` and ``-1``), and parity with the ORM.
"""

from __future__ import annotations

import subprocess
import uuid
from collections.abc import Callable, Sequence
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest
from alembic.autogenerate import compare_metadata
from alembic.migration import MigrationContext
from sqlalchemy import Connection, text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, async_sessionmaker

from spawnops_analytics.db.models import Base, PriceAlert, PriceSearchCache

AlembicRunner = Callable[..., subprocess.CompletedProcess[str]]

pytestmark = pytest.mark.integration

TABLES = {
    "tracked_games",
    "storefront_listings",
    "price_snapshots",
    "price_alerts",
    "alert_deliveries",
    "price_search_cache",
}

MONEY_COLUMNS = {
    ("storefront_listings", "target_price_cents"),
    ("storefront_listings", "last_alerted_price_cents"),
    ("price_snapshots", "base_price_cents"),
    ("price_snapshots", "final_price_cents"),
    ("price_alerts", "base_price_cents"),
    ("price_alerts", "final_price_cents"),
}

CHECK_CONSTRAINTS = {
    "ck_storefront_listings_currency_iso4217",
    "ck_storefront_listings_status_enum",
    "ck_storefront_listings_target_price_non_negative",
    "ck_storefront_listings_last_alerted_price_non_negative",
    "ck_storefront_listings_last_availability_enum",
    "ck_price_snapshots_base_price_non_negative",
    "ck_price_snapshots_final_price_non_negative",
    "ck_price_snapshots_discount_percent_range",
    "ck_price_snapshots_currency_iso4217",
    "ck_price_snapshots_availability_enum",
    "ck_price_snapshots_price_order",
    "ck_price_alerts_triggered_rules_non_empty",
    "ck_price_alerts_currency_iso4217",
    "ck_price_alerts_base_price_non_negative",
    "ck_price_alerts_final_price_non_negative",
    "ck_price_alerts_discount_percent_range",
    "ck_alert_deliveries_channel_enum",
    "ck_alert_deliveries_status_enum",
    "ck_alert_deliveries_attempt_count_non_negative",
    "ck_alert_deliveries_max_attempts_positive",
    "ck_price_search_cache_query_non_empty",
    "ck_price_search_cache_currency_scope",
    "ck_price_search_cache_expires_after_created",
}

UNIQUE_CONSTRAINTS = {
    "uq_storefront_listings_identity": (
        "storefront_listings",
        ["storefront", "external_id", "currency"],
    ),
    "uq_price_snapshots_event_id": ("price_snapshots", ["event_id"]),
    "uq_price_alerts_snapshot_id": ("price_alerts", ["snapshot_id"]),
    "uq_alert_deliveries_alert_channel": ("alert_deliveries", ["alert_id", "channel"]),
}

INDEXES = {
    "ix_tracked_games_title",
    "ix_storefront_listings_game_id",
    "ix_storefront_listings_active_currency",
    "ix_price_snapshots_listing_collected_desc",
    "ix_price_snapshots_listing_currency_min",
    "ix_price_alerts_created_at_desc",
    "ix_price_alerts_listing_created",
    "ix_alert_deliveries_dispatchable",
    "ix_price_search_cache_expires_at",
}

CASCADE_FOREIGN_KEYS = {
    ("storefront_listings", "game_id", "tracked_games"),
    ("price_snapshots", "listing_id", "storefront_listings"),
    ("price_alerts", "snapshot_id", "price_snapshots"),
    ("price_alerts", "listing_id", "storefront_listings"),
    ("alert_deliveries", "alert_id", "price_alerts"),
}


async def _fetch(engine: AsyncEngine, sql: str, **params: Any) -> Sequence[Any]:
    async with engine.connect() as conn:
        return (await conn.execute(text(sql), params)).all()


# --------------------------------------------------------------------------- structure


async def test_upgrade_head_creates_all_tables(clean_db: AsyncEngine) -> None:
    rows = await _fetch(
        clean_db,
        "SELECT tablename FROM pg_tables WHERE schemaname = 'public' "
        "AND tablename <> 'alembic_version'",
    )
    assert {r.tablename for r in rows} == TABLES


async def test_money_columns_are_integer_and_no_floating_point_columns_exist(
    clean_db: AsyncEngine,
) -> None:
    rows = await _fetch(
        clean_db,
        "SELECT table_name, column_name, data_type FROM information_schema.columns "
        "WHERE table_schema = 'public'",
    )
    types = {(r.table_name, r.column_name): r.data_type for r in rows}
    for column in MONEY_COLUMNS:
        assert types[column] == "integer", column
    floating = {k: v for k, v in types.items() if v in {"real", "double precision", "numeric"}}
    assert floating == {}
    assert types[("price_snapshots", "discount_percent")] == "smallint"
    assert types[("price_snapshots", "currency")] == "character"
    assert types[("price_alerts", "triggered_rules")] == "jsonb"


async def test_all_check_constraints_exist(clean_db: AsyncEngine) -> None:
    rows = await _fetch(
        clean_db,
        "SELECT conname FROM pg_constraint c JOIN pg_namespace n ON n.oid = c.connamespace "
        "WHERE n.nspname = 'public' AND c.contype = 'c'",
    )
    assert {r.conname for r in rows} >= CHECK_CONSTRAINTS


async def test_all_unique_constraints_exist_with_expected_columns(clean_db: AsyncEngine) -> None:
    rows = await _fetch(
        clean_db,
        "SELECT c.conname, t.relname AS table_name, "
        "array_agg(a.attname ORDER BY k.ord) AS columns "
        "FROM pg_constraint c JOIN pg_class t ON t.oid = c.conrelid "
        "CROSS JOIN LATERAL unnest(c.conkey) WITH ORDINALITY AS k(attnum, ord) "
        "JOIN pg_attribute a ON a.attrelid = t.oid AND a.attnum = k.attnum "
        "WHERE c.contype = 'u' GROUP BY c.conname, t.relname",
    )
    found = {r.conname: (r.table_name, list(r.columns)) for r in rows}
    for name, expected in UNIQUE_CONSTRAINTS.items():
        assert found.get(name) == expected, name


async def test_performance_and_partial_indexes_exist(clean_db: AsyncEngine) -> None:
    rows = await _fetch(
        clean_db, "SELECT indexname, indexdef FROM pg_indexes WHERE schemaname = 'public'"
    )
    defs = {r.indexname: r.indexdef for r in rows}
    assert set(defs) >= INDEXES
    assert "(listing_id, collected_at DESC)" in defs["ix_price_snapshots_listing_collected_desc"]
    assert (
        "(listing_id, currency, final_price_cents)"
        in defs["ix_price_snapshots_listing_currency_min"]
    )
    assert (
        "WHERE ((availability)::text = 'available'::text)"
        in defs["ix_price_snapshots_listing_currency_min"]
    )
    # Phase 2 (FR-016): the Phase 1 pending index is replaced by the dispatchable index.
    assert "ix_alert_deliveries_pending" not in defs
    dispatchable = defs["ix_alert_deliveries_dispatchable"]
    assert "(status, next_retry_at, attempt_count, updated_at)" in dispatchable
    assert "WHERE" in dispatchable
    assert "'pending'" in dispatchable
    assert "'failed'" in dispatchable
    assert "'dead_letter'" not in dispatchable
    assert "(expires_at)" in defs["ix_price_search_cache_expires_at"]
    assert "(created_at DESC)" in defs["ix_price_alerts_created_at_desc"]


async def test_foreign_keys_cascade_on_delete(clean_db: AsyncEngine) -> None:
    rows = await _fetch(
        clean_db,
        "SELECT t.relname AS table_name, a.attname AS column_name, r.relname AS referred, "
        "c.confdeltype::text AS confdeltype FROM pg_constraint c "
        "JOIN pg_class t ON t.oid = c.conrelid JOIN pg_class r ON r.oid = c.confrelid "
        "JOIN pg_attribute a ON a.attrelid = t.oid AND a.attnum = c.conkey[1] "
        "WHERE c.contype = 'f'",
    )
    found = {(r.table_name, r.column_name, r.referred): r.confdeltype for r in rows}
    assert set(found) == CASCADE_FOREIGN_KEYS
    assert set(found.values()) == {"c"}


# --------------------------------------------------------------------------- Phase 2 structure


async def test_phase2_columns_have_data_model_types_and_defaults(clean_db: AsyncEngine) -> None:
    rows = await _fetch(
        clean_db,
        "SELECT table_name, column_name, data_type, character_maximum_length AS length, "
        "is_nullable, column_default FROM information_schema.columns "
        "WHERE table_schema = 'public' AND (table_name = 'price_search_cache' "
        "OR column_name IN ('cross_store_context', 'max_attempts', 'next_retry_at'))",
    )
    columns = {(r.table_name, r.column_name): r for r in rows}

    expected = {
        ("price_search_cache", "normalized_query"): ("character varying", 120, "NO"),
        ("price_search_cache", "currency_scope"): ("character varying", 3, "NO"),
        ("price_search_cache", "offers_by_currency"): ("jsonb", None, "NO"),
        ("price_search_cache", "storefront_statuses"): ("jsonb", None, "NO"),
        ("price_search_cache", "created_at"): ("timestamp with time zone", None, "NO"),
        ("price_search_cache", "expires_at"): ("timestamp with time zone", None, "NO"),
        ("price_alerts", "cross_store_context"): ("jsonb", None, "YES"),
        ("alert_deliveries", "max_attempts"): ("smallint", None, "NO"),
        ("alert_deliveries", "next_retry_at"): ("timestamp with time zone", None, "YES"),
    }
    assert {k: (c.data_type, c.length, c.is_nullable) for k, c in columns.items()} == expected
    assert columns[("alert_deliveries", "max_attempts")].column_default == "5"
    assert "now()" in columns[("price_search_cache", "created_at")].column_default


async def test_price_search_cache_has_composite_primary_key(clean_db: AsyncEngine) -> None:
    rows = await _fetch(
        clean_db,
        "SELECT c.conname, array_agg(a.attname ORDER BY k.ord) AS columns "
        "FROM pg_constraint c JOIN pg_class t ON t.oid = c.conrelid "
        "CROSS JOIN LATERAL unnest(c.conkey) WITH ORDINALITY AS k(attnum, ord) "
        "JOIN pg_attribute a ON a.attrelid = t.oid AND a.attnum = k.attnum "
        "WHERE c.contype = 'p' AND t.relname = 'price_search_cache' GROUP BY c.conname",
    )
    assert [(r.conname, list(r.columns)) for r in rows] == [
        ("pk_price_search_cache", ["normalized_query", "currency_scope"])
    ]


# --------------------------------------------------------------------------- behaviour


async def _insert_listing(engine: AsyncEngine, **overrides: Any) -> uuid.UUID:
    game_id, listing_id = uuid.uuid4(), uuid.uuid4()
    values: dict[str, Any] = {
        "id": listing_id,
        "game_id": game_id,
        "storefront": "steam",
        "external_id": str(uuid.uuid4())[:8],
        "store_url": "https://store.steampowered.com/app/1/",
        "currency": "BRL",
        **overrides,
    }
    columns = ", ".join(values)
    placeholders = ", ".join(f":{k}" for k in values)
    async with engine.begin() as conn:
        await conn.execute(
            text("INSERT INTO tracked_games (id, title) VALUES (:id, 'Game')"), {"id": game_id}
        )
        await conn.execute(
            text(f"INSERT INTO storefront_listings ({columns}) VALUES ({placeholders})"),  # noqa: S608
            values,
        )
    return listing_id


async def _insert_snapshot(engine: AsyncEngine, listing_id: uuid.UUID, **overrides: Any) -> None:
    values: dict[str, Any] = {
        "id": uuid.uuid4(),
        "event_id": uuid.uuid4(),
        "listing_id": listing_id,
        "base_price_cents": 24990,
        "final_price_cents": 12495,
        "discount_percent": 50,
        "currency": "BRL",
        "availability": "available",
        "store_url": "https://store.steampowered.com/app/1/",
        **overrides,
    }
    columns = ", ".join(values)
    placeholders = ", ".join(f":{k}" for k in values)
    async with engine.begin() as conn:
        await conn.execute(
            text(
                f"INSERT INTO price_snapshots ({columns}, collected_at) "  # noqa: S608
                f"VALUES ({placeholders}, now())"
            ),
            values,
        )


async def test_listing_defaults_and_identity_uniqueness(clean_db: AsyncEngine) -> None:
    listing_id = await _insert_listing(clean_db, external_id="1245620")
    (row,) = await _fetch(
        clean_db, "SELECT status FROM storefront_listings WHERE id = :id", id=listing_id
    )
    assert row.status == "active"

    with pytest.raises(IntegrityError, match="uq_storefront_listings_identity"):
        await _insert_listing(clean_db, external_id="1245620")
    # Same storefront product in a different currency is a distinct listing (FR-003).
    await _insert_listing(clean_db, external_id="1245620", currency="USD")


@pytest.mark.parametrize(
    ("overrides", "constraint"),
    [
        ({"currency": "br"}, "ck_storefront_listings_currency_iso4217"),
        ({"currency": "usd"}, "ck_storefront_listings_currency_iso4217"),
        ({"status": "deleted"}, "ck_storefront_listings_status_enum"),
        ({"target_price_cents": -1}, "ck_storefront_listings_target_price_non_negative"),
        (
            {"last_alerted_price_cents": -5},
            "ck_storefront_listings_last_alerted_price_non_negative",
        ),
        ({"last_availability": "gone"}, "ck_storefront_listings_last_availability_enum"),
    ],
)
async def test_listing_check_constraints_reject_invalid_rows(
    clean_db: AsyncEngine, overrides: dict[str, Any], constraint: str
) -> None:
    with pytest.raises(IntegrityError, match=constraint):
        await _insert_listing(clean_db, **overrides)


@pytest.mark.parametrize(
    ("overrides", "constraint"),
    [
        ({"final_price_cents": 30000}, "ck_price_snapshots_price_order"),
        ({"base_price_cents": -1, "final_price_cents": -1}, "non_negative"),
        ({"final_price_cents": -1}, "ck_price_snapshots_final_price_non_negative"),
        ({"discount_percent": 101}, "ck_price_snapshots_discount_percent_range"),
        ({"discount_percent": -1}, "ck_price_snapshots_discount_percent_range"),
        ({"currency": "usd"}, "ck_price_snapshots_currency_iso4217"),
        ({"availability": "sold_out"}, "ck_price_snapshots_availability_enum"),
    ],
)
async def test_snapshot_check_constraints_reject_invalid_rows(
    clean_db: AsyncEngine, overrides: dict[str, Any], constraint: str
) -> None:
    listing_id = await _insert_listing(clean_db)
    with pytest.raises(IntegrityError, match=constraint):
        await _insert_snapshot(clean_db, listing_id, **overrides)


async def test_snapshot_event_id_is_unique(clean_db: AsyncEngine) -> None:
    listing_id = await _insert_listing(clean_db)
    event_id = uuid.uuid4()
    await _insert_snapshot(clean_db, listing_id, event_id=event_id)
    with pytest.raises(IntegrityError, match="uq_price_snapshots_event_id"):
        await _insert_snapshot(clean_db, listing_id, event_id=event_id)


async def test_alert_and_delivery_constraints(clean_db: AsyncEngine) -> None:
    listing_id = await _insert_listing(clean_db)
    snapshot_id = uuid.uuid4()
    await _insert_snapshot(clean_db, listing_id, id=snapshot_id)
    alert_sql = text(
        "INSERT INTO price_alerts (id, snapshot_id, listing_id, triggered_rules, game_title, "
        "storefront, currency, base_price_cents, final_price_cents, discount_percent, store_url) "
        "VALUES (:id, :snapshot_id, :listing_id, CAST(:rules AS JSONB), 'Game', 'steam', 'BRL', "
        "24990, 12495, 50, 'https://store.steampowered.com/app/1/')"
    )
    params = {"snapshot_id": snapshot_id, "listing_id": listing_id}

    with pytest.raises(IntegrityError, match="ck_price_alerts_triggered_rules_non_empty"):
        async with clean_db.begin() as conn:
            await conn.execute(alert_sql, {**params, "id": uuid.uuid4(), "rules": "[]"})

    alert_id = uuid.uuid4()
    async with clean_db.begin() as conn:
        await conn.execute(
            alert_sql, {**params, "id": alert_id, "rules": '["major_discount_drop"]'}
        )
    with pytest.raises(IntegrityError, match="uq_price_alerts_snapshot_id"):
        async with clean_db.begin() as conn:
            await conn.execute(
                alert_sql, {**params, "id": uuid.uuid4(), "rules": '["all_time_low"]'}
            )

    delivery_sql = text(
        "INSERT INTO alert_deliveries (id, alert_id, channel) VALUES (:id, :alert_id, :channel)"
    )
    async with clean_db.begin() as conn:
        await conn.execute(
            delivery_sql, {"id": uuid.uuid4(), "alert_id": alert_id, "channel": "discord"}
        )
    (delivery,) = await _fetch(
        clean_db,
        "SELECT status, attempt_count FROM alert_deliveries WHERE alert_id = :a",
        a=alert_id,
    )
    assert (delivery.status, delivery.attempt_count) == ("pending", 0)

    with pytest.raises(IntegrityError, match="uq_alert_deliveries_alert_channel"):
        async with clean_db.begin() as conn:
            await conn.execute(
                delivery_sql, {"id": uuid.uuid4(), "alert_id": alert_id, "channel": "discord"}
            )
    with pytest.raises(IntegrityError, match="ck_alert_deliveries_channel_enum"):
        async with clean_db.begin() as conn:
            await conn.execute(
                delivery_sql, {"id": uuid.uuid4(), "alert_id": alert_id, "channel": "email"}
            )


async def _insert_alert(engine: AsyncEngine, **overrides: Any) -> uuid.UUID:
    listing_id = await _insert_listing(engine)
    snapshot_id = uuid.uuid4()
    await _insert_snapshot(engine, listing_id, id=snapshot_id)
    values: dict[str, Any] = {
        "id": uuid.uuid4(),
        "snapshot_id": snapshot_id,
        "listing_id": listing_id,
        "rules": '["all_time_low"]',
        "context": None,
        **overrides,
    }
    async with engine.begin() as conn:
        await conn.execute(
            text(
                "INSERT INTO price_alerts (id, snapshot_id, listing_id, triggered_rules, "
                "game_title, storefront, currency, base_price_cents, final_price_cents, "
                "discount_percent, store_url, cross_store_context) VALUES (:id, :snapshot_id, "
                ":listing_id, CAST(:rules AS JSONB), 'Game', 'steam', 'BRL', 24990, 12495, 50, "
                "'https://store.steampowered.com/app/1/', CAST(:context AS JSONB))"
            ),
            values,
        )
    alert_id: uuid.UUID = values["id"]
    return alert_id


async def _insert_delivery(engine: AsyncEngine, alert_id: uuid.UUID, **overrides: Any) -> None:
    values: dict[str, Any] = {
        "id": uuid.uuid4(),
        "alert_id": alert_id,
        "channel": "telegram",
        **overrides,
    }
    columns = ", ".join(values)
    placeholders = ", ".join(f":{k}" for k in values)
    async with engine.begin() as conn:
        await conn.execute(
            text(f"INSERT INTO alert_deliveries ({columns}) VALUES ({placeholders})"),  # noqa: S608
            values,
        )


async def test_alert_cross_store_context_is_nullable_jsonb(clean_db: AsyncEngine) -> None:
    context = (
        '{"is_best_tracked_price": false, "cheapest_competing_storefront": "gog", '
        '"cheapest_competing_price_cents": 6990, '
        '"cheapest_competing_store_url": "https://www.gog.com/en/game/cyberpunk_2077", '
        '"cheapest_competing_collected_at": "2026-11-30T12:00:00Z"}'
    )
    without = await _insert_alert(clean_db)
    with_context = await _insert_alert(clean_db, context=context)

    rows = await _fetch(clean_db, "SELECT id, cross_store_context FROM price_alerts")
    found = {r.id: r.cross_store_context for r in rows}
    assert found[without] is None
    assert found[with_context]["cheapest_competing_price_cents"] == 6990


async def test_delivery_retry_defaults_and_dead_letter_status(clean_db: AsyncEngine) -> None:
    alert_id = await _insert_alert(clean_db)
    await _insert_delivery(clean_db, alert_id, channel="discord")
    await _insert_delivery(clean_db, alert_id, status="dead_letter", attempt_count=5)

    rows = await _fetch(
        clean_db,
        "SELECT channel, status, attempt_count, max_attempts, next_retry_at "
        "FROM alert_deliveries ORDER BY channel",
    )
    assert [tuple(r) for r in rows] == [
        ("discord", "pending", 0, 5, None),
        ("telegram", "dead_letter", 5, 5, None),
    ]


@pytest.mark.parametrize(
    ("overrides", "constraint"),
    [
        ({"status": "abandoned"}, "ck_alert_deliveries_status_enum"),
        ({"max_attempts": 0}, "ck_alert_deliveries_max_attempts_positive"),
        ({"max_attempts": -1}, "ck_alert_deliveries_max_attempts_positive"),
    ],
)
async def test_delivery_phase2_check_constraints_reject_invalid_rows(
    clean_db: AsyncEngine, overrides: dict[str, Any], constraint: str
) -> None:
    alert_id = await _insert_alert(clean_db)
    with pytest.raises(IntegrityError, match=constraint):
        await _insert_delivery(clean_db, alert_id, **overrides)


_CACHE_SQL = text(
    "INSERT INTO price_search_cache (normalized_query, currency_scope, offers_by_currency, "
    "storefront_statuses, expires_at) VALUES (:query, :scope, CAST(:offers AS JSONB), "
    "CAST(:statuses AS JSONB), now() + make_interval(secs => :ttl))"
)


async def _insert_cache(engine: AsyncEngine, **overrides: Any) -> None:
    values: dict[str, Any] = {
        "query": "hollow knight",
        "scope": "ALL",
        "offers": '{"BRL": [], "USD": []}',
        "statuses": "[]",
        "ttl": 1200,
        **overrides,
    }
    async with engine.begin() as conn:
        await conn.execute(_CACHE_SQL, values)


async def test_price_search_cache_accepts_valid_rows_per_currency_scope(
    clean_db: AsyncEngine,
) -> None:
    for scope in ("BRL", "USD", "ALL"):
        await _insert_cache(clean_db, scope=scope)
    await _insert_cache(clean_db, query="x" * 120)

    rows = await _fetch(
        clean_db,
        "SELECT currency_scope, created_at, expires_at - created_at AS ttl "
        "FROM price_search_cache WHERE normalized_query = 'hollow knight' ORDER BY 1",
    )
    assert [r.currency_scope for r in rows] == ["ALL", "BRL", "USD"]
    assert all(r.created_at is not None and r.ttl.total_seconds() == 1200 for r in rows)


async def test_price_search_cache_primary_key_rejects_duplicate_query_scope(
    clean_db: AsyncEngine,
) -> None:
    await _insert_cache(clean_db, scope="BRL")
    with pytest.raises(IntegrityError, match="pk_price_search_cache"):
        await _insert_cache(clean_db, scope="BRL")


@pytest.mark.parametrize(
    ("overrides", "constraint"),
    [
        ({"query": ""}, "ck_price_search_cache_query_non_empty"),
        ({"scope": "EUR"}, "ck_price_search_cache_currency_scope"),
        ({"scope": "brl"}, "ck_price_search_cache_currency_scope"),
        ({"ttl": 0}, "ck_price_search_cache_expires_after_created"),
        ({"ttl": -60}, "ck_price_search_cache_expires_after_created"),
        ({"offers": None}, "not-null"),
        ({"statuses": None}, "not-null"),
    ],
)
async def test_price_search_cache_check_constraints_reject_invalid_rows(
    clean_db: AsyncEngine, overrides: dict[str, Any], constraint: str
) -> None:
    with pytest.raises(IntegrityError, match=constraint):
        await _insert_cache(clean_db, **overrides)


async def test_orm_none_jsonb_values_are_sql_null_not_json_null(
    clean_db: AsyncEngine, session_factory: async_sessionmaker[AsyncSession]
) -> None:
    """An explicit Python ``None`` must persist as SQL NULL (data-model.md), not JSON 'null'."""
    alert_id = await _insert_alert(clean_db)
    async with session_factory() as session:
        alert = await session.get(PriceAlert, alert_id)
        assert alert is not None
        alert.cross_store_context = {"is_best_tracked_price": True}
        await session.commit()
        alert.cross_store_context = None
        await session.commit()

    (row,) = await _fetch(
        clean_db,
        "SELECT cross_store_context IS NULL AS sql_null FROM price_alerts WHERE id = :id",
        id=alert_id,
    )
    assert row.sql_null is True


@pytest.mark.parametrize("column", ["offers_by_currency", "storefront_statuses"])
async def test_orm_none_cannot_bypass_not_null_cache_payloads(
    clean_db: AsyncEngine, session_factory: async_sessionmaker[AsyncSession], column: str
) -> None:
    values: dict[str, Any] = {
        "normalized_query": "hollow knight",
        "currency_scope": "ALL",
        "offers_by_currency": {"BRL": [], "USD": []},
        "storefront_statuses": [],
        "expires_at": datetime.now(UTC) + timedelta(minutes=20),
        column: None,
    }
    async with session_factory() as session:
        session.add(PriceSearchCache(**values))
        with pytest.raises(IntegrityError, match="not-null"):
            await session.commit()


async def test_deleting_a_game_cascades_to_listings_and_snapshots(clean_db: AsyncEngine) -> None:
    listing_id = await _insert_listing(clean_db)
    await _insert_snapshot(clean_db, listing_id)
    async with clean_db.begin() as conn:
        await conn.execute(text("DELETE FROM tracked_games"))
    rows = await _fetch(clean_db, "SELECT count(*) AS n FROM price_snapshots")
    assert rows[0].n == 0


# --------------------------------------------------------------------------- lifecycle


async def test_orm_models_match_migrated_schema(clean_db: AsyncEngine) -> None:
    def _diff(conn: Connection) -> list[Any]:
        context = MigrationContext.configure(conn, opts={"compare_type": True})
        return list(compare_metadata(context, Base.metadata))

    async with clean_db.connect() as conn:
        diffs = await conn.run_sync(_diff)
    assert diffs == []


def test_downgrade_base_then_upgrade_head_round_trips(
    migrated_database_url: str, alembic_runner: AlembicRunner
) -> None:
    run_alembic = alembic_runner
    down = run_alembic(migrated_database_url, "downgrade", "base")
    assert down.returncode == 0, down.stderr
    current = run_alembic(migrated_database_url, "current")
    assert "(head)" not in current.stdout

    up = run_alembic(migrated_database_url, "upgrade", "head")
    assert up.returncode == 0, up.stderr
    current = run_alembic(migrated_database_url, "current")
    assert "0002 (head)" in current.stdout


async def test_downgrade_0002_restores_phase1_schema_then_upgrade_reapplies(
    clean_db: AsyncEngine, migrated_database_url: str, alembic_runner: AlembicRunner
) -> None:
    # A dead_letter row cannot satisfy the Phase 1 status CHECK: downgrade maps it to 'failed'
    # with attempt_count raised to the Phase 1 poll's max_attempts cap (10), so no Phase 1 poll
    # can dispatch it again. Other rows keep their attempt_count.
    alert_id = await _insert_alert(clean_db)
    await _insert_delivery(
        clean_db, alert_id, channel="discord", status="dead_letter", attempt_count=5
    )
    await _insert_delivery(clean_db, alert_id, channel="telegram", status="failed", attempt_count=2)
    await _insert_cache(clean_db)

    down = alembic_runner(migrated_database_url, "downgrade", "-1")
    assert down.returncode == 0, down.stderr
    try:
        current = alembic_runner(migrated_database_url, "current")
        assert "0001" in current.stdout
        assert "(head)" not in current.stdout

        tables = await _fetch(
            clean_db, "SELECT tablename FROM pg_tables WHERE schemaname = 'public'"
        )
        assert "price_search_cache" not in {r.tablename for r in tables}
        columns = await _fetch(
            clean_db,
            "SELECT column_name FROM information_schema.columns WHERE table_schema = 'public' "
            "AND column_name IN ('cross_store_context', 'max_attempts', 'next_retry_at')",
        )
        assert columns == []
        indexes = await _fetch(
            clean_db, "SELECT indexname FROM pg_indexes WHERE schemaname = 'public'"
        )
        names = {r.indexname for r in indexes}
        assert "ix_alert_deliveries_pending" in names
        assert "ix_alert_deliveries_dispatchable" not in names
        deliveries = await _fetch(
            clean_db, "SELECT channel, status, attempt_count FROM alert_deliveries ORDER BY channel"
        )
        assert [tuple(d) for d in deliveries] == [
            ("discord", "failed", 10),
            ("telegram", "failed", 2),
        ]
        with pytest.raises(IntegrityError, match="ck_alert_deliveries_status_enum"):
            async with clean_db.begin() as conn:
                await conn.execute(text("UPDATE alert_deliveries SET status = 'dead_letter'"))
    finally:
        up = alembic_runner(migrated_database_url, "upgrade", "head")
        assert up.returncode == 0, up.stderr

    current = alembic_runner(migrated_database_url, "current")
    assert "0002 (head)" in current.stdout
    deliveries = await _fetch(
        clean_db,
        "SELECT channel, status, attempt_count, max_attempts "
        "FROM alert_deliveries ORDER BY channel",
    )
    assert [tuple(d) for d in deliveries] == [
        ("discord", "failed", 10, 5),
        ("telegram", "failed", 2, 5),
    ]
