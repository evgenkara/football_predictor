"""Aggregation helpers for the BETON/Altenar audit command."""

from __future__ import annotations

from collections import Counter
from decimal import Decimal

from .matcher import FixtureMatchResult, MatchClassification
from .types import NormalizedEvent, ParseDiagnostics


def combine_diagnostics(items: list[ParseDiagnostics]) -> dict:
    scalar_fields = (
        "raw_events", "raw_markets", "raw_odds", "invalid_prices",
        "duplicate_event_ids", "duplicate_market_ids", "duplicate_odd_ids",
        "events_not_two_competitors", "events_missing_kickoff", "events_missing_markets",
        "events_missing_competitor_metadata", "events_unverified_team_order",
        "missing_market_references", "missing_odd_references",
    )
    result = {field: sum(getattr(item, field) for item in items) for field in scalar_fields}
    for field in ("unknown_market_type_ids", "unknown_odd_type_ids", "odd_status_values"):
        counter = Counter()
        for item in items:
            counter.update(getattr(item, field))
        result[field] = dict(sorted(counter.items()))
    return result


def matching_summary(results: list[FixtureMatchResult]) -> dict:
    counts = Counter(result.classification for result in results)
    total = len(results)
    matched = counts[MatchClassification.MATCHED_HIGH_CONFIDENCE]
    return {
        "high_confidence": matched,
        "ambiguous": counts[MatchClassification.AMBIGUOUS],
        "unmatched": counts[MatchClassification.UNMATCHED],
        "coverage_pct": 100.0 * matched / total if total else 0.0,
    }


def market_coverage(results: list[FixtureMatchResult]) -> dict:
    matched_events = [
        result.event for result in results
        if result.classification == MatchClassification.MATCHED_HIGH_CONFIDENCE
    ]
    denominator = len(matched_events)

    def has(event: NormalizedEvent, market_type: str, line=None) -> bool:
        return any(
            market.market_type == market_type
            and (line is None or market.line == line)
            and market.has_usable_odds
            for market in event.markets
        )

    counts = {
        "1X2": sum(has(event, "1X2") for event in matched_events),
        "TOTAL": sum(has(event, "TOTAL") for event in matched_events),
        "OU_2.5": sum(has(event, "TOTAL", line=Decimal("2.5")) for event in matched_events),
        "BTTS": sum(has(event, "BTTS") for event in matched_events),
        "DOUBLE_CHANCE": sum(has(event, "DOUBLE_CHANCE") for event in matched_events),
        "DNB": sum(has(event, "DNB") for event in matched_events),
    }
    lines = Counter()
    for event in matched_events:
        for market in event.markets:
            if market.market_type == "TOTAL" and market.has_usable_odds:
                key = (
                    str(market.line)
                    if market.line in {Decimal("1.5"), Decimal("2.5"), Decimal("3.5")}
                    else "other"
                )
                lines[key] += 1
    return {
        "denominator": denominator,
        "counts": counts,
        "percentages": {
            key: 100.0 * value / denominator if denominator else 0.0
            for key, value in counts.items()
        },
        "totals_line_distribution": dict(sorted(lines.items())),
    }


def result_example(result: FixtureMatchResult) -> dict:
    fixture = result.fixture
    evidence = result.candidates[0] if result.candidates else None
    return {
        "classification": result.classification,
        "reason": result.reason,
        "beton_event_id": result.event.source_event_id,
        "beton_event": result.event.source_event_name,
        "beton_kickoff": result.event.kickoff.isoformat() if result.event.kickoff else None,
        "api_match_id": fixture.match_id if fixture else None,
        "api_football_fixture_id": fixture.api_football_fixture_id if fixture else None,
        "api_fixture": f"{fixture.home_name} vs. {fixture.away_name}" if fixture else None,
        "league": fixture.league_name if fixture else result.event.source_champ_name,
        "kickoff_delta_seconds": evidence.kickoff_delta_seconds if evidence else None,
        "markets": sorted({market.market_type for market in result.event.markets}),
        "candidate_match_ids": [candidate.fixture.match_id for candidate in result.candidates],
    }
