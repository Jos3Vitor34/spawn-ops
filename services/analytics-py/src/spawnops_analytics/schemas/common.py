"""Shared strict Pydantic v2 types: integer cents, ISO 4217 currency, and contract enums.

Non-monetary fields validate in lax mode (so JSON strings parse into ``UUID`` and ``datetime``
in both JSON and Python validation), while every monetary field is a ``StrictInt``: floats
(even ``12495.0``), numeric strings and booleans are rejected.
"""

from __future__ import annotations

from datetime import datetime
from typing import Annotated, Any, Literal

from pydantic import (
    AfterValidator,
    AnyUrl,
    AwareDatetime,
    BaseModel,
    BeforeValidator,
    ConfigDict,
    Field,
    StrictInt,
    StringConstraints,
    TypeAdapter,
)

# PostgreSQL INTEGER (data-model.md): larger values must fail validation (422 / DLQ), not the
# database insert (which would surface as a retryable 5xx).
PG_INTEGER_MAX = 2_147_483_647

Cents = Annotated[
    StrictInt,
    Field(ge=0, le=PG_INTEGER_MAX, description="Integer minor currency units (cents)."),
]
DiscountPercent = Annotated[StrictInt, Field(ge=0, le=100)]
CurrencyCode = Annotated[
    str,
    StringConstraints(strict=True, pattern=r"^[A-Z]{3}$"),
    Field(description="ISO 4217 3-letter currency code.", examples=["BRL", "USD"]),
]


def reject_nul(value: str) -> str:
    """PostgreSQL text cannot store NUL (U+0000): reject it at validation time (422)."""
    if "\x00" in value:
        msg = "NUL characters are not allowed"
        raise ValueError(msg)
    return value


NoNul = AfterValidator(reject_nul)
ExternalId = Annotated[str, StringConstraints(strict=True, min_length=1, max_length=128), NoNul]

StorefrontSlug = Literal["steam", "gog", "nuuvem", "epic"]
ListingStatus = Literal["active", "paused"]
AvailabilityStatus = Literal["available", "unavailable", "delisted"]
DealRule = Literal["all_time_low", "target_price_reached", "major_discount_drop"]
DeliveryChannel = Literal["discord", "telegram"]
DeliveryStatus = Literal["pending", "delivered", "failed", "dead_letter"]
StorefrontSearchStatusCode = Literal["ok", "timeout", "rate_limited", "error", "skipped"]
# Comparison is strictly isolated per ISO 4217 currency; Phase 2 compares BRL and USD only.
SupportedCompareCurrency = Literal["BRL", "USD"]

MAX_URL_LENGTH = 2048


def _require_timestamp_string(value: Any) -> Any:
    """Reject Unix-epoch numbers: contracts require RFC 3339 ``date-time`` strings."""
    if isinstance(value, str | datetime):
        return value
    msg = "timestamp must be an RFC 3339 date-time string"
    raise ValueError(msg)


Rfc3339Datetime = Annotated[AwareDatetime, BeforeValidator(_require_timestamp_string)]
_URL_ADAPTER: TypeAdapter[AnyUrl] = TypeAdapter(AnyUrl)
_ALLOWED_URL_SCHEMES = frozenset({"http", "https"})


def _validate_http_url(value: str) -> str:
    """Validate an absolute http(s) URL while preserving the original string verbatim."""
    url = _URL_ADAPTER.validate_python(value)
    if url.scheme not in _ALLOWED_URL_SCHEMES or not url.host:
        msg = "URL must be an absolute http(s) URL"
        raise ValueError(msg)
    return value


HttpUrlStr = Annotated[
    str,
    StringConstraints(strict=True, min_length=1, max_length=MAX_URL_LENGTH),
    NoNul,
    AfterValidator(_validate_http_url),
]


class StrictRequestModel(BaseModel):
    """Base for inbound payloads: unknown fields are rejected (``additionalProperties: false``)."""

    model_config = ConfigDict(extra="forbid", frozen=True)


class ResponseModel(BaseModel):
    """Base for outbound payloads built from ORM rows."""

    model_config = ConfigDict(from_attributes=True, frozen=True)
