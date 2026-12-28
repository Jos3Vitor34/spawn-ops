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
    "COLLECTOR_SEARCH_URL",
    "COLLECTOR_OIDC_ENABLED",
    "COLLECTOR_SEARCH_TIMEOUT_SECONDS",
    "COMPARE_CACHE_TTL_SECONDS",
    "COMPARE_RATE_LIMIT_REQUESTS",
    "COMPARE_RATE_LIMIT_WINDOW_SECONDS",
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
    clean_env.setenv("OPERATOR_API_TOKEN", "t" * 32)

    with pytest.raises(ValidationError, match="K_SERVICE"):
        Settings()


def test_oidc_verification_enabled_on_cloud_run_is_accepted(
    clean_env: pytest.MonkeyPatch,
) -> None:
    clean_env.setenv("K_SERVICE", "analytics-py")
    clean_env.setenv("OPERATOR_API_TOKEN", "t" * 32)
    clean_env.setenv("PUBSUB_OIDC_VERIFY", "true")
    clean_env.setenv("PUBSUB_OIDC_AUDIENCE", "https://analytics.example.run.app")
    clean_env.setenv("PUBSUB_PUSH_SA_EMAIL", "push@proj.iam.gserviceaccount.com")

    assert Settings().pubsub_oidc_verify is True


def test_oidc_verification_may_be_disabled_outside_cloud_run(
    clean_env: pytest.MonkeyPatch,
) -> None:
    assert Settings().pubsub_oidc_verify is False


# --------------------------------------------------------------------------- Phase 2 (T003)


def test_phase2_comparison_defaults(clean_env: pytest.MonkeyPatch) -> None:
    settings = Settings()

    assert settings.collector_search_url is None
    assert settings.collector_oidc_enabled is True
    # 4s per-storefront search bound + ~5s collector-go cold start (Architect resolution).
    assert settings.collector_search_timeout_seconds == 9
    assert settings.compare_cache_ttl_seconds == 1200
    assert settings.compare_rate_limit_requests == 10
    assert settings.compare_rate_limit_window_seconds == 60


def test_phase2_comparison_settings_bind_from_environment(clean_env: pytest.MonkeyPatch) -> None:
    clean_env.setenv("COLLECTOR_SEARCH_URL", "http://127.0.0.1:8080")
    clean_env.setenv("COLLECTOR_OIDC_ENABLED", "false")
    clean_env.setenv("COLLECTOR_SEARCH_TIMEOUT_SECONDS", "8")
    clean_env.setenv("COMPARE_CACHE_TTL_SECONDS", "600")
    clean_env.setenv("COMPARE_RATE_LIMIT_REQUESTS", "20")
    clean_env.setenv("COMPARE_RATE_LIMIT_WINDOW_SECONDS", "120")

    settings = Settings()

    assert settings.collector_search_url == "http://127.0.0.1:8080"
    assert settings.collector_oidc_enabled is False
    assert settings.collector_search_timeout_seconds == 8
    assert settings.compare_cache_ttl_seconds == 600
    assert settings.compare_rate_limit_requests == 20
    assert settings.compare_rate_limit_window_seconds == 120


def test_collector_search_url_with_oidc_must_be_https(clean_env: pytest.MonkeyPatch) -> None:
    clean_env.setenv("COLLECTOR_SEARCH_URL", "https://collector-go-abc-uc.a.run.app")

    assert Settings().collector_search_url == "https://collector-go-abc-uc.a.run.app"

    # An OIDC ID token is a bearer credential: never send it over plaintext HTTP.
    clean_env.setenv("COLLECTOR_SEARCH_URL", "http://collector-go-abc-uc.a.run.app")
    with pytest.raises(ValidationError, match="COLLECTOR_SEARCH_URL"):
        Settings()


