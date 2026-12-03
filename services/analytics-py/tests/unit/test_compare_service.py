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
    assert is_cacheable(result(status("steam", "BRL", "ok"), status("epic", "USD", "skipped")))
    assert not is_cacheable(result(status("steam", "BRL", "ok"), status("epic", "BRL", "timeout")))
    assert not is_cacheable(result(status("steam", "BRL", "rate_limited")))
    # Nothing was actually queried: never cache an empty answer for 20 minutes.
    assert not is_cacheable(result(status("epic", "USD", "skipped")))
    assert not is_cacheable(result())


def test_degraded_message_names_each_failed_storefront() -> None:
    message = degraded_message(
        [
            status("steam", "BRL", "ok", 1),
            status("epic", "BRL", "timeout"),
            status("gog", "BRL", "rate_limited"),
            status("gog", "USD", "skipped"),
        ]
    )
    assert message is not None
    assert "epic/BRL (timeout)" in message
    assert "gog/BRL (rate_limited)" in message
    assert "skipped" not in message
    assert len(message) <= 500
    assert degraded_message([status("steam", "BRL", "ok", 1)]) is None


def offer(
    storefront: str,
    external_id: str,
    final: int,
    base: int,
    *,
    title: str | None = None,
    currency: str = "BRL",
) -> CollectorSearchOffer:
    hosts = {
        "steam": "https://store.steampowered.com/app/",
        "gog": "https://www.gog.com/en/game/",
        "epic": "https://store.epicgames.com/p/",
    }
    discount = (base - final) * 100 // base if base else 0
    return CollectorSearchOffer.model_validate(
        {
            "storefront": storefront,
            "external_id": external_id,
            "title": f"Game {external_id}" if title is None else title,
            "currency": currency,
            "base_price_cents": base,
            "final_price_cents": final,
            "discount_percent": discount,
            "store_url": hosts[storefront] + external_id,
        }
    )


def test_rank_offers_breaks_relevance_ties_by_price_discount_storefront_and_id() -> None:
    offers = [
        offer("steam", "30", 3000, 3000),
        offer("steam", "20", 1000, 2000),  # 50% off
        offer("gog", "10", 1000, 4000),  # 75% off
        offer("gog", "11", 1000, 1000),
        offer("epic", "b-game", 1000, 1000),
        offer("epic", "a-game", 1000, 1000),
        offer("epic", "cheap", 500, 500),
    ]
    # Every title ("Game <id>") is an all-tokens match for "game": one tier, one free-base class.
    ranked = [f"{o.storefront}/{o.external_id}" for o in rank_offers(offers, "game")]
    assert ranked == [
        "epic/cheap",
        "gog/10",
        "steam/20",
        "epic/a-game",
        "epic/b-game",
        "gog/11",
        "steam/30",
    ]


def ids(offers: list[CollectorSearchOffer]) -> list[str]:
    return [f"{o.storefront}/{o.external_id}" for o in offers]


# data-model.md §4.C relevance-then-price ranking; the cases mirror collector-go
# internal/search/service_test.go so both services rank identically.


def test_rank_offers_ranks_by_relevance_tier_before_price() -> None:
    offers = [
        offer("gog", "1423049311", 9999, 19999, title="Cyberpunk 2077"),
        offer("gog", "2072035052", 0, 0, title="REDmod"),
        offer("steam", "2138330", 4999, 9999, title="Cyberpunk 2077: Phantom Liberty"),
        offer("steam", "1091500", 19999, 19999, title="CYBERPUNK 2077"),
        offer("steam", "77", 1000, 2000, title="Cyberpunk Red: Jumpstart Kit"),
        offer("epic", "cyberpunk-2077-bonus", 0, 0, title="Bonus Content (Cyberpunk 2077)"),
        offer(
            "epic",
            "the-2077-cyberpunk-collection",
            29999,
            29999,
            title="The 2077 Cyberpunk Collection",
        ),
    ]

    assert ids(rank_offers(offers, "cyberpunk 2077")) == [
        "gog/1423049311",
        "steam/1091500",
        "steam/2138330",
        "epic/the-2077-cyberpunk-collection",
        "epic/cyberpunk-2077-bonus",
        "steam/77",
        "gog/2072035052",
    ]


def test_rank_offers_puts_paid_giveaway_ahead_and_free_base_last() -> None:
    offers = [
        offer("steam", "10", 0, 0, title="Hades", currency="USD"),
        offer("steam", "20", 999, 1999, title="Hades", currency="USD"),
        offer("epic", "hades", 0, 2499, title="Hades", currency="USD"),
    ]

    assert ids(rank_offers(offers, "hades")) == ["epic/hades", "steam/20", "steam/10"]


def test_rank_offers_ranks_explicitly_searched_free_title_first() -> None:
    offers = [
        offer("gog", "1423049311", 9999, 19999, title="Cyberpunk 2077"),
        offer("gog", "2072035052", 0, 0, title="REDmod"),
        offer("epic", "cyberpunk-2077-bonus", 0, 0, title="Cyberpunk 2077 Bonus Content"),
    ]

    assert ids(rank_offers(offers, "redmod")) == [
        "gog/2072035052",
        "gog/1423049311",
        "epic/cyberpunk-2077-bonus",
    ]


@pytest.mark.parametrize(
    ("query", "expected"),
    [
        ("Half_Life 2", ["steam/3", "steam/2", "steam/1"]),
        ("Arena Pokémon", ["steam/1", "steam/2", "steam/3"]),
    ],
)
def test_rank_offers_normalizes_punctuation_case_and_non_ascii(
    query: str, expected: list[str]
) -> None:
    offers = [
        offer("steam", "1", 9000, 9000, title="Pokémon-like Arena"),
        offer("steam", "2", 2000, 2000, title="Half-Life 2: Episode One"),
        offer("steam", "3", 3000, 3000, title="HALF--LIFE   2"),
    ]

    assert ids(rank_offers(offers, query)) == expected
