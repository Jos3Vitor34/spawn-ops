"""Unit tests for the Operator Bearer and Google OIDC push auth dependencies (T021, FR-004a).

OIDC tokens are real RS256 JWTs signed with a throwaway RSA key; only the Google certificate
download (``google.oauth2.id_token._fetch_certs``) is replaced, so signature, expiry, issuer,
and audience checks run through the real ``google-auth`` verification code.
"""

from __future__ import annotations

import hmac
import io
import time
from datetime import UTC, datetime, timedelta
from typing import Any

import httpx
import pytest
from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import rsa
from cryptography.x509.oid import NameOID
from fastapi import Depends, FastAPI
from google.auth import crypt, exceptions, jwt
from google.oauth2 import id_token

from spawnops_analytics.api import deps
from spawnops_analytics.core.config import Settings
from spawnops_analytics.core.logging import configure_logging

OPERATOR_TOKEN = "operator-test-token-0123456789"
AUDIENCE = "https://analytics-py-abc123-uc.a.run.app/internal/pubsub/price-collected"
PUSH_SA = "sa-pubsub-push@spawnops-prod.iam.gserviceaccount.com"
KEY_ID = "test-key-1"


def _make_key_pair() -> tuple[str, str]:
    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "spawnops-test")])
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


PRIVATE_PEM, CERT_PEM = _make_key_pair()
OTHER_PRIVATE_PEM, _ = _make_key_pair()


def _token(private_pem: str = PRIVATE_PEM, **claims: Any) -> str:
    now = int(time.time())
    payload: dict[str, Any] = {
        "iss": "https://accounts.google.com",
        "aud": AUDIENCE,
        "sub": "112233445566778899",
        "email": PUSH_SA,
        "email_verified": True,
        "iat": now,
        "exp": now + 3600,
        **claims,
    }
    payload = {k: v for k, v in payload.items() if v is not None}
    signer = crypt.RSASigner.from_string(private_pem, key_id=KEY_ID)  # type: ignore[no-untyped-call]
    encoded: bytes = jwt.encode(signer, payload)  # type: ignore[no-untyped-call]
    return encoded.decode()


def _settings(**overrides: Any) -> Settings:
    values: dict[str, Any] = {
        "database_url": "postgresql+asyncpg://u:p@127.0.0.1:5432/spawnops_test",
        "operator_api_token": OPERATOR_TOKEN,
        "pubsub_oidc_verify": True,
        "pubsub_oidc_audience": AUDIENCE,
        "pubsub_push_sa_email": PUSH_SA,
        **overrides,
    }
    return Settings(**values)


def _app(settings: Settings) -> FastAPI:
    app = FastAPI()
    app.state.settings = settings

    @app.post("/operator", dependencies=[Depends(deps.require_operator_token)])
    async def operator_route() -> dict[str, bool]:
        return {"ok": True}

    @app.post("/push")
    async def push_route(
        claims: deps.OidcClaims = Depends(deps.verify_pubsub_oidc_token),
    ) -> dict[str, Any]:
        return {"email": None if claims is None else claims.get("email")}

    return app


