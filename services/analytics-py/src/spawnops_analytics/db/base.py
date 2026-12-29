"""SQLAlchemy 2.1+ declarative base and Neon PgBouncer-compatible async engine factory."""

from __future__ import annotations

from typing import Any
from uuid import uuid4

from sqlalchemy import MetaData
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, async_sessionmaker
from sqlalchemy.ext.asyncio import create_async_engine as _create_async_engine
from sqlalchemy.orm import DeclarativeBase
from sqlalchemy.pool import NullPool

from spawnops_analytics.db.url import NormalizedDatabaseURL, normalize_database_url

NAMING_CONVENTION: dict[str, str] = {
    "ix": "ix_%(column_0_label)s",
    "uq": "uq_%(table_name)s_%(column_0_name)s",
    "ck": "ck_%(table_name)s_%(constraint_name)s",
    "fk": "fk_%(table_name)s_%(column_0_name)s_%(referred_table_name)s",
    "pk": "pk_%(table_name)s",
}


class Base(DeclarativeBase):
    """Declarative base for all analytics-py ORM models."""

    metadata = MetaData(naming_convention=NAMING_CONVENTION)


def _unique_prepared_statement_name() -> str:
    return f"__asyncpg_{uuid4()}__"


def build_engine_options(normalized: NormalizedDatabaseURL) -> dict[str, Any]:
    """Engine keyword arguments safe behind Neon's PgBouncer transaction pooler.

    Prepared-statement caches are disabled and statement names are randomized so pooled
    server connections never see colliding prepared statements; ``NullPool`` lets Cloud Run
    instances scale to zero without holding idle connections.
    """
    connect_args: dict[str, Any] = {
        **normalized.connect_args,
        "statement_cache_size": 0,
        "prepared_statement_cache_size": 0,
        "prepared_statement_name_func": _unique_prepared_statement_name,
    }
    return {"connect_args": connect_args, "poolclass": NullPool, "pool_pre_ping": True}


def create_engine(database_url: str) -> AsyncEngine:
    """Create an async engine from a standard or asyncpg PostgreSQL URL."""
    normalized = normalize_database_url(database_url)
    return _create_async_engine(normalized.url, **build_engine_options(normalized))


def create_session_factory(engine: AsyncEngine) -> async_sessionmaker[AsyncSession]:
    """Create the session factory used by request handlers and services."""
    return async_sessionmaker(engine, expire_on_commit=False)
