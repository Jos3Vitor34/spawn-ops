"""Unit tests for pure deal-rule evaluation and alert suppression (T018, FR-012 to FR-014)."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import Any

import pytest

from spawnops_analytics.services.deal_engine import (
    CROSS_STORE_WINDOW,
    MAX_COLLECTED_AT_SKEW,
    CompetingQuote,
    DealDecision,
    build_cross_store_context,
    evaluate_snapshot,
    is_future_collected_at,
    is_out_of_order,
    utc_now,
)

THRESHOLD = 50


def _evaluate(**overrides: Any) -> DealDecision:
    params: dict[str, Any] = {
        "base_price_cents": 24990,
        "final_price_cents": 24990,
        "discount_percent": 0,
        "availability": "available",
        "prior_min_price_cents": 24990,
        "prior_max_price_cents": 24990,
        "target_price_cents": None,
        "last_alerted_price_cents": None,
        "major_discount_threshold": THRESHOLD,
        "monitoring_active": True,
        **overrides,
    }
    return evaluate_snapshot(**params)


# (a) first-ever snapshot baseline -------------------------------------------------------------


def test_first_snapshot_never_triggers_all_time_low() -> None:
    decision = _evaluate(prior_min_price_cents=None, final_price_cents=100, discount_percent=10)

    assert "all_time_low" not in decision.triggered_rules
    assert decision.is_historical_low is False
    assert decision.should_alert is False


def test_first_snapshot_still_evaluates_target_and_major_discount() -> None:
    decision = _evaluate(
        prior_min_price_cents=None,
        final_price_cents=12495,
        discount_percent=50,
        target_price_cents=15000,
    )

    assert decision.triggered_rules == ("target_price_reached", "major_discount_drop")
    assert decision.should_alert is True


# individual rules ---------------------------------------------------------------------------


def test_all_time_low_requires_strictly_lower_than_prior_minimum() -> None:
    assert _evaluate(prior_min_price_cents=20000, final_price_cents=19999).triggered_rules == (
        "all_time_low",
    )
    assert _evaluate(prior_min_price_cents=20000, final_price_cents=20000).triggered_rules == ()


def test_target_price_reached_is_inclusive() -> None:
    assert _evaluate(target_price_cents=24990).triggered_rules == ("target_price_reached",)
    assert _evaluate(target_price_cents=24989).triggered_rules == ()


def test_major_discount_uses_configured_threshold_inclusively() -> None:
    baseline = {"prior_min_price_cents": None}
    assert _evaluate(final_price_cents=12495, discount_percent=50, **baseline).triggered_rules == (
        "major_discount_drop",
    )
    assert _evaluate(final_price_cents=12745, discount_percent=49, **baseline).triggered_rules == ()
    assert _evaluate(
        final_price_cents=12745, discount_percent=49, major_discount_threshold=40, **baseline
    ).triggered_rules == ("major_discount_drop",)


# (b) consolidation ----------------------------------------------------------------------------


def test_three_simultaneous_rules_consolidate_into_one_alert() -> None:
    decision = _evaluate(
        prior_min_price_cents=20000,
        final_price_cents=9990,
        discount_percent=60,
        target_price_cents=10000,
    )

    assert decision.triggered_rules == (
        "all_time_low",
        "target_price_reached",
        "major_discount_drop",
    )
    assert decision.should_alert is True
    assert decision.is_historical_low is True
    assert decision.new_last_alerted_price_cents == 9990


def test_two_simultaneous_rules_consolidate_into_one_alert() -> None:
    decision = _evaluate(prior_min_price_cents=20000, final_price_cents=12495, discount_percent=50)

    assert decision.triggered_rules == ("all_time_low", "major_discount_drop")
    assert decision.should_alert is True


# (c) free-to-play / (d) giveaway ---------------------------------------------------------------


def test_free_to_play_never_triggers_all_time_low_or_major_discount() -> None:
    decision = _evaluate(
        base_price_cents=0, final_price_cents=0, discount_percent=0, prior_min_price_cents=0
    )
    assert decision.triggered_rules == ()

    # Even a (bogus) 100% discount on a free item never counts as a major drop / new low.
    decision = _evaluate(
        base_price_cents=0, final_price_cents=0, discount_percent=100, prior_min_price_cents=5
    )
    assert "all_time_low" not in decision.triggered_rules
    assert "major_discount_drop" not in decision.triggered_rules


def test_giveaway_triggers_all_applicable_rules() -> None:
    decision = _evaluate(
        base_price_cents=24990,
        final_price_cents=0,
        discount_percent=100,
        prior_min_price_cents=12495,
        target_price_cents=5000,
    )

    assert decision.triggered_rules == (
        "all_time_low",
        "target_price_reached",
        "major_discount_drop",
    )
    assert decision.should_alert is True
    assert decision.new_last_alerted_price_cents == 0


# (e) missing target --------------------------------------------------------------------------


def test_missing_target_price_skips_target_rule_cleanly() -> None:
    decision = _evaluate(
        target_price_cents=None,
        prior_min_price_cents=20000,
        final_price_cents=9990,
        discount_percent=60,
    )

    assert "target_price_reached" not in decision.triggered_rules
    assert decision.triggered_rules == ("all_time_low", "major_discount_drop")


# (f) strict state-change suppression ------------------------------------------------------------


@pytest.mark.parametrize("final", [12495, 12600])
def test_same_or_higher_price_than_last_alerted_is_suppressed(final: int) -> None:
    decision = _evaluate(
        final_price_cents=final,
        discount_percent=50,
        last_alerted_price_cents=12495,
        prior_min_price_cents=12495,
    )

    assert decision.triggered_rules == ("major_discount_drop",)
    assert decision.should_alert is False
    assert decision.new_last_alerted_price_cents == 12495


def test_strictly_lower_price_than_last_alerted_alerts_again() -> None:
    decision = _evaluate(
        final_price_cents=9990,
        discount_percent=60,
        last_alerted_price_cents=12495,
        prior_min_price_cents=12495,
    )

    assert decision.should_alert is True
    assert decision.new_last_alerted_price_cents == 9990


def test_non_qualifying_price_resets_suppression_state() -> None:
    decision = _evaluate(
        final_price_cents=24990, discount_percent=0, last_alerted_price_cents=12495
    )

    assert decision.triggered_rules == ()
    assert decision.should_alert is False
    assert decision.new_last_alerted_price_cents is None


def test_promotion_cycle_rise_then_drop_re_alerts() -> None:
    first = _evaluate(final_price_cents=12495, discount_percent=50)
    assert first.should_alert is True

    repeat = _evaluate(
        final_price_cents=12495,
        discount_percent=50,
        last_alerted_price_cents=first.new_last_alerted_price_cents,
    )
    assert repeat.should_alert is False

    ended = _evaluate(
        final_price_cents=24990,
        discount_percent=0,
        last_alerted_price_cents=repeat.new_last_alerted_price_cents,
    )
    assert ended.new_last_alerted_price_cents is None

    again = _evaluate(
        final_price_cents=12495,
        discount_percent=50,
        last_alerted_price_cents=ended.new_last_alerted_price_cents,
    )
    assert again.should_alert is True


# (g) unavailable / delisted ------------------------------------------------------------------


@pytest.mark.parametrize("availability", ["unavailable", "delisted"])
def test_unavailable_snapshots_skip_evaluation_and_keep_state(availability: str) -> None:
    decision = _evaluate(
        availability=availability,
        base_price_cents=0,
        final_price_cents=0,
        discount_percent=0,
        prior_min_price_cents=12495,
        target_price_cents=20000,
        last_alerted_price_cents=12495,
    )

    assert decision.evaluated is False
    assert decision.triggered_rules == ()
    assert decision.should_alert is False
    assert decision.is_historical_low is False
    assert decision.new_last_alerted_price_cents == 12495


def test_available_snapshots_are_evaluated() -> None:
    assert _evaluate().evaluated is True


# CR-001 (T063): paused listings / inactive games ------------------------------------------------


@pytest.mark.parametrize("last_alerted", [None, 15000])
def test_inactive_monitoring_suppresses_evaluation_and_keeps_suppression_state(
    last_alerted: int | None,
) -> None:
    # Would trigger every rule (and reset/alert) if monitoring were active.
    decision = _evaluate(
        monitoring_active=False,
        final_price_cents=0,
        discount_percent=100,
        prior_min_price_cents=24990,
        target_price_cents=20000,
        last_alerted_price_cents=last_alerted,
    )

    assert decision.evaluated is False
    assert decision.triggered_rules == ()
    assert decision.should_alert is False
    assert decision.new_last_alerted_price_cents == last_alerted


def test_inactive_monitoring_does_not_reset_suppression_on_non_qualifying_price() -> None:
    decision = _evaluate(monitoring_active=False, last_alerted_price_cents=12495)

    assert decision.evaluated is False
    assert decision.new_last_alerted_price_cents == 12495


# CR-001 (T063): out-of-order collected_at ------------------------------------------------------

T0 = datetime(2026, 11, 23, 12, 0, tzinfo=UTC)


def test_first_event_for_listing_is_never_out_of_order() -> None:
    assert is_out_of_order(collected_at=T0, prior_max_collected_at=None) is False


def test_event_older_than_prior_max_is_out_of_order() -> None:
    assert (
        is_out_of_order(collected_at=T0, prior_max_collected_at=T0 + timedelta(microseconds=1))
        is True
    )


@pytest.mark.parametrize("delta", [timedelta(0), timedelta(hours=6)], ids=["equal", "newer"])
def test_event_at_or_after_prior_max_is_in_order(delta: timedelta) -> None:
    assert is_out_of_order(collected_at=T0 + delta, prior_max_collected_at=T0) is False


# future-skewed collected_at (T064, data-model.md §A.1) ---------------------------------------

NOW = datetime(2026, 11, 24, 12, 0, tzinfo=UTC)


def test_collected_at_tolerance_is_five_minutes() -> None:
    assert timedelta(seconds=300) == MAX_COLLECTED_AT_SKEW


@pytest.mark.parametrize(
    ("offset", "expected"),
    [
        pytest.param(timedelta(days=-30), False, id="past"),
        pytest.param(timedelta(0), False, id="now"),
        pytest.param(timedelta(seconds=300), False, id="exactly-now-plus-5min"),
        pytest.param(timedelta(seconds=300, microseconds=1), True, id="just-beyond-tolerance"),
        pytest.param(timedelta(days=365), True, id="far-future"),
    ],
)
def test_is_future_collected_at(offset: timedelta, expected: bool) -> None:
    assert is_future_collected_at(collected_at=NOW + offset, now=NOW) is expected


def test_utc_now_is_timezone_aware_utc() -> None:
    now = utc_now()

    assert now.utcoffset() == timedelta(0)


# --------------------------------------------------------------------------- Phase 2 (T025)
# Same-currency 24-hour cross-store context (FR-011, research.md R-005). Candidates are already
# filtered by the query (same game and currency, active, latest snapshot available within 24h);
# the pure selector picks the cheapest and freezes the payload.

COLLECTED = datetime(2026, 11, 30, 12, 0, tzinfo=UTC)


def _competitor(
    storefront: str, final: int, *, minutes_ago: int = 0, url: str | None = None
) -> CompetingQuote:
    return CompetingQuote(
        storefront=storefront,
        final_price_cents=final,
        store_url=url or f"https://example.invalid/{storefront}",
        collected_at=COLLECTED - timedelta(minutes=minutes_ago),
    )


def test_cross_store_context_is_none_without_competitors() -> None:
    assert build_cross_store_context(alert_final_price_cents=7990, competitors=[]) is None


def test_cross_store_context_reports_cheaper_competitor() -> None:
    context = build_cross_store_context(
        alert_final_price_cents=7990,
        competitors=[
            _competitor("epic", 7490),
            _competitor(
                "gog",
                6990,
                minutes_ago=30,
                url="https://www.gog.com/en/game/cyberpunk_2077",
            ),
        ],
    )

    assert context == {
        "is_best_tracked_price": False,
        "cheapest_competing_storefront": "gog",
        "cheapest_competing_price_cents": 6990,
        "cheapest_competing_store_url": "https://www.gog.com/en/game/cyberpunk_2077",
        "cheapest_competing_collected_at": "2026-11-30T11:30:00Z",
    }
    assert isinstance(context["cheapest_competing_price_cents"], int)


@pytest.mark.parametrize("competitor_price", [7990, 8990], ids=["tie", "more-expensive"])
def test_alerting_listing_at_or_below_cheapest_competitor_is_best(competitor_price: int) -> None:
    context = build_cross_store_context(
        alert_final_price_cents=7990, competitors=[_competitor("epic", competitor_price)]
    )

    assert context is not None
    assert context["is_best_tracked_price"] is True
    assert context["cheapest_competing_price_cents"] == competitor_price


def test_equal_competitor_prices_prefer_most_recent_then_storefront() -> None:
    older = _competitor("epic", 6990, minutes_ago=60)
    newer_gog = _competitor("gog", 6990, minutes_ago=5)
    newer_epic = _competitor("epic", 6990, minutes_ago=5)

    context = build_cross_store_context(
        alert_final_price_cents=7990, competitors=[older, newer_gog, newer_epic]
    )

    assert context is not None
    assert context["cheapest_competing_storefront"] == "epic"
    assert context["cheapest_competing_collected_at"] == "2026-11-30T11:55:00Z"


def test_cross_store_window_is_24_hours() -> None:
    assert timedelta(hours=24) == CROSS_STORE_WINDOW


# (f) unified is_historical_low (data-model.md §4.D) ------------------------------------------


def test_first_discounted_snapshot_is_not_a_historical_low() -> None:
    decision = _evaluate(
        prior_min_price_cents=None,
        prior_max_price_cents=None,
        final_price_cents=9996,
        discount_percent=60,
    )

    assert decision.triggered_rules == ("major_discount_drop",)
    assert decision.should_alert is True
    assert decision.is_historical_low is False


def test_genuine_drop_below_prior_minimum_is_a_historical_low() -> None:
    decision = _evaluate(
        prior_min_price_cents=24990,
        prior_max_price_cents=24990,
        final_price_cents=9996,
        discount_percent=60,
    )

    assert decision.triggered_rules == ("all_time_low", "major_discount_drop")
    assert decision.is_historical_low is True


def test_exact_tie_of_prior_low_after_a_higher_price_is_a_historical_low() -> None:
    decision = _evaluate(
        prior_min_price_cents=9996,
        prior_max_price_cents=24990,
        final_price_cents=9996,
        discount_percent=60,
    )

    # all_time_low stays strict, but the flag matches what /deals reports for the same snapshot.
    assert decision.triggered_rules == ("major_discount_drop",)
    assert decision.should_alert is True
    assert decision.is_historical_low is True


def test_tie_with_target_rule_only_is_a_historical_low() -> None:
    decision = _evaluate(
        prior_min_price_cents=19990,
        prior_max_price_cents=24990,
        final_price_cents=19990,
        discount_percent=20,
        target_price_cents=20000,
    )

    assert decision.triggered_rules == ("target_price_reached",)
    assert decision.is_historical_low is True


@pytest.mark.parametrize(
    ("overrides", "reason"),
    [
        (
            {"prior_min_price_cents": 9996, "prior_max_price_cents": 9996},
            "no higher price was ever observed",
        ),
        (
            {"prior_min_price_cents": 9000, "prior_max_price_cents": 24990},
            "the prior minimum is lower",
        ),
        (
            {"prior_min_price_cents": 9996, "prior_max_price_cents": None},
            "no prior maximum",
        ),
        (
            {
                "base_price_cents": 9996,
                "discount_percent": 0,
                "prior_min_price_cents": 24990,
                "prior_max_price_cents": 30000,
                "target_price_cents": 10000,
            },
            "the price is not discounted",
        ),
    ],
)
def test_snapshots_outside_the_unified_rule_are_not_historical_lows(
    overrides: dict[str, Any], reason: str
) -> None:
    params: dict[str, Any] = {
        "final_price_cents": 9996,
        "discount_percent": 60,
        "target_price_cents": 20000,
        **overrides,
    }
    decision = _evaluate(**params)

    assert decision.should_alert is True, reason
    assert decision.is_historical_low is False, reason
