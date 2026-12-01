"""Pure comparison rules: query normalization, cache policy, ranking, degraded notice (T014)."""

from __future__ import annotations

from typing import Any

import pytest

from spawnops_analytics.schemas.compare import (
    CollectorSearchOffer,
    CollectorSearchResult,
    CollectorStorefrontStatus,
)
from spawnops_analytics.services.compare_service import (
    cache_scope,
    degraded_message,
    is_cacheable,
    normalize_query,
    rank_offers,
)


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("Hades", "hades"),
        ("  Cyberpunk   2077  ", "cyberpunk 2077"),
        ("HOLLOW\tKnight\n Silksong", "hollow knight silksong"),
        ("Café Ünïcode", "café ünïcode"),
    ],
)
def test_normalize_query_trims_lowercases_and_collapses_whitespace(raw: str, expected: str) -> None:
    assert normalize_query(raw) == expected


def test_normalize_query_is_idempotent() -> None:
    once = normalize_query("  Elden   RING ")
    assert normalize_query(once) == once


@pytest.mark.parametrize(("currency", "scope"), [("BRL", "BRL"), ("USD", "USD"), (None, "ALL")])
def test_cache_scope(currency: Any, scope: str) -> None:
    assert cache_scope(currency) == scope


def status(storefront: str, currency: str, code: str, offers: int = 0) -> CollectorStorefrontStatus:
    return CollectorStorefrontStatus.model_validate(
        {
            "storefront": storefront,
            "currency": currency,
            "status": code,
            "offer_count": offers,
            "latency_ms": 10,
            "error": None if code in {"ok", "skipped"} else "storefront search failed",
        }
    )


def result(*statuses: CollectorStorefrontStatus) -> CollectorSearchResult:
    failed = any(s.status in {"timeout", "rate_limited", "error"} for s in statuses)
    return CollectorSearchResult(
        trace_id="t",
        query="hades",
        partial_failure=failed,
        offers_by_currency={},
        storefront_statuses=list(statuses),
        duration_ms=1,
    )


def test_only_fully_successful_searches_are_cacheable() -> None:
    assert is_cacheable(result(status("steam", "BRL", "ok"), status("nuuvem", "USD", "skipped")))
    assert not is_cacheable(result(status("steam", "BRL", "ok"), status("epic", "BRL", "timeout")))
    assert not is_cacheable(result(status("steam", "BRL", "rate_limited")))
    # Nothing was actually queried: never cache an empty answer for 20 minutes.
    assert not is_cacheable(result(status("nuuvem", "USD", "skipped")))
    assert not is_cacheable(result())


def test_degraded_message_names_each_failed_storefront() -> None:
    message = degraded_message(
        [
            status("steam", "BRL", "ok", 1),
            status("epic", "BRL", "timeout"),
            status("nuuvem", "BRL", "rate_limited"),
            status("nuuvem", "USD", "skipped"),
        ]
    )
    assert message is not None
    assert "epic/BRL (timeout)" in message
    assert "nuuvem/BRL (rate_limited)" in message
    assert "skipped" not in message
    assert len(message) <= 500
    assert degraded_message([status("steam", "BRL", "ok", 1)]) is None


def offer(storefront: str, external_id: str, final: int, base: int) -> CollectorSearchOffer:
    hosts = {
        "steam": "https://store.steampowered.com/app/",
        "gog": "https://www.gog.com/en/game/",
        "nuuvem": "https://www.nuuvem.com/br-pt/item/",
        "epic": "https://store.epicgames.com/p/",
    }
    discount = (base - final) * 100 // base if base else 0
    return CollectorSearchOffer.model_validate(
        {
            "storefront": storefront,
            "external_id": external_id,
            "title": external_id,
            "currency": "BRL",
            "base_price_cents": base,
            "final_price_cents": final,
            "discount_percent": discount,
            "store_url": hosts[storefront] + external_id,
        }
    )


def test_rank_offers_is_data_model_4c_order() -> None:
    offers = [
        offer("steam", "30", 3000, 3000),
        offer("steam", "20", 1000, 2000),  # 50% off
        offer("gog", "10", 1000, 4000),  # 75% off
        offer("gog", "11", 1000, 1000),
        offer("epic", "b-game", 1000, 1000),
        offer("epic", "a-game", 1000, 1000),
        offer("epic", "cheap", 500, 500),
    ]
    ranked = [f"{o.storefront}/{o.external_id}" for o in rank_offers(offers)]
    assert ranked == [
        "epic/cheap",
        "gog/10",
        "steam/20",
        "epic/a-game",
        "epic/b-game",
        "gog/11",
        "steam/30",
    ]
