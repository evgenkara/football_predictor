from datetime import datetime, timedelta, timezone

import pytest

from predictions.services.odds_foundation.context import get_odds_context
from predictions.services.odds_foundation.coverage import coverage_report
from predictions.services.odds_foundation.domain import (
    CanonicalQuote,
    Cutoff,
    IdentityClass,
    IdentityResolution,
    MarketId,
    QuoteStatus,
    ResolutionStatus,
    SelectionId,
)
from predictions.services.odds_foundation.normalization import (
    MarketNormalizationError,
    normalize_market,
)
from predictions.services.odds_foundation.providers import api_football_quotes
from predictions.services.odds_foundation.providers import beton_altenar_quotes
from predictions.services.odds_foundation.repository import InMemoryOddsRepository
from predictions.services.odds_foundation.router import RouterConfig, route_market
from predictions.services.odds_foundation.snapshots import resolve_snapshot


KICKOFF = datetime(2026, 10, 1, 18, tzinfo=timezone.utc)
SAFE = IdentityResolution(1, "provider-1", IdentityClass.SAFE, 0.99, "TEST")


SELECTIONS = {
    MarketId.MATCH_WINNER_1X2: (SelectionId.HOME, SelectionId.DRAW, SelectionId.AWAY),
    MarketId.TOTAL_GOALS_15: (SelectionId.OVER, SelectionId.UNDER),
    MarketId.TOTAL_GOALS_25: (SelectionId.OVER, SelectionId.UNDER),
    MarketId.TOTAL_GOALS_35: (SelectionId.OVER, SelectionId.UNDER),
    MarketId.BTTS: (SelectionId.YES, SelectionId.NO),
    MarketId.DOUBLE_CHANCE: (SelectionId.HOME_DRAW, SelectionId.DRAW_AWAY, SelectionId.HOME_AWAY),
    MarketId.ASIAN_HANDICAP: (SelectionId.HOME, SelectionId.AWAY),
}


def quotes(
    market=MarketId.MATCH_WINNER_1X2,
    *,
    hours=24,
    provider="api_football",
    bookmaker="book",
    selections=None,
    odds=None,
    line=None,
    identity=SAFE,
    status=QuoteStatus.ACTIVE,
):
    selections = selections or SELECTIONS[market]
    odds = odds or [2.0 + index for index in range(len(selections))]
    if line is None:
        line = {
            MarketId.TOTAL_GOALS_15: 1.5,
            MarketId.TOTAL_GOALS_25: 2.5,
            MarketId.TOTAL_GOALS_35: 3.5,
            MarketId.ASIAN_HANDICAP: -0.5,
        }.get(market)
    return tuple(CanonicalQuote(
        fixture_id=1,
        market=market,
        selection=selection,
        line=line,
        decimal_odds=price,
        provider=provider,
        bookmaker=bookmaker,
        captured_at=KICKOFF - timedelta(hours=hours),
        kickoff_at=KICKOFF,
        status=status,
        identity=identity,
        raw_provenance={"test": True},
    ) for selection, price in zip(selections, odds))


def market(*args, **kwargs):
    return normalize_market(quotes(*args, **kwargs))


def test_1x2_normalization_preserves_implied_and_no_vig():
    result = market(odds=(2.0, 3.0, 4.0))
    assert result.complete
    assert result.overround == pytest.approx(1 / 2 + 1 / 3 + 1 / 4)
    assert sum(value for value in result.probabilities.values() if value is not None) == pytest.approx(1.0)
    assert result.quotes[0].implied_probability is not None


def test_two_way_normalization():
    result = market(MarketId.BTTS, odds=(1.8, 2.1))
    assert result.probabilities[SelectionId.YES] == pytest.approx((1 / 1.8) / (1 / 1.8 + 1 / 2.1))
    assert sum(result.probabilities.values()) == pytest.approx(1.0)


def test_total_line_identity_is_enforced():
    with pytest.raises(MarketNormalizationError, match="does not match"):
        market(MarketId.TOTAL_GOALS_25, line=3.5)