@pytest.mark.parametrize(
    "value",
    [
        "collector-go:8080",
        "ftp://collector.example",
        "https://",
        "https://user:pw@collector.example",
        "https://collector.example/path?q=1",
        "https://collector.example/#fragment",
        "https://collector.example:abc",
        "https://collector.example:99999",
    ],
)
def test_collector_search_url_rejects_malformed_values(
    clean_env: pytest.MonkeyPatch, value: str
) -> None:
    clean_env.setenv("COLLECTOR_OIDC_ENABLED", "false")
    clean_env.setenv("COLLECTOR_SEARCH_URL", value)

    with pytest.raises(ValidationError, match="COLLECTOR_SEARCH_URL"):
        Settings()


@pytest.mark.parametrize("k_service", ["analytics-py", ""])
def test_collector_oidc_cannot_be_disabled_on_cloud_run(
    clean_env: pytest.MonkeyPatch, k_service: str
) -> None:
    clean_env.setenv("K_SERVICE", k_service)
    clean_env.setenv("OPERATOR_API_TOKEN", "t" * 32)
    clean_env.setenv("PUBSUB_OIDC_VERIFY", "true")
    clean_env.setenv("PUBSUB_OIDC_AUDIENCE", "https://analytics.example.run.app")
    clean_env.setenv("PUBSUB_PUSH_SA_EMAIL", "push@proj.iam.gserviceaccount.com")
    clean_env.setenv("COLLECTOR_OIDC_ENABLED", "false")

    with pytest.raises(ValidationError, match="COLLECTOR_OIDC_ENABLED"):
        Settings()


@pytest.mark.parametrize(
    ("key", "value"),
    [
        ("COLLECTOR_SEARCH_TIMEOUT_SECONDS", "0"),
        ("COLLECTOR_SEARCH_TIMEOUT_SECONDS", "31"),
        ("COLLECTOR_SEARCH_TIMEOUT_SECONDS", "4.5"),
        ("COMPARE_CACHE_TTL_SECONDS", "59"),
        # Constitution v1.2.0 Principle I(3): short-TTL comparison caching (20 minutes).
        ("COMPARE_CACHE_TTL_SECONDS", "1201"),
        ("COMPARE_CACHE_TTL_SECONDS", "1200.5"),
        # R-004 operational bounds: requests 1..100, window 10..3600 seconds.
        ("COMPARE_RATE_LIMIT_REQUESTS", "0"),
        ("COMPARE_RATE_LIMIT_REQUESTS", "101"),
        ("COMPARE_RATE_LIMIT_REQUESTS", "10.5"),
        ("COMPARE_RATE_LIMIT_WINDOW_SECONDS", "0"),
        ("COMPARE_RATE_LIMIT_WINDOW_SECONDS", "9"),
        ("COMPARE_RATE_LIMIT_WINDOW_SECONDS", "3601"),
        ("COMPARE_RATE_LIMIT_WINDOW_SECONDS", "ten"),
    ],
)
def test_phase2_integer_settings_are_bounded(
    clean_env: pytest.MonkeyPatch, key: str, value: str
) -> None:
    clean_env.setenv(key, value)

    with pytest.raises(ValidationError):
        Settings()


def test_collector_search_url_trailing_slash_is_normalized(clean_env: pytest.MonkeyPatch) -> None:
    """The URL doubles as the OIDC audience: it must be the bare origin, without a slash."""
    clean_env.setenv("COLLECTOR_SEARCH_URL", "https://collector-go-abc-uc.a.run.app/")

    assert Settings().collector_search_url == "https://collector-go-abc-uc.a.run.app"


def test_compare_cache_ttl_accepts_the_constitution_cap(clean_env: pytest.MonkeyPatch) -> None:
    clean_env.setenv("COMPARE_CACHE_TTL_SECONDS", "1200")

    assert Settings().compare_cache_ttl_seconds == 1200


@pytest.mark.parametrize(
    ("requests", "window"),
    [("1", "10"), ("10", "10"), ("100", "100"), ("100", "3600"), ("60", "60")],
)
def test_compare_rate_limit_accepts_values_within_the_r004_bounds(
    clean_env: pytest.MonkeyPatch, requests: str, window: str
) -> None:
    clean_env.setenv("COMPARE_RATE_LIMIT_REQUESTS", requests)
    clean_env.setenv("COMPARE_RATE_LIMIT_WINDOW_SECONDS", window)

    settings = Settings()

    assert settings.compare_rate_limit_requests == int(requests)
    assert settings.compare_rate_limit_window_seconds == int(window)