@pytest.fixture
def google_certs(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    """Serve the test certificate instead of downloading Google's public certs."""
    fetched: list[str] = []

    def fake_fetch_certs(_request: object, certs_url: str) -> dict[str, str]:
        fetched.append(certs_url)
        return {KEY_ID: CERT_PEM}

    monkeypatch.setattr(id_token, "_fetch_certs", fake_fetch_certs)
    return fetched


async def _post(settings: Settings, path: str, headers: dict[str, str] | None = None) -> Any:
    transport = httpx.ASGITransport(app=_app(settings))
    async with httpx.AsyncClient(transport=transport, base_url="http://testserver") as client:
        return await client.post(path, headers=headers or {})


# --------------------------------------------------------------------------- operator bearer


async def test_operator_token_accepted() -> None:
    response = await _post(_settings(), "/operator", {"Authorization": f"Bearer {OPERATOR_TOKEN}"})
    assert response.status_code == 200


@pytest.mark.parametrize(
    "headers",
    [
        pytest.param({}, id="missing"),
        pytest.param({"Authorization": "Bearer wrong-token"}, id="wrong-token"),
        pytest.param({"Authorization": f"Bearer {OPERATOR_TOKEN}x"}, id="token-prefix-match"),
        pytest.param({"Authorization": f"Basic {OPERATOR_TOKEN}"}, id="wrong-scheme"),
        pytest.param({"Authorization": "Bearer "}, id="empty-token"),
        pytest.param({"Authorization": OPERATOR_TOKEN}, id="no-scheme"),
    ],
)
async def test_operator_token_rejected_with_401(headers: dict[str, str]) -> None:
    response = await _post(_settings(), "/operator", headers)

    assert response.status_code == 401
    assert response.headers["www-authenticate"] == "Bearer"
    assert OPERATOR_TOKEN not in response.text


async def test_operator_token_uses_constant_time_comparison(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    calls: list[tuple[bytes, bytes]] = []
    real = hmac.compare_digest

    def spy(a: bytes, b: bytes) -> bool:
        calls.append((a, b))
        return real(a, b)

    monkeypatch.setattr(hmac, "compare_digest", spy)
    response = await _post(_settings(), "/operator", {"Authorization": "Bearer wrong-token"})

    assert response.status_code == 401
    assert calls == [(b"wrong-token", OPERATOR_TOKEN.encode())]


# --------------------------------------------------------------------------- google oidc push


async def test_valid_google_oidc_token_is_accepted(google_certs: list[str]) -> None:
    response = await _post(_settings(), "/push", {"Authorization": f"Bearer {_token()}"})

    assert response.status_code == 200
    assert response.json() == {"email": PUSH_SA}
    assert google_certs == ["https://www.googleapis.com/oauth2/v1/certs"]


async def test_accounts_google_com_issuer_without_scheme_is_accepted(
    google_certs: list[str],
) -> None:
    token = _token(iss="accounts.google.com")
    response = await _post(_settings(), "/push", {"Authorization": f"Bearer {token}"})
    assert response.status_code == 200


@pytest.mark.parametrize(
    "token_factory",
    [
        pytest.param(
            lambda: _token(exp=int(time.time()) - 600, iat=int(time.time()) - 4200), id="expired"
        ),
        pytest.param(lambda: _token(aud="https://evil.example.com/push"), id="wrong-audience"),
        pytest.param(lambda: _token(iss="https://evil.example.com"), id="wrong-issuer"),
        pytest.param(lambda: _token(iss=None), id="missing-issuer"),
        pytest.param(
            lambda: _token(email="attacker@evil.iam.gserviceaccount.com"),
            id="unauthorized-service-account",
        ),
        pytest.param(lambda: _token(email=None), id="missing-email"),
        pytest.param(lambda: _token(email_verified=False), id="email-not-verified"),
        pytest.param(lambda: _token(private_pem=OTHER_PRIVATE_PEM), id="bad-signature"),
        pytest.param(lambda: "not.a.jwt", id="malformed"),
    ],
)
async def test_invalid_google_oidc_token_is_rejected_with_401(
    google_certs: list[str], token_factory: Any
) -> None:
    response = await _post(_settings(), "/push", {"Authorization": f"Bearer {token_factory()}"})

    assert response.status_code == 401
    assert response.headers["www-authenticate"] == "Bearer"


@pytest.mark.parametrize(
    "headers",
    [
        pytest.param({}, id="missing-header"),
        pytest.param({"Authorization": f"Basic {_token()}"}, id="wrong-scheme"),
    ],
)
async def test_missing_bearer_oidc_token_is_rejected_with_401(
    google_certs: list[str], headers: dict[str, str]
) -> None:
    response = await _post(_settings(), "/push", headers)

    assert response.status_code == 401
    assert google_certs == []


async def test_rejected_token_is_never_logged_or_echoed(google_certs: list[str]) -> None:
    stream = io.StringIO()
    configure_logging(level="DEBUG", stream=stream)
    token = _token(aud="https://evil.example.com/push")

    response = await _post(_settings(), "/push", {"Authorization": f"Bearer {token}"})

    assert response.status_code == 401
    assert token not in response.text
    assert token not in stream.getvalue()
    assert "pubsub_oidc_token_rejected" in stream.getvalue()


async def test_certificate_fetch_failure_is_transient_503(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def failing_fetch(_request: object, _url: str) -> dict[str, str]:
        msg = "Could not fetch certificates"
        raise exceptions.TransportError(msg)  # type: ignore[no-untyped-call]

    monkeypatch.setattr(id_token, "_fetch_certs", failing_fetch)
    response = await _post(_settings(), "/push", {"Authorization": f"Bearer {_token()}"})

    assert response.status_code == 503


async def test_verification_bypassed_only_when_disabled(google_certs: list[str]) -> None:
    settings = _settings(
        pubsub_oidc_verify=False, pubsub_oidc_audience=None, pubsub_push_sa_email=None
    )

    response = await _post(settings, "/push")

    assert response.status_code == 200
    assert response.json() == {"email": None}
    assert google_certs == []


# --------------------------------------------------------------------------- review fix (I2)

CERTS_URL = "https://www.googleapis.com/oauth2/v1/certs"


class _FakeResponse:
    def __init__(self, status: int, cache_control: str | None) -> None:
        self.status = status
        self.headers = {} if cache_control is None else {"cache-control": cache_control}
        self.data = b"{}"


class _FakeTransport:
    def __init__(
        self, status: int = 200, cache_control: str | None = "public, max-age=600"
    ) -> None:
        self.calls: list[dict[str, Any]] = []
        self.status = status
        self.cache_control = cache_control

    def __call__(self, url: str, method: str = "GET", **kwargs: Any) -> _FakeResponse:
        self.calls.append({"url": url, "method": method, **kwargs})
        return _FakeResponse(self.status, self.cache_control)


class _Clock:
    def __init__(self) -> None:
        self.now = 1000.0

    def __call__(self) -> float:
        return self.now


def test_cert_responses_are_cached_for_max_age_with_short_timeout() -> None:
    inner, clock = _FakeTransport(), _Clock()
    transport = deps.CachingCertsRequest(inner, timeout_seconds=5.0, clock=clock)

    first = transport(CERTS_URL, method="GET")
    clock.now += 599
    second = transport(CERTS_URL, method="GET")

    assert first is second
    assert len(inner.calls) == 1
    assert inner.calls[0]["timeout"] == 5.0

    clock.now += 2  # past max-age=600
    transport(CERTS_URL, method="GET")
    assert len(inner.calls) == 2


@pytest.mark.parametrize(
    ("status", "cache_control"),
    [(500, "max-age=600"), (200, "no-store"), (200, None)],
    ids=["error", "no-store", "no-cache-headers"],
)
def test_uncacheable_cert_responses_are_refetched(status: int, cache_control: str | None) -> None:
    inner = _FakeTransport(status=status, cache_control=cache_control)
    transport = deps.CachingCertsRequest(inner, timeout_seconds=5.0, clock=_Clock())

    transport(CERTS_URL, method="GET")
    transport(CERTS_URL, method="GET")

    assert len(inner.calls) == 2


def test_cache_ttl_is_capped() -> None:
    inner, clock = _FakeTransport(cache_control="max-age=999999"), _Clock()
    transport = deps.CachingCertsRequest(inner, timeout_seconds=5.0, clock=clock)

    transport(CERTS_URL, method="GET")
    clock.now += deps.CERTS_CACHE_MAX_TTL_SECONDS + 1
    transport(CERTS_URL, method="GET")

    assert len(inner.calls) == 2


def test_module_transport_is_cached_with_bounded_timeout() -> None:
    assert isinstance(deps.google_certs_request, deps.CachingCertsRequest)
    assert deps.google_certs_request.timeout_seconds <= 10