def test_btts_identity_rejects_wrong_selections():
    result = market(MarketId.BTTS, selections=(SelectionId.YES, SelectionId.HOME))
    assert not result.complete
    assert all(quote.no_vig_probability is None for quote in result.quotes)


def test_asian_home_line_is_preserved():
    result = market(MarketId.ASIAN_HANDICAP, line=-1.25, odds=(1.91, 1.99))
    assert result.line == -1.25
    assert {quote.selection for quote in result.quotes} == {SelectionId.HOME, SelectionId.AWAY}


def test_double_chance_is_complete_but_not_falsely_no_vig():
    result = market(MarketId.DOUBLE_CHANCE, odds=(1.3, 1.4, 1.5))
    assert result.complete
    assert result.overround is None
    assert all(quote.no_vig_probability is None for quote in result.quotes)


@pytest.mark.parametrize("value", [1.0, 0.9, float("nan"), float("inf")])
def test_invalid_odds_rejected(value):
    with pytest.raises(ValueError, match="decimal_odds"):
        quotes(odds=(value, 3.0, 4.0))


def test_incomplete_market_never_gets_no_vig():
    result = market(selections=(SelectionId.HOME, SelectionId.AWAY), odds=(2.0, 3.0))
    assert not result.complete
    assert all(quote.no_vig_probability is None for quote in result.quotes)


def test_t24_resolution_never_looks_forward():
    result = resolve_snapshot((market(hours=23), market(hours=25)), Cutoff.T24)
    assert result.status is ResolutionStatus.EXACT_OR_GOOD
    assert result.actual_seconds_to_kickoff == 25 * 3600


def test_t6_resolution():
    result = resolve_snapshot((market(hours=6.25), market(hours=8)), Cutoff.T6)
    assert result.actual_seconds_to_kickoff == 6.25 * 3600


def test_close_is_latest_strictly_pre_match():
    result = resolve_snapshot((market(hours=1), market(hours=0.1)), Cutoff.CLOSE)
    assert result.actual_seconds_to_kickoff == pytest.approx(360)


def test_stale_quote_is_explicit():
    result = resolve_snapshot((market(hours=40),), Cutoff.T24)
    assert result.status is ResolutionStatus.STALE
    assert result.age_from_target_seconds == 16 * 3600


def test_missing_quote_behavior():
    assert resolve_snapshot((), Cutoff.T24).status is ResolutionStatus.MISSING


def test_resolution_is_deterministic_across_input_order():
    first = market(hours=25, provider="z")
    second = market(hours=25, provider="a")
    assert resolve_snapshot((first, second), Cutoff.T24).provider == "a"
    assert resolve_snapshot((second, first), Cutoff.T24).provider == "a"


def test_router_prefers_complete_source_over_partial():
    complete = resolve_snapshot((market(provider="secondary"),), Cutoff.T24)
    partial = resolve_snapshot((market(provider="primary", selections=(SelectionId.HOME,), odds=(2.0,)),), Cutoff.T24)
    routed = route_market((partial, complete), config=RouterConfig(("primary", "secondary")))
    assert routed.routing.chosen_provider == "secondary"


def test_router_falls_back_when_primary_missing():
    secondary = resolve_snapshot((market(provider="secondary"),), Cutoff.T24)
    routed = route_market((secondary,), config=RouterConfig(("primary", "secondary")))
    assert routed.routing.chosen_provider == "secondary"
    assert routed.routing.fallback_used


def test_router_prefers_fresher_equivalent_source():
    old = resolve_snapshot((market(hours=27, provider="primary"),), Cutoff.T24)
    fresh = resolve_snapshot((market(hours=25, provider="secondary"),), Cutoff.T24)
    assert route_market((old, fresh)).routing.chosen_provider == "secondary"


def test_ambiguous_identity_is_rejected():
    ambiguous = IdentityResolution(None, "x", IdentityClass.AMBIGUOUS, None, "TEST")
    result = resolve_snapshot((market(identity=ambiguous),), Cutoff.T24)
    assert result.status is ResolutionStatus.AMBIGUOUS_IDENTITY
    assert result.market is None


