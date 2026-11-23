"""Shared pytest fixtures: real PostgreSQL 16 harness (never SQLite) and HTTP client factory.

Integration tests run against a dedicated ``spawnops_test`` database (override with
``TEST_DATABASE_URL``) on the Docker Compose / CI PostgreSQL 16 server, so local development
data in ``spawnops`` is never truncated. The database is created on demand, migrated once per
session with the real ``alembic upgrade head`` CLI, and truncated before every test.
"""

from __future__ import annotations

import os
import re
import subprocess
import sys
from collections.abc import AsyncIterator, Callable
from pathlib import Path

import httpx
import pytest
import pytest_asyncio
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, async_sessionmaker
from sqlalchemy.ext.asyncio import create_async_engine as create_raw_async_engine

from spawnops_analytics.db.base import create_engine, create_session_factory
from spawnops_analytics.db.url import normalize_database_url

SERVICE_ROOT = Path(__file__).resolve().parents[1]
# 127.0.0.1 (not "localhost"): on Windows, "localhost" resolves to ::1 first and every new
# NullPool connection pays a ~2 s IPv6 fallback because Compose binds IPv4 only.
DEFAULT_TEST_DATABASE_URL = "postgresql+asyncpg://postgres:postgres@127.0.0.1:5432/spawnops_test"
_SAFE_IDENTIFIER = re.compile(r"^[a-z_][a-z0-9_]{0,57}_test$")
_LOOPBACK_HOSTS = frozenset({"localhost", "127.0.0.1", "::1", "postgres"})
_ALLOW_REMOTE_ENV = "SPAWNOPS_ALLOW_REMOTE_TEST_DB"

AsgiClientFactory = Callable[..., httpx.AsyncClient]
AlembicRunner = Callable[..., "subprocess.CompletedProcess[str]"]


def run_alembic(database_url: str, *args: str) -> subprocess.CompletedProcess[str]:
    """Run the real Alembic CLI against ``database_url`` (``DIRECT_DATABASE_URL`` path)."""
    env = {**os.environ, "DIRECT_DATABASE_URL": database_url}
    return subprocess.run(  # noqa: S603 - fixed argv, no shell
        [sys.executable, "-m", "alembic", *args],
        cwd=SERVICE_ROOT,
        env=env,
        capture_output=True,
        text=True,
        check=False,
        timeout=120,
    )


@pytest.fixture(scope="session")
def alembic_runner() -> AlembicRunner:
    """Expose :func:`run_alembic` to tests (conftest modules are not importable)."""
    return run_alembic


@pytest.fixture(scope="session")
def test_database_url() -> str:
    return os.environ.get("TEST_DATABASE_URL", DEFAULT_TEST_DATABASE_URL)


@pytest_asyncio.fixture(scope="session", loop_scope="session")
async def ensure_test_database(test_database_url: str) -> str:
    """Create the dedicated test database if it does not exist yet."""
    # The harness truncates every table and runs ``alembic downgrade base``: refuse anything
    # that is not clearly a disposable *_test database on a local server.
    url = normalize_database_url(test_database_url).url
    name = url.database or ""
    if not _SAFE_IDENTIFIER.fullmatch(name):
        pytest.fail(f"Refusing destructive tests on {name!r}: database name must end in '_test'")
    if url.host not in _LOOPBACK_HOSTS and os.environ.get(_ALLOW_REMOTE_ENV) != "1":
        pytest.fail(f"Refusing non-local test database host; set {_ALLOW_REMOTE_ENV}=1 to opt in")
    normalized = normalize_database_url(test_database_url)
    admin = create_raw_async_engine(
        normalized.url.set(database="postgres"),
        connect_args=normalized.connect_args,
        isolation_level="AUTOCOMMIT",
    )
    try:
        async with admin.connect() as conn:
            exists = await conn.scalar(
                text("SELECT 1 FROM pg_database WHERE datname = :name"), {"name": name}
            )
            if not exists:
                await conn.execute(text(f'CREATE DATABASE "{name}"'))
    finally:
        await admin.dispose()
    return test_database_url


@pytest.fixture(scope="session")
def migrated_database_url(ensure_test_database: str) -> str:
    """Run ``alembic upgrade head`` once per test session."""
    result = run_alembic(ensure_test_database, "upgrade", "head")
    if result.returncode != 0:
        pytest.fail(f"alembic upgrade head failed:\n{result.stdout}\n{result.stderr}")
    return ensure_test_database


@pytest_asyncio.fixture(scope="session", loop_scope="session")
async def db_engine(migrated_database_url: str) -> AsyncIterator[AsyncEngine]:
    engine = create_engine(migrated_database_url)
    yield engine
    await engine.dispose()


@pytest.fixture(scope="session")
def session_factory(db_engine: AsyncEngine) -> async_sessionmaker[AsyncSession]:
    return create_session_factory(db_engine)


async def truncate_all_tables(engine: AsyncEngine) -> None:
    async with engine.begin() as conn:
        tables = (
            await conn.execute(
                text(
                    "SELECT tablename FROM pg_tables "
                    "WHERE schemaname = 'public' AND tablename <> 'alembic_version'"
                )
            )
        ).scalars()
        names = ", ".join(f'"{name}"' for name in tables)
        if names:
            await conn.execute(text(f"TRUNCATE {names} RESTART IDENTITY CASCADE"))


@pytest_asyncio.fixture(loop_scope="session")
async def clean_db(db_engine: AsyncEngine) -> AsyncEngine:
    """Truncate every application table before the test runs."""
    await truncate_all_tables(db_engine)
    return db_engine


@pytest_asyncio.fixture(loop_scope="session")
async def db_session(
    clean_db: AsyncEngine, session_factory: async_sessionmaker[AsyncSession]
) -> AsyncIterator[AsyncSession]:
    async with session_factory() as session:
        yield session
        await session.rollback()


@pytest.fixture
def asgi_client_factory() -> AsgiClientFactory:
    """Build an ``httpx.AsyncClient`` bound in-process to an ASGI app (FastAPI in Phase 3)."""

    def factory(app: object, base_url: str = "http://testserver") -> httpx.AsyncClient:
        transport = httpx.ASGITransport(app=app)  # type: ignore[arg-type]
        return httpx.AsyncClient(transport=transport, base_url=base_url)

    return factory