@pytest.mark.parametrize(
    ("requests", "window", "field"),
    [
        # The cross-field rule holds in each case, so only the field bound itself can fail.
        ("101", "3600", "compare_rate_limit_requests"),
        ("1", "9", "compare_rate_limit_window_seconds"),
    ],
)
def test_compare_rate_limit_field_bounds_hold_on_their_own(
    clean_env: pytest.MonkeyPatch, requests: str, window: str, field: str
) -> None:
    clean_env.setenv("COMPARE_RATE_LIMIT_REQUESTS", requests)
    clean_env.setenv("COMPARE_RATE_LIMIT_WINDOW_SECONDS", window)

    with pytest.raises(ValidationError, match=field):
        Settings()


@pytest.mark.parametrize(("requests", "window"), [("11", "10"), ("61", "60"), ("100", "99")])
def test_compare_rate_limit_cannot_exceed_one_request_per_second_on_average(
    clean_env: pytest.MonkeyPatch, requests: str, window: str
) -> None:
    """R-004: requests <= window caps a caller at <= 1 req/s, so the limit cannot be disabled."""
    clean_env.setenv("COMPARE_RATE_LIMIT_REQUESTS", requests)
    clean_env.setenv("COMPARE_RATE_LIMIT_WINDOW_SECONDS", window)

    with pytest.raises(ValidationError, match="COMPARE_RATE_LIMIT_REQUESTS"):
        Settings()


# --------------------------------------------------------------------------- operator token


def _cloud_run_env(clean_env: pytest.MonkeyPatch, *, token: str, k_service: str) -> None:
    clean_env.setenv("K_SERVICE", k_service)
    clean_env.setenv("PUBSUB_OIDC_VERIFY", "true")
    clean_env.setenv("PUBSUB_OIDC_AUDIENCE", "https://analytics.example.run.app")
    clean_env.setenv("PUBSUB_PUSH_SA_EMAIL", "push@proj.iam.gserviceaccount.com")
    clean_env.setenv("OPERATOR_API_TOKEN", token)


@pytest.mark.parametrize("k_service", ["analytics-py", ""])
def test_short_operator_token_is_rejected_on_cloud_run(
    clean_env: pytest.MonkeyPatch, k_service: str
) -> None:
    """The token is the only guard of the public write endpoints, so it must not be guessable."""
    _cloud_run_env(clean_env, token="t" * 31, k_service=k_service)

    with pytest.raises(ValidationError, match="OPERATOR_API_TOKEN"):
        Settings()


def test_operator_token_of_32_characters_is_accepted_on_cloud_run(
    clean_env: pytest.MonkeyPatch,
) -> None:
    _cloud_run_env(clean_env, token="t" * 32, k_service="analytics-py")

    assert Settings().operator_api_token.get_secret_value() == "t" * 32


@pytest.mark.parametrize("token", ["t" * 64 + "\r", "t" * 64 + "\n", " " + "t" * 64])
def test_operator_token_with_surrounding_whitespace_is_rejected_on_cloud_run(
    clean_env: pytest.MonkeyPatch, token: str
) -> None:
    """No HTTP header can carry it, so every operator request would fail with a 401."""
    _cloud_run_env(clean_env, token=token, k_service="analytics-py")

    with pytest.raises(ValidationError, match="OPERATOR_API_TOKEN"):
        Settings()


def test_rejected_settings_never_show_secrets(clean_env: pytest.MonkeyPatch) -> None:
    """Pydantic errors quote the raw input by default, and a failed startup logs the error."""
    clean_env.setenv("DATABASE_URL", "pg://DbSecretPw")
    _cloud_run_env(clean_env, token="ShortSecretToken", k_service="analytics-py")
    clean_env.setenv("PUBSUB_OIDC_VERIFY", "false")

    with pytest.raises(ValidationError) as excinfo:
        Settings()

    assert "input_value" not in str(excinfo.value)
    assert "pg://" not in str(excinfo.value)