def test_complete_context_retains_provenance_and_no_vig():
    all_quotes = quotes() + quotes(MarketId.BTTS)
    context = get_odds_context(
        1,
        required_markets=(MarketId.MATCH_WINNER_1X2, MarketId.BTTS),
        repository=InMemoryOddsRepository(all_quotes),
    )
    assert context.completeness == 1.0
    selected = context.markets[MarketId.MATCH_WINNER_1X2].resolution.market
    assert selected is not None
    assert sum(selected.probabilities.values()) == pytest.approx(1.0)
    assert selected.quotes[0].raw_provenance["test"] is True


def test_partial_context_and_missing_required_market():
    context = get_odds_context(
        1,
        required_markets=(MarketId.MATCH_WINNER_1X2, MarketId.BTTS),
        repository=InMemoryOddsRepository(quotes()),
    )
    assert context.completeness == 0.5
    assert context.missing_markets == (MarketId.BTTS,)


def test_coverage_percentages_combinations_model_readiness_and_reasons():
    complete_quotes = ()
    for market_id in MarketId:
        complete_quotes += quotes(market_id)
    complete = get_odds_context(1, repository=InMemoryOddsRepository(complete_quotes))
    missing = get_odds_context(2, repository=InMemoryOddsRepository(()))
    report = coverage_report((complete, missing))
    assert report["markets"]["MATCH_WINNER_1X2"] == {"count": 1, "percentage": 50.0}
    assert report["provider_coverage"]["api_football"]["count"] == 1
    assert report["combinations"]["CORE_3"]["count"] == 1
    assert report["model_readiness"]["GoalDist-v2"]["count"] == 1
    assert report["failure_reasons"]["NO_PROVIDER_EVENT"]["count"] == len(MarketId)
    assert report["uncovered"][0]["reasons"] == ["NO_PROVIDER_EVENT"]


def test_api_football_provider_normalization_supported_markets():
    raw = {"response": [{"bookmakers": [{"id": 1, "name": "Example", "bets": [
        {"id": 1, "name": "Match Winner", "values": [
            {"value": "Home", "odd": "2.0"},
            {"value": "Draw", "odd": "3.0"},
            {"value": "Away", "odd": "4.0"},
        ]},
        {"id": 5, "name": "Goals Over/Under", "values": [
            {"value": "Over 2.5", "odd": "1.9"},
            {"value": "Under 2.5", "odd": "1.95"},
        ]},
        {"id": 8, "name": "Both Teams Score", "values": [
            {"value": "Yes", "odd": "1.8"},
            {"value": "No", "odd": "2.0"},
        ]},
    ]}]}]}
    result = api_football_quotes(
        fixture_id=1,
        provider_fixture_id="99",
        kickoff_at=KICKOFF,
        captured_at=KICKOFF - timedelta(hours=24),
        raw_data=raw,
    )
    assert len(result) == 7
    assert {quote.market for quote in result} == {
        MarketId.MATCH_WINNER_1X2, MarketId.TOTAL_GOALS_25, MarketId.BTTS,
    }


def test_beton_adapter_reuses_safe_identity_and_preserves_provenance():
    from decimal import Decimal
    from types import SimpleNamespace

    raw_market = SimpleNamespace(
        market_type="BTTS",
        line=None,
        source_market_id="m1",
        source_type_id="29",
        selections=(
            SimpleNamespace(selection="YES", decimal_price=Decimal("1.80"), odd_status=0, source_odd_id="o1"),
            SimpleNamespace(selection="NO", decimal_price=Decimal("2.05"), odd_status=0, source_odd_id="o2"),
        ),
    )
    event = SimpleNamespace(source_event_id="e1", kickoff=KICKOFF, markets=(raw_market,))
    result = beton_altenar_quotes(
        event=event,
        captured_at=KICKOFF - timedelta(hours=24),
        identity=SAFE,
    )
    assert len(result) == 2
    assert result[0].provider == "beton_altenar"
    assert result[0].provider_market_id == "m1"
