"""Unit tests for delivery acks: retry backoff (T037, FR-015) and ``last_error`` sanitization.

``alert_deliveries.last_error`` is public, so every failure message is sanitized before storage.
"""

from __future__ import annotations

from datetime import timedelta

import pytest

from spawnops_analytics.services.delivery_service import (
    MAX_LAST_ERROR_LENGTH,
    retry_backoff,
    sanitize_error_message,
)

# --------------------------------------------------------------------------- retry backoff


@pytest.mark.parametrize(
    ("attempt", "expected"),
    [
        (1, timedelta(minutes=5)),
        (2, timedelta(minutes=30)),
        (3, timedelta(hours=2)),
        (4, timedelta(hours=6)),
        (5, timedelta(hours=6)),
        (19, timedelta(hours=6)),
    ],
)
def test_retry_backoff_follows_the_5m_30m_2h_6h_schedule(attempt: int, expected: timedelta) -> None:
    assert retry_backoff(attempt) == expected


@pytest.mark.parametrize("attempt", [0, -1])
def test_retry_backoff_rejects_non_positive_attempts(attempt: int) -> None:
    with pytest.raises(ValueError, match="attempt"):
        retry_backoff(attempt)


# --------------------------------------------------------------------------- sanitization

DISCORD_WEBHOOK = (
    "https://discord.com/api/webhooks/123456789012345678/"
    "AbCdEfGhIjKlMnOpQrStUvWxYz0123456789_-AbCdEfGhIjKlMnOpQrStUvWx"
)
TELEGRAM_TOKEN = "123456789:AAH-abcdefghijklmnopqrstuvwxyz_0123"


def test_none_stays_none() -> None:
    assert sanitize_error_message(None) is None


def test_plain_message_is_unchanged() -> None:
    assert sanitize_error_message("Telegram Bot API HTTP 502") == "Telegram Bot API HTTP 502"


@pytest.mark.parametrize("raw", ["", "   ", "\n\r\t", "\x00\x1b"])
def test_blank_after_sanitizing_becomes_none(raw: str) -> None:
    assert sanitize_error_message(raw) is None


def test_newlines_tabs_and_control_characters_are_stripped() -> None:
    raw = "line one\r\nline two\ttabbed\x1b[31m red\x7f\x9b end"

    assert sanitize_error_message(raw) == "line one line two tabbed [31m red end"


def test_invisible_format_characters_are_removed() -> None:
    # Zero-width and bidi-override characters must not survive (they can hide secrets).
    assert sanitize_error_message("HTTP\u200b 429\u202e") == "HTTP 429"


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        (
            "401 with Authorization: Bearer abc.def-ghi_jkl==",
            "401 with Authorization: Bearer [REDACTED]",
        ),
        ("bearer\nsecret-token-value failed", "bearer [REDACTED] failed"),
        ("BEARER s3cr3t", "BEARER [REDACTED]"),
    ],
)
def test_bearer_tokens_are_redacted(raw: str, expected: str) -> None:
    assert sanitize_error_message(raw) == expected


@pytest.mark.parametrize(
    "url",
    [
        DISCORD_WEBHOOK,
        DISCORD_WEBHOOK.replace("discord.com", "discordapp.com"),
        DISCORD_WEBHOOK.replace("discord.com", "canary.discord.com"),
        DISCORD_WEBHOOK.replace("/api/", "/api/v10/"),
        "HTTPS://DISCORD.COM/API/WEBHOOKS/1/abc",
    ],
)
def test_discord_webhook_urls_are_redacted(url: str) -> None:
    result = sanitize_error_message(f"POST {url} returned 404")

    assert result == "POST [REDACTED_DISCORD_WEBHOOK] returned 404"


@pytest.mark.parametrize(
    "raw",
    [
        f"GET https://api.telegram.org/bot{TELEGRAM_TOKEN}/sendMessage 401",
        f"token bot{TELEGRAM_TOKEN} rejected",
        f"token {TELEGRAM_TOKEN} rejected",
    ],
)
def test_telegram_bot_tokens_are_redacted(raw: str) -> None:
    result = sanitize_error_message(raw)

    assert result is not None
    assert TELEGRAM_TOKEN not in result
    assert "AAH-abcdefghijklmnopqrstuvwxyz_0123" not in result
    assert "[REDACTED_BOT_TOKEN]" in result


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        (f"token=bot{TELEGRAM_TOKEN}", "token=bot[REDACTED_BOT_TOKEN]"),
        (f"xbot{TELEGRAM_TOKEN}", "xbot[REDACTED_BOT_TOKEN]"),
        (f"id9{TELEGRAM_TOKEN}", "id[REDACTED_BOT_TOKEN]"),
        ("header:Bearer abc", "header:Bearer [REDACTED]"),
        ("xBearer abc", "xBearer [REDACTED]"),
    ],
)
def test_secrets_glued_to_preceding_text_are_redacted(raw: str, expected: str) -> None:
    assert sanitize_error_message(raw) == expected


def test_telegram_url_keeps_non_secret_context() -> None:
    raw = f"GET https://api.telegram.org/bot{TELEGRAM_TOKEN}/sendMessage 401"

    assert sanitize_error_message(raw) == (
        "GET https://api.telegram.org/bot[REDACTED_BOT_TOKEN]/sendMessage 401"
    )


def test_secret_split_by_invisible_character_is_still_redacted() -> None:
    raw = f"bot{TELEGRAM_TOKEN[:10]}\u200b{TELEGRAM_TOKEN[10:]}"

    assert sanitize_error_message(raw) == "bot[REDACTED_BOT_TOKEN]"


def test_long_messages_are_truncated_to_the_cap() -> None:
    result = sanitize_error_message("x" * 1000)

    assert result is not None
    assert MAX_LAST_ERROR_LENGTH == 200
    assert len(result) == MAX_LAST_ERROR_LENGTH
    assert result.endswith("…")


def test_message_at_the_cap_is_not_truncated() -> None:
    assert sanitize_error_message("y" * 200) == "y" * 200


def test_secret_past_the_cap_never_leaks_partially() -> None:
    # Redaction runs before truncation, so a cut can never expose a secret prefix.
    raw = "e" * 190 + f" Bearer {'k' * 40}"
    result = sanitize_error_message(raw)

    assert result is not None
    assert len(result) == MAX_LAST_ERROR_LENGTH
    assert "k" not in result
