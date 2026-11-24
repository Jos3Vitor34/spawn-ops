"""Unit tests for the Pydantic Settings configuration (T008)."""

from __future__ import annotations

import pytest
from pydantic import ValidationError

from spawnops_analytics.core.config import Settings

_ENV_KEYS = (
    "DATABASE_URL",
    "DIRECT_DATABASE_URL",
    "OPERATOR_API_TOKEN",
    "CATALOG_MANIFEST_BUCKET",
    "CATALOG_MANIFEST_OBJECT",
    "CATALOG_MANIFEST_LOCAL_PATH",
    "PUBSUB_OIDC_VERIFY",
    "PUBSUB_OIDC_AUDIENCE",
    "PUBSUB_PUSH_SA_EMAIL",
    "MAJOR_DISCOUNT_THRESHOLD",
    "K_SERVICE",
)


@pytest.fixture
def clean_env(monkeypatch: pytest.MonkeyPatch) -> pytest.MonkeyPatch:
    for key in _ENV_KEYS:
        monkeypatch.delenv(key, raising=False)
    monkeypatch.setenv("DATABASE_URL", "postgresql+asyncpg://u:p@localhost:5432/db")
    monkeypatch.setenv("OPERATOR_API_TOKEN", "unit-test-operator-token")
    monkeypatch.setenv("PUBSUB_OIDC_VERIFY", "false")
    return monkeypatch


def test_binds_all_environment_variables(clean_env: pytest.MonkeyPatch) -> None:
    clean_env.setenv("DIRECT_DATABASE_URL", "postgresql://u:p@direct.example/db")
    clean_env.setenv("CATALOG_MANIFEST_BUCKET", "spawnops-catalog")
    clean_env.setenv("CATALOG_MANIFEST_OBJECT", "manifests/active-listings.json")
    clean_env.setenv("CATALOG_MANIFEST_LOCAL_PATH", "../../.local/active-listings.json")
    clean_env.setenv("PUBSUB_OIDC_VERIFY", "true")
    clean_env.setenv("PUBSUB_OIDC_AUDIENCE", "https://analytics.example.run.app")
    clean_env.setenv("PUBSUB_PUSH_SA_EMAIL", "push@proj.iam.gserviceaccount.com")
    clean_env.setenv("MAJOR_DISCOUNT_THRESHOLD", "65")

    settings = Settings()

    assert settings.database_url.get_secret_value() == "postgresql+asyncpg://u:p@localhost:5432/db"
    assert settings.direct_database_url is not None
    assert settings.direct_database_url.get_secret_value() == "postgresql://u:p@direct.example/db"
    assert settings.operator_api_token.get_secret_value() == "unit-test-operator-token"
    assert settings.catalog_manifest_bucket == "spawnops-catalog"
    assert settings.catalog_manifest_object == "manifests/active-listings.json"
    assert settings.catalog_manifest_local_path == "../../.local/active-listings.json"
    assert settings.pubsub_oidc_verify is True
    assert settings.pubsub_oidc_audience == "https://analytics.example.run.app"
    assert settings.pubsub_push_sa_email == "push@proj.iam.gserviceaccount.com"
    assert settings.major_discount_threshold == 65


def test_defaults(clean_env: pytest.MonkeyPatch) -> None:
    settings = Settings()

    assert settings.major_discount_threshold == 50
    assert settings.direct_database_url is None
    assert settings.catalog_manifest_bucket is None
    assert settings.catalog_manifest_object == "active-listings.json"
    assert settings.catalog_manifest_local_path is None


def test_migration_url_falls_back_to_database_url(clean_env: pytest.MonkeyPatch) -> None:
    assert Settings().migration_database_url == "postgresql+asyncpg://u:p@localhost:5432/db"
    clean_env.setenv("DIRECT_DATABASE_URL", "postgresql://u:p@direct.example/db")
    assert Settings().migration_database_url == "postgresql://u:p@direct.example/db"


def test_oidc_verification_is_enabled_by_default_and_fails_closed(
    clean_env: pytest.MonkeyPatch,
) -> None:
    clean_env.delenv("PUBSUB_OIDC_VERIFY")
    with pytest.raises(ValidationError, match="PUBSUB_OIDC_AUDIENCE"):
        Settings()


def test_operator_token_is_required_and_masked(clean_env: pytest.MonkeyPatch) -> None:
    assert "unit-test-operator-token" not in repr(Settings())
    clean_env.delenv("OPERATOR_API_TOKEN")
    with pytest.raises(ValidationError):
        Settings()


def test_database_url_is_required(clean_env: pytest.MonkeyPatch) -> None:
    clean_env.delenv("DATABASE_URL")
    with pytest.raises(ValidationError):
        Settings()


@pytest.mark.parametrize("value", ["0", "101", "49.5"])
def test_major_discount_threshold_bounds(clean_env: pytest.MonkeyPatch, value: str) -> None:
    clean_env.setenv("MAJOR_DISCOUNT_THRESHOLD", value)
    with pytest.raises(ValidationError):
        Settings()


def test_database_urls_are_masked_in_repr(clean_env: pytest.MonkeyPatch) -> None:
    clean_env.setenv("DATABASE_URL", "postgresql://u:PooledSecretPw@pooler.example/db")
    clean_env.setenv("DIRECT_DATABASE_URL", "postgresql://u:DirectSecretPw@direct.example/db")
    settings = Settings()

    rendered = repr(settings) + str(settings) + settings.model_dump_json()
    assert "PooledSecretPw" not in rendered
    assert "DirectSecretPw" not in rendered
    assert settings.database_url.get_secret_value().endswith("@pooler.example/db")


# --------------------------------------------------------------------------- Cloud Run guard (T064)


@pytest.mark.parametrize("k_service", ["analytics-py", ""])
def test_oidc_verification_cannot_be_disabled_on_cloud_run(
    clean_env: pytest.MonkeyPatch, k_service: str
) -> None:
    clean_env.setenv("K_SERVICE", k_service)

    with pytest.raises(ValidationError, match="K_SERVICE"):
        Settings()


def test_oidc_verification_enabled_on_cloud_run_is_accepted(
    clean_env: pytest.MonkeyPatch,
) -> None:
    clean_env.setenv("K_SERVICE", "analytics-py")
    clean_env.setenv("PUBSUB_OIDC_VERIFY", "true")
    clean_env.setenv("PUBSUB_OIDC_AUDIENCE", "https://analytics.example.run.app")
    clean_env.setenv("PUBSUB_PUSH_SA_EMAIL", "push@proj.iam.gserviceaccount.com")

    assert Settings().pubsub_oidc_verify is True


def test_oidc_verification_may_be_disabled_outside_cloud_run(
    clean_env: pytest.MonkeyPatch,
) -> None:
    assert Settings().pubsub_oidc_verify is False
