"""Tests for the atomic post-commit catalog manifest exporter (T023, R-001).

Writer tests are pure unit tests; manifest-building and export tests use the real PostgreSQL 16
harness because "latest committed state" and export serialization are database properties.
"""

from __future__ import annotations

import asyncio
import json
import os
import uuid
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, async_sessionmaker

from spawnops_analytics.core.config import Settings
from spawnops_analytics.db.models import StorefrontListing, TrackedGame
from spawnops_analytics.schemas.events import ActiveListingsManifest
from spawnops_analytics.services.manifest_exporter import (
    MANIFEST_EXPORT_LOCK_ID,
    GcsManifestWriter,
    LocalFileManifestWriter,
    build_active_listings_manifest,
    build_manifest_writer,
    export_active_listings,
)

CONTRACTS = Path(__file__).resolve().parents[4] / "specs" / "001-game-price-radar" / "contracts"
MANIFEST_SCHEMA = json.loads((CONTRACTS / "catalog-manifest.schema.json").read_text("utf-8"))
FIXED_NOW = datetime(2026, 11, 24, 12, 0, tzinfo=UTC)
Factory = async_sessionmaker[AsyncSession]


class MemoryWriter:
    def __init__(self) -> None:
        self.payloads: list[bytes] = []

    def write(self, payload: bytes) -> None:
        self.payloads.append(payload)

    def last_json(self) -> dict[str, Any]:
        result: dict[str, Any] = json.loads(self.payloads[-1])
        return result


async def _add_listing(
    factory: Factory, *, external_id: str, status: str = "active", currency: str = "BRL"
) -> uuid.UUID:
    async with factory() as session, session.begin():
        game = TrackedGame(title=f"Game {external_id}")
        session.add(game)
        await session.flush()
        listing = StorefrontListing(
            game_id=game.id,
            storefront="steam",
            external_id=external_id,
            store_url=f"https://store.steampowered.com/app/{external_id}/",
            currency=currency,
            status=status,
        )
        session.add(listing)
        await session.flush()
        return listing.id


# --------------------------------------------------------------------------- manifest content


@pytest.mark.integration
async def test_manifest_contains_only_active_listings_and_matches_contract(
    clean_db: AsyncEngine, session_factory: Factory
) -> None:
    active_brl = await _add_listing(session_factory, external_id="100")
    active_usd = await _add_listing(session_factory, external_id="100", currency="USD")
    await _add_listing(session_factory, external_id="200", status="paused")
    writer = MemoryWriter()

    manifest = await export_active_listings(session_factory, writer, now=lambda: FIXED_NOW)

    document = writer.last_json()
    assert set(document) == set(MANIFEST_SCHEMA["required"])
    assert document["schema_version"] == "1.0"
    assert document["generated_at"] == "2026-11-24T12:00:00Z"
    item_schema = MANIFEST_SCHEMA["properties"]["listings"]["items"]
    for item in document["listings"]:
        assert set(item) == set(item_schema["required"])
    assert {item["listing_id"] for item in document["listings"]} == {
        str(active_brl),
        str(active_usd),
    }
    assert {item["currency"] for item in document["listings"]} == {"BRL", "USD"}
    # Round-trips through the strict contract model shared with collector-go.
    assert ActiveListingsManifest.model_validate_json(writer.payloads[-1]) == manifest


@pytest.mark.integration
async def test_empty_catalog_exports_empty_listing_array(
    clean_db: AsyncEngine, session_factory: Factory
) -> None:
    async with session_factory() as session:
        manifest = await build_active_listings_manifest(session, now=lambda: FIXED_NOW)
    assert manifest.listings == []


@pytest.mark.integration
async def test_export_reads_committed_state_in_a_fresh_session(
    clean_db: AsyncEngine, session_factory: Factory
) -> None:
    committed = await _add_listing(session_factory, external_id="100")
    writer = MemoryWriter()

    async with session_factory() as pending, pending.begin():
        game = TrackedGame(title="Uncommitted")
        pending.add(game)
        await pending.flush()
        pending.add(
            StorefrontListing(
                game_id=game.id,
                storefront="gog",
                external_id="999",
                store_url="https://www.gog.com/game/999",
                currency="USD",
            )
        )
        await pending.flush()
        await export_active_listings(session_factory, writer)
        await pending.rollback()

    assert [item["listing_id"] for item in writer.last_json()["listings"]] == [str(committed)]


