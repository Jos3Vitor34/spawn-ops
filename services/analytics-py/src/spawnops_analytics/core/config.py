"""Runtime configuration bound from environment variables (Secret Manager on Cloud Run)."""

from __future__ import annotations

from functools import lru_cache
from typing import Final, Self
from urllib.parse import urlsplit

from pydantic import Field, SecretStr, field_validator, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

MIN_OPERATOR_TOKEN_LENGTH: Final = 32


class Settings(BaseSettings):
    """analytics-py settings.

    ``DATABASE_URL`` is the Neon ``-pooler`` URL used at runtime; ``DIRECT_DATABASE_URL`` is
    the direct (non-pooled) URL used only by Alembic migrations. Both embed credentials, so
    they are ``SecretStr`` and never rendered by ``repr`` / ``model_dump``.
    """

    # Validation errors quote the raw input by default, which holds the secrets.
    model_config = SettingsConfigDict(
        case_sensitive=False, extra="ignore", frozen=True, hide_input_in_errors=True
    )

    database_url: SecretStr = Field(min_length=1)
    direct_database_url: SecretStr | None = None
    operator_api_token: SecretStr = Field(min_length=1)
    catalog_manifest_bucket: str | None = None
    catalog_manifest_object: str = "active-listings.json"
    catalog_manifest_local_path: str | None = None
    pubsub_oidc_verify: bool = True
    pubsub_oidc_audience: str | None = None
    pubsub_push_sa_email: str | None = None
    major_discount_threshold: int = Field(default=50, ge=1, le=100, strict=False)
    # Phase 2 on-demand comparison (Constitution v1.2.0 Principle I bounded search exception).
    # ``COLLECTOR_SEARCH_URL`` is the collector-go base URL (also the OIDC audience); when unset,
    # live comparison searches are unavailable.
    collector_search_url: str | None = None
    collector_oidc_enabled: bool = True
    # Must exceed the 4s per-storefront search bound plus a collector-go cold start, or a cold
    # miss returns 502 instead of a partial result.
    collector_search_timeout_seconds: int = Field(default=9, ge=1, le=30, strict=False)
    # Constitution v1.2.0 Principle I(3) bounds comparison caching to a 20-minute TTL.
    compare_cache_ttl_seconds: int = Field(default=1200, ge=60, le=1200, strict=False)
    # R-004 operational bounds, mirrored in Terraform: requests 1..100, window 10..3600 seconds,
    # and requests <= window (see ``_cap_compare_rate_limit_at_one_request_per_second``).
    compare_rate_limit_requests: int = Field(default=10, ge=1, le=100, strict=False)
    compare_rate_limit_window_seconds: int = Field(default=60, ge=10, le=3600, strict=False)
    # Injected by Cloud Run into every container; its presence (even empty) means production.
    k_service: str | None = None

    @model_validator(mode="after")
    def _forbid_unverified_push_on_cloud_run(self) -> Self:
        """Fail closed: never accept unauthenticated Pub/Sub pushes on Cloud Run."""
        if not self.pubsub_oidc_verify and self.k_service is not None:
            msg = "PUBSUB_OIDC_VERIFY=false is forbidden on Cloud Run (K_SERVICE is set)"
            raise ValueError(msg)
        return self

    @model_validator(mode="after")
    def _cap_compare_rate_limit_at_one_request_per_second(self) -> Self:
        """R-004: a caller averages at most 1 req/s, so the limit cannot be disabled by config."""
        if self.compare_rate_limit_requests > self.compare_rate_limit_window_seconds:
            msg = "COMPARE_RATE_LIMIT_REQUESTS must not exceed COMPARE_RATE_LIMIT_WINDOW_SECONDS"
            raise ValueError(msg)
        return self

    @field_validator("collector_search_url")
    @classmethod
    def _strip_trailing_slash(cls, value: str | None) -> str | None:
        """The URL doubles as the OIDC audience, which must be the bare origin."""
        return value.rstrip("/") if value is not None else None

    @model_validator(mode="after")
    def _forbid_unauthenticated_collector_calls_on_cloud_run(self) -> Self:
        """Fail closed: collector-go search calls on Cloud Run always carry an OIDC ID token."""
        if not self.collector_oidc_enabled and self.k_service is not None:
            msg = "COLLECTOR_OIDC_ENABLED=false is forbidden on Cloud Run (K_SERVICE is set)"
            raise ValueError(msg)
        return self

    @model_validator(mode="after")
    def _validate_collector_search_url(self) -> Self:
        """Accept only a bare http(s) origin; OIDC ID tokens are sent over HTTPS only."""
        if self.collector_search_url is None:
            return self
        parts = urlsplit(self.collector_search_url)
        try:
            # ``urlsplit`` parses the port lazily; reading it rejects non-numeric/out-of-range.
            _ = parts.port
        except ValueError:
            msg = "COLLECTOR_SEARCH_URL has an invalid port"
            raise ValueError(msg) from None
        if (
            parts.scheme not in {"http", "https"}
            or not parts.hostname
            or parts.username is not None
            or parts.password is not None
            or parts.path not in {"", "/"}
            or parts.query
            or parts.fragment
        ):
            msg = "COLLECTOR_SEARCH_URL must be a bare http(s) origin (no credentials/path/query)"
            raise ValueError(msg)
        if self.collector_oidc_enabled and parts.scheme != "https":
            msg = "COLLECTOR_SEARCH_URL must use https when COLLECTOR_OIDC_ENABLED=true"
            raise ValueError(msg)
        return self

    @model_validator(mode="after")
    def _require_oidc_settings_when_verifying(self) -> Self:
        if self.pubsub_oidc_verify:
            missing = [
                name.upper()
                for name in ("pubsub_oidc_audience", "pubsub_push_sa_email")
                if not getattr(self, name)
            ]
            if missing:
                msg = f"PUBSUB_OIDC_VERIFY=true requires {', '.join(missing)}"
                raise ValueError(msg)
        return self

    @model_validator(mode="after")
    def _require_strong_operator_token_on_cloud_run(self) -> Self:
        """Fail closed: the token alone guards the public write endpoints.

        A stray CR or LF stored with the secret would make every operator request fail with 401.
        """
        if self.k_service is None:
            return self
        token = self.operator_api_token.get_secret_value()
        if len(token) < MIN_OPERATOR_TOKEN_LENGTH:
            msg = f"OPERATOR_API_TOKEN needs {MIN_OPERATOR_TOKEN_LENGTH}+ characters on Cloud Run"
            raise ValueError(msg)
        if token != token.strip():
            msg = "OPERATOR_API_TOKEN must not start or end with whitespace"
            raise ValueError(msg)
        return self

    @property
    def migration_database_url(self) -> str:
        """URL used by Alembic: the direct URL, falling back to ``DATABASE_URL`` locally."""
        url = self.direct_database_url or self.database_url
        return url.get_secret_value()


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    """Return the process-wide settings instance (read once from the environment)."""
    return Settings()
