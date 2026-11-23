"""Normalization of standard PostgreSQL / Neon connection strings for SQLAlchemy + asyncpg.

Neon hands out libpq-style URLs such as
``postgresql://user:pw@ep-x.aws.neon.tech/db?sslmode=require&channel_binding=require``.
asyncpg rejects the libpq-only ``sslmode`` / ``channel_binding`` query parameters, so they are
stripped from the URL and ``sslmode`` is translated into asyncpg's ``ssl`` connect argument.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field
from typing import Any

from sqlalchemy.engine import URL, make_url
from sqlalchemy.exc import ArgumentError

ASYNCPG_DRIVERNAME = "postgresql+asyncpg"
_ACCEPTED_DRIVERNAMES = frozenset(
    {"postgres", "postgresql", "postgresql+psycopg2", ASYNCPG_DRIVERNAME}
)
_LIBPQ_ONLY_PARAMS = ("sslmode", "channel_binding")
_SSL_REQUIRED_MODES = frozenset({"require", "verify-ca", "verify-full"})
_SSL_OPPORTUNISTIC_MODES = frozenset({"allow", "prefer"})
_NEON_HOST_SUFFIX = ".neon.tech"


@dataclass(frozen=True, slots=True)
class NormalizedDatabaseURL:
    """An asyncpg-ready SQLAlchemy URL plus the ``connect_args`` it requires."""

    url: URL
    connect_args: dict[str, Any] = field(default_factory=dict)


def _ssl_connect_arg(sslmode: str | None, host: str | None) -> bool | str | None:
    if sslmode is None:
        # Neon only accepts TLS connections; local hosts keep asyncpg defaults.
        if host is not None and host.lower().endswith(_NEON_HOST_SUFFIX):
            return True
        return None
    mode = sslmode.lower()
    if mode == "disable":
        return False
    if mode in _SSL_REQUIRED_MODES:
        return True
    if mode in _SSL_OPPORTUNISTIC_MODES:
        return mode
    msg = f"Unsupported sslmode {sslmode!r} in database URL"
    raise ValueError(msg)


def normalize_database_url(raw_url: str) -> NormalizedDatabaseURL:
    """Rewrite ``raw_url`` to ``postgresql+asyncpg://`` and derive asyncpg SSL settings.

    Raises:
        ValueError: if the URL cannot be parsed, uses an unsupported scheme, or carries an
            unknown ``sslmode``. Error messages never include the URL (it holds credentials).
    """
    try:
        url = make_url(raw_url)
    except ArgumentError:
        msg = "Database URL could not be parsed (expected postgresql://...)"
        raise ValueError(msg) from None

    if url.drivername not in _ACCEPTED_DRIVERNAMES:
        msg = f"Unsupported database URL scheme {url.drivername!r} (expected PostgreSQL)"
        raise ValueError(msg)

    raw_sslmode = url.query.get("sslmode")
    sslmode = raw_sslmode[-1] if isinstance(raw_sslmode, tuple) else raw_sslmode
    ssl = _ssl_connect_arg(sslmode, url.host)

    normalized = url.set(drivername=ASYNCPG_DRIVERNAME).difference_update_query(_LIBPQ_ONLY_PARAMS)
    connect_args: dict[str, Any] = {} if ssl is None else {"ssl": ssl}
    return NormalizedDatabaseURL(url=normalized, connect_args=connect_args)


def resolve_migration_database_url(environ: Mapping[str, str]) -> str:
    """Return the URL Alembic must use: ``DIRECT_DATABASE_URL``, else ``DATABASE_URL``.

    In production ``DIRECT_DATABASE_URL`` is populated from the ``NEON_DIRECT_DATABASE_URL``
    Secret Manager secret (Neon's non-pooled endpoint); locally both point at Docker Compose.
    """
    for key in ("DIRECT_DATABASE_URL", "DATABASE_URL"):
        value = environ.get(key, "").strip()
        if value:
            return value
    msg = "Set DIRECT_DATABASE_URL (or DATABASE_URL for local development) to run migrations"
    raise RuntimeError(msg)
