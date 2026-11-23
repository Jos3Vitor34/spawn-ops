"""Unit tests for the declarative base and Neon PgBouncer-compatible engine factory (T010)."""

from __future__ import annotations

from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker
from sqlalchemy.pool import NullPool

from spawnops_analytics.db.base import (
    Base,
    build_engine_options,
    create_engine,
    create_session_factory,
)
from spawnops_analytics.db.url import normalize_database_url

NEON_POOLER = (
    "postgresql://owner:pw@ep-x-pooler.us-east-2.aws.neon.tech/neondb"
    "?sslmode=require&channel_binding=require"
)


def test_engine_options_disable_prepared_statement_caches_for_pgbouncer() -> None:
    options = build_engine_options(normalize_database_url(NEON_POOLER))

    connect_args = options["connect_args"]
    assert connect_args["statement_cache_size"] == 0
    assert connect_args["prepared_statement_cache_size"] == 0
    assert connect_args["ssl"] is True
    name_func = connect_args["prepared_statement_name_func"]
    assert name_func() != name_func()
    assert options["poolclass"] is NullPool
    assert options["pool_pre_ping"] is True


def test_engine_options_for_local_url_have_no_ssl() -> None:
    options = build_engine_options(
        normalize_database_url("postgresql+asyncpg://postgres:postgres@localhost:5432/spawnops")
    )

    assert "ssl" not in options["connect_args"]


async def test_create_engine_uses_asyncpg_and_null_pool() -> None:
    engine = create_engine(NEON_POOLER)
    try:
        assert engine.url.drivername == "postgresql+asyncpg"
        assert "sslmode" not in engine.url.query
        assert isinstance(engine.pool, NullPool)
    finally:
        await engine.dispose()


async def test_session_factory_does_not_expire_on_commit() -> None:
    engine = create_engine("postgresql+asyncpg://postgres:postgres@localhost:5432/spawnops")
    try:
        factory = create_session_factory(engine)
        assert isinstance(factory, async_sessionmaker)
        assert factory.kw["expire_on_commit"] is False
        async with factory() as session:
            assert isinstance(session, AsyncSession)
    finally:
        await engine.dispose()


def test_metadata_has_deterministic_naming_convention() -> None:
    convention = Base.metadata.naming_convention
    assert convention["pk"] == "pk_%(table_name)s"
    assert convention["fk"] == "fk_%(table_name)s_%(column_0_name)s_%(referred_table_name)s"
    assert convention["ck"] == "ck_%(table_name)s_%(constraint_name)s"
