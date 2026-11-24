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
import time
from collections.abc import AsyncIterator, Callable
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import httpx
import pytest
import pytest_asyncio
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, async_sessionmaker
from sqlalchemy.ext.asyncio import create_async_engine as create_raw_async_engine

from spawnops_analytics.core.config import Settings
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


# --------------------------------------------------------------------------- FastAPI app (Phase 3)

TEST_OPERATOR_TOKEN = "test-operator-token-0123456789abcdef"
SettingsFactory = Callable[..., Settings]


@pytest.fixture
def manifest_path(tmp_path: Path) -> Path:
    return tmp_path / "manifest" / "active-listings.json"


@pytest.fixture
def make_settings(migrated_database_url: str, manifest_path: Path) -> SettingsFactory:
    """Build app settings for the test database; OIDC verification is off unless overridden."""

    def factory(**overrides: Any) -> Settings:
        values: dict[str, Any] = {
            "database_url": migrated_database_url,
            "operator_api_token": TEST_OPERATOR_TOKEN,
            "pubsub_oidc_verify": False,
            "pubsub_oidc_audience": None,
            "pubsub_push_sa_email": None,
            "catalog_manifest_bucket": None,
            "catalog_manifest_local_path": str(manifest_path),
            **overrides,
        }
        return Settings(**values)

    return factory


@pytest.fixture
def operator_headers() -> dict[str, str]:
    return {"Authorization": f"Bearer {TEST_OPERATOR_TOKEN}"}


@pytest_asyncio.fixture(loop_scope="session")
async def api_client(
    clean_db: AsyncEngine,
    session_factory: async_sessionmaker[AsyncSession],
    make_settings: SettingsFactory,
) -> AsyncIterator[httpx.AsyncClient]:
    """In-process client for the real FastAPI app wired to the PostgreSQL 16 test database."""
    from spawnops_analytics.main import create_app  # noqa: PLC0415 - Phase 3 module

    app = create_app(make_settings(), session_factory=session_factory)
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://testserver") as client:
        yield client


# --------------------------------------------------------------------------- Google OIDC (push)

OIDC_AUDIENCE = "https://analytics-py.test.run.app/internal/pubsub/price-collected"
OIDC_PUSH_SA = "sa-pubsub-push@spawnops-test.iam.gserviceaccount.com"
_OIDC_KEY_ID = "conftest-key-1"


@dataclass(frozen=True)
class GoogleOidc:
    """Issues real RS256 Google-style ID tokens trusted by the patched certificate fetch."""

    private_pem: str
    audience: str = OIDC_AUDIENCE
    sa_email: str = OIDC_PUSH_SA

    def token(self, **claims: Any) -> str:
        from google.auth import crypt, jwt  # noqa: PLC0415

        now = int(time.time())
        payload = {
            "iss": "https://accounts.google.com",
            "aud": self.audience,
            "sub": "1234567890",
            "email": self.sa_email,
            "email_verified": True,
            "iat": now,
            "exp": now + 3600,
            **claims,
        }
        signer = crypt.RSASigner.from_string(  # type: ignore[no-untyped-call]
            self.private_pem, key_id=_OIDC_KEY_ID
        )
        encoded: bytes = jwt.encode(signer, payload)  # type: ignore[no-untyped-call]
        return encoded.decode()

    def headers(self, **claims: Any) -> dict[str, str]:
        return {"Authorization": f"Bearer {self.token(**claims)}"}


@pytest.fixture(scope="session")
def _oidc_key_material() -> tuple[str, str]:
    from cryptography import x509  # noqa: PLC0415
    from cryptography.hazmat.primitives import hashes, serialization  # noqa: PLC0415
    from cryptography.hazmat.primitives.asymmetric import rsa  # noqa: PLC0415
    from cryptography.x509.oid import NameOID  # noqa: PLC0415

    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "spawnops-conftest")])
    now = datetime.now(UTC)
    cert = (
        x509.CertificateBuilder()
        .subject_name(name)
        .issuer_name(name)
        .public_key(key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(now - timedelta(days=1))
        .not_valid_after(now + timedelta(days=1))
        .sign(key, hashes.SHA256())
    )
    private_pem = key.private_bytes(
        serialization.Encoding.PEM,
        serialization.PrivateFormat.PKCS8,
        serialization.NoEncryption(),
    ).decode()
    return private_pem, cert.public_bytes(serialization.Encoding.PEM).decode()


@pytest.fixture
def google_oidc(monkeypatch: pytest.MonkeyPatch, _oidc_key_material: tuple[str, str]) -> GoogleOidc:
    """Trust the test signing certificate instead of downloading Google's public certs."""
    from google.oauth2 import id_token  # noqa: PLC0415

    private_pem, cert_pem = _oidc_key_material
    monkeypatch.setattr(id_token, "_fetch_certs", lambda _request, _url: {_OIDC_KEY_ID: cert_pem})
    return GoogleOidc(private_pem=private_pem)
