"""Runtime configuration bound from environment variables (Secret Manager on Cloud Run)."""

from __future__ import annotations

from functools import lru_cache
from typing import Self

from pydantic import Field, SecretStr, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    """analytics-py settings.

    ``DATABASE_URL`` is the Neon ``-pooler`` URL used at runtime; ``DIRECT_DATABASE_URL`` is
    the direct (non-pooled) URL used only by Alembic migrations. Both embed credentials, so
    they are ``SecretStr`` and never rendered by ``repr`` / ``model_dump``.
    """

    model_config = SettingsConfigDict(case_sensitive=False, extra="ignore", frozen=True)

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

    @property
    def migration_database_url(self) -> str:
        """URL used by Alembic: the direct URL, falling back to ``DATABASE_URL`` locally."""
        url = self.direct_database_url or self.database_url
        return url.get_secret_value()


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    """Return the process-wide settings instance (read once from the environment)."""
    return Settings()