@pytest.mark.integration
async def test_concurrent_exports_are_serialized_so_the_latest_state_wins(
    clean_db: AsyncEngine, session_factory: Factory
) -> None:
    first = await _add_listing(session_factory, external_id="100")
    writer = MemoryWriter()

    async with session_factory() as holder:
        await holder.begin()
        await holder.execute(
            text("SELECT pg_advisory_xact_lock(:key)"), {"key": MANIFEST_EXPORT_LOCK_ID}
        )
        export_task = asyncio.create_task(export_active_listings(session_factory, writer))
        await asyncio.sleep(0.5)
        assert not export_task.done(), "export must wait on the manifest advisory lock"

        second = await _add_listing(session_factory, external_id="200")
        await holder.commit()

    await asyncio.wait_for(export_task, timeout=10)
    exported = {item["listing_id"] for item in writer.last_json()["listings"]}
    assert exported == {str(first), str(second)}


# --------------------------------------------------------------------------- local writer


def test_local_writer_writes_atomically_and_creates_parent_dirs(tmp_path: Path) -> None:
    target = tmp_path / "nested" / "active-listings.json"
    writer = LocalFileManifestWriter(target)

    writer.write(b'{"v": 1}')
    writer.write(b'{"v": 2}')

    assert target.read_bytes() == b'{"v": 2}'
    assert sorted(p.name for p in target.parent.iterdir()) == ["active-listings.json"]


def test_local_writer_keeps_previous_manifest_when_replace_fails(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    target = tmp_path / "active-listings.json"
    writer = LocalFileManifestWriter(target)
    writer.write(b'{"v": 1}')

    def failing_replace(_src: Any, _dst: Any) -> None:
        msg = "disk full"
        raise OSError(msg)

    monkeypatch.setattr(os, "replace", failing_replace)
    with pytest.raises(OSError, match="disk full"):
        writer.write(b'{"v": 2}')

    monkeypatch.undo()
    assert target.read_bytes() == b'{"v": 1}'
    assert sorted(p.name for p in tmp_path.iterdir()) == ["active-listings.json"]


# --------------------------------------------------------------------------- gcs writer


class FakeBlob:
    def __init__(self, name: str) -> None:
        self.name = name
        self.cache_control: str | None = None
        self.uploads: list[tuple[bytes, str]] = []

    def upload_from_string(self, data: bytes, content_type: str) -> None:
        self.uploads.append((data, content_type))


class FakeBucket:
    def __init__(self, name: str) -> None:
        self.name = name
        self.blobs: dict[str, FakeBlob] = {}

    def blob(self, name: str) -> FakeBlob:
        return self.blobs.setdefault(name, FakeBlob(name))


class FakeStorageClient:
    def __init__(self) -> None:
        self.buckets: dict[str, FakeBucket] = {}

    def bucket(self, name: str) -> FakeBucket:
        return self.buckets.setdefault(name, FakeBucket(name))


def test_gcs_writer_uploads_json_with_no_store_cache_control() -> None:
    client = FakeStorageClient()
    writer = GcsManifestWriter("spawnops-catalog", "active-listings.json", client=client)

    writer.write(b'{"v": 1}')

    blob = client.buckets["spawnops-catalog"].blobs["active-listings.json"]
    assert blob.cache_control == "no-store"
    assert blob.uploads == [(b'{"v": 1}', "application/json")]


# --------------------------------------------------------------------------- writer selection


def _settings(**overrides: Any) -> Settings:
    values: dict[str, Any] = {
        "database_url": "postgresql+asyncpg://u:p@127.0.0.1:5432/spawnops_test",
        "operator_api_token": "token",
        "pubsub_oidc_verify": False,
        "catalog_manifest_bucket": None,
        "catalog_manifest_local_path": None,
        **overrides,
    }
    return Settings(**values)


def test_gcs_writer_selected_when_bucket_configured(tmp_path: Path) -> None:
    writer = build_manifest_writer(
        _settings(
            catalog_manifest_bucket="spawnops-catalog",
            catalog_manifest_object="catalog/active-listings.json",
            catalog_manifest_local_path=str(tmp_path / "m.json"),
        ),
        storage_client=FakeStorageClient(),
    )
    assert isinstance(writer, GcsManifestWriter)
    assert (writer.bucket_name, writer.object_name) == (
        "spawnops-catalog",
        "catalog/active-listings.json",
    )


def test_local_writer_is_the_fallback(tmp_path: Path) -> None:
    writer = build_manifest_writer(_settings(catalog_manifest_local_path=str(tmp_path / "m.json")))
    assert isinstance(writer, LocalFileManifestWriter)
    assert writer.path == tmp_path / "m.json"


def test_no_writer_when_nothing_configured() -> None:
    assert build_manifest_writer(_settings()) is None
