"""Unit tests for Neon / local PostgreSQL URL normalization to asyncpg (T010, T014)."""

from __future__ import annotations

import pytest

from spawnops_analytics.db.url import normalize_database_url, resolve_migration_database_url

NEON_DIRECT = (
    "postgresql://neondb_owner:npg_S3cr3t@ep-cool-darkness-123456.us-east-2.aws.neon.tech"
    "/neondb?sslmode=require&channel_binding=require"
)
COMPOSE_LOCAL = "postgresql+asyncpg://postgres:postgres@localhost:5432/spawnops"


def test_standard_neon_connection_string_is_normalized_for_asyncpg() -> None:
    normalized = normalize_database_url(NEON_DIRECT)

    assert normalized.url.drivername == "postgresql+asyncpg"
    assert normalized.url.host == "ep-cool-darkness-123456.us-east-2.aws.neon.tech"
    assert normalized.url.username == "neondb_owner"
    assert normalized.url.password == "npg_S3cr3t"
    assert normalized.url.database == "neondb"
    assert dict(normalized.url.query) == {}
    assert normalized.connect_args == {"ssl": True}


def test_docker_compose_local_url_is_unchanged_and_has_no_ssl() -> None:
    normalized = normalize_database_url(COMPOSE_LOCAL)

    assert normalized.url.render_as_string(hide_password=False) == COMPOSE_LOCAL
    assert normalized.connect_args == {}


@pytest.mark.parametrize(
    "scheme", ["postgres", "postgresql", "postgresql+psycopg2", "postgresql+asyncpg"]
)
def test_scheme_is_rewritten_to_asyncpg(scheme: str) -> None:
    normalized = normalize_database_url(f"{scheme}://u:p@postgres:5432/db")

    assert normalized.url.drivername == "postgresql+asyncpg"
    assert normalized.connect_args == {}


@pytest.mark.parametrize("mode", ["require", "verify-ca", "verify-full", "REQUIRE"])
def test_ssl_required_modes_enable_ssl(mode: str) -> None:
    normalized = normalize_database_url(f"postgresql://u:p@db.example.com/db?sslmode={mode}")

    assert normalized.connect_args == {"ssl": True}
    assert "sslmode" not in normalized.url.query


@pytest.mark.parametrize("mode", ["allow", "prefer"])
def test_opportunistic_ssl_modes_are_passed_to_asyncpg(mode: str) -> None:
    normalized = normalize_database_url(f"postgresql://u:p@db.example.com/db?sslmode={mode}")

    assert normalized.connect_args == {"ssl": mode}


def test_sslmode_disable_explicitly_disables_ssl_for_local_dev() -> None:
    normalized = normalize_database_url("postgres://u:p@localhost/db?sslmode=disable")

    assert normalized.connect_args == {"ssl": False}
    assert dict(normalized.url.query) == {}


def test_neon_host_without_sslmode_still_requires_ssl() -> None:
    normalized = normalize_database_url(
        "postgresql://u:p@ep-x-pooler.eu-central-1.aws.neon.tech/db"
    )

    assert normalized.connect_args == {"ssl": True}


def test_unrelated_query_parameters_are_preserved() -> None:
    normalized = normalize_database_url(
        "postgresql://u:p@localhost/db?sslmode=disable&prepared_statement_cache_size=0"
    )

    assert dict(normalized.url.query) == {"prepared_statement_cache_size": "0"}


def test_percent_encoded_credentials_survive_normalization() -> None:
    normalized = normalize_database_url("postgresql://user:p%40ss%2Fw0rd@localhost/db")

    assert normalized.url.password == "p@ss/w0rd"


@pytest.mark.parametrize(
    "raw",
    [
        "mysql://u:topsecretpw@localhost/db",
        "postgresql+psycopg://u:topsecretpw@localhost/db",
        "postgresql://u:topsecretpw@localhost/db?sslmode=bogus",
    ],
)
def test_unsupported_urls_are_rejected_without_leaking_credentials(raw: str) -> None:
    with pytest.raises(ValueError, match=r"(scheme|sslmode)") as excinfo:
        normalize_database_url(raw)

    assert "topsecretpw" not in str(excinfo.value)


def test_migration_url_prefers_direct_database_url() -> None:
    environ = {"DIRECT_DATABASE_URL": NEON_DIRECT, "DATABASE_URL": COMPOSE_LOCAL}

    assert resolve_migration_database_url(environ) == NEON_DIRECT


def test_migration_url_falls_back_to_database_url_for_local_dev() -> None:
    assert resolve_migration_database_url({"DATABASE_URL": COMPOSE_LOCAL}) == COMPOSE_LOCAL
    assert (
        resolve_migration_database_url({"DIRECT_DATABASE_URL": "", "DATABASE_URL": COMPOSE_LOCAL})
        == COMPOSE_LOCAL
    )


def test_migration_url_missing_raises_actionable_error() -> None:
    with pytest.raises(RuntimeError, match="DIRECT_DATABASE_URL"):
        resolve_migration_database_url({})
