"""Atomic post-commit export of ``active-listings.json`` for collector-go (R-001).

The manifest is rebuilt from the latest *committed* catalog in a fresh session, after the
catalog transaction has committed. Exports hold a PostgreSQL transaction-level advisory lock
while reading and writing, so concurrent exports (across requests and Cloud Run instances) run
one at a time and the last writer always publishes the newest committed state: an older
snapshot can never overwrite a newer one.

Writers replace the whole object atomically: GCS single-request uploads replace the object in
one step; the local fallback writes a temporary file and ``os.replace``-s it into place.
"""

from __future__ import annotations

import asyncio
import os
import tempfile
from collections.abc import Callable
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Final, Protocol

from sqlalchemy import select, text
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from spawnops_analytics.core.config import Settings
from spawnops_analytics.core.logging import get_logger
from spawnops_analytics.db.models import StorefrontListing
from spawnops_analytics.schemas.events import ActiveListingsManifest, ManifestListing

__all__ = [
    "MANIFEST_EXPORT_LOCK_ID",
    "GcsManifestWriter",
    "LocalFileManifestWriter",
    "ManifestWriter",
    "build_active_listings_manifest",
    "build_manifest_writer",
    "export_active_listings",
]

# Arbitrary application-wide key for pg_advisory_xact_lock (fits in a signed BIGINT).
MANIFEST_EXPORT_LOCK_ID: Final = 0x5350_4F50_4D41_4E00
MANIFEST_CONTENT_TYPE: Final = "application/json"
MANIFEST_CACHE_CONTROL: Final = "no-store"

Clock = Callable[[], datetime]
logger = get_logger(__name__)


def _utc_now() -> datetime:
    return datetime.now(UTC)


class ManifestWriter(Protocol):
    """Destination that atomically replaces the manifest with ``payload``."""

    def write(self, payload: bytes) -> None: ...


class LocalFileManifestWriter:
    """Local development / test fallback (``CATALOG_MANIFEST_LOCAL_PATH``)."""

    def __init__(self, path: Path) -> None:
        self.path = path

    def write(self, payload: bytes) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        fd, tmp_name = tempfile.mkstemp(
            dir=self.path.parent, prefix=f".{self.path.name}.", suffix=".tmp"
        )
        try:
            with os.fdopen(fd, "wb") as tmp:
                tmp.write(payload)
                tmp.flush()
                os.fsync(tmp.fileno())
            os.replace(tmp_name, self.path)
        except BaseException:
            Path(tmp_name).unlink(missing_ok=True)
            raise


class GcsManifestWriter:
    """Uploads the manifest to Cloud Storage as ``application/json`` with ``no-store``."""

    def __init__(self, bucket_name: str, object_name: str, client: Any | None = None) -> None:
        self.bucket_name = bucket_name
        self.object_name = object_name
        self._client = client

    def _get_client(self) -> Any:
        if self._client is None:
            # Imported lazily: building a client triggers an ADC credential lookup.
            from google.cloud import storage  # type: ignore[import-untyped]  # noqa: PLC0415

            self._client = storage.Client()
        return self._client

    def write(self, payload: bytes) -> None:
        blob = self._get_client().bucket(self.bucket_name).blob(self.object_name)
        blob.cache_control = MANIFEST_CACHE_CONTROL
        blob.upload_from_string(payload, content_type=MANIFEST_CONTENT_TYPE)


def build_manifest_writer(
    settings: Settings, *, storage_client: Any | None = None
) -> ManifestWriter | None:
    """GCS when ``CATALOG_MANIFEST_BUCKET`` is set, else the local file fallback, else none."""
    if settings.catalog_manifest_bucket:
        return GcsManifestWriter(
            settings.catalog_manifest_bucket,
            settings.catalog_manifest_object,
            client=storage_client,
        )
    if settings.catalog_manifest_local_path:
        return LocalFileManifestWriter(Path(settings.catalog_manifest_local_path))
    return None


async def build_active_listings_manifest(
    session: AsyncSession, *, now: Clock = _utc_now
) -> ActiveListingsManifest:
    """Build the manifest from ``storefront_listings`` rows with ``status = 'active'``."""
    rows = (
        await session.execute(
            select(
                StorefrontListing.id,
                StorefrontListing.storefront,
                StorefrontListing.external_id,
                StorefrontListing.currency,
                StorefrontListing.store_url,
            )
            .where(StorefrontListing.status == "active")
            .order_by(
                StorefrontListing.storefront,
                StorefrontListing.external_id,
                StorefrontListing.currency,
            )
        )
    ).all()
    return ActiveListingsManifest(
        schema_version="1.0",
        generated_at=now(),
        listings=[
            ManifestListing(
                listing_id=row.id,
                storefront=row.storefront,
                external_id=row.external_id,
                currency=row.currency,
                store_url=row.store_url,
            )
            for row in rows
        ],
    )


async def export_active_listings(
    session_factory: async_sessionmaker[AsyncSession],
    writer: ManifestWriter,
    *,
    now: Clock = _utc_now,
) -> ActiveListingsManifest:
    """Serialize the latest committed active catalog and write it atomically."""
    async with session_factory() as session, session.begin():
        await session.execute(
            text("SELECT pg_advisory_xact_lock(:key)"), {"key": MANIFEST_EXPORT_LOCK_ID}
        )
        manifest = await build_active_listings_manifest(session, now=now)
        payload = manifest.model_dump_json().encode()
        await asyncio.to_thread(writer.write, payload)
    logger.info("catalog_manifest_exported", listing_count=len(manifest.listings))
    return manifest
