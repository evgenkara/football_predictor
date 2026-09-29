"""Pure coverage and model-readiness telemetry."""

from __future__ import annotations

from collections import Counter
from dataclasses import dataclass
from enum import StrEnum
from typing import Iterable, Mapping

from .domain import MarketId, OddsContext, ResolutionStatus
from .taxonomy import CORE_3, FULL_V1, GOAL_MARKETS


class CoverageFailure(StrEnum):
    NO_PROVIDER_EVENT = "NO_PROVIDER_EVENT"
    UNMATCHED_FIXTURE = "UNMATCHED_FIXTURE"
    AMBIGUOUS_FIXTURE = "AMBIGUOUS_FIXTURE"
    MISSING_MARKET = "MISSING_MARKET"
    INCOMPLETE_MARKET = "INCOMPLETE_MARKET"
    STALE_QUOTE = "STALE_QUOTE"
    INVALID_ODDS = "INVALID_ODDS"
    PROVIDER_ERROR = "PROVIDER_ERROR"
    UNSUPPORTED_MARKET = "UNSUPPORTED_MARKET"
    NO_SAFE_IDENTITY = "NO_SAFE_IDENTITY"


@dataclass(frozen=True)
class ModelOddsRequirement:
    required: frozenset[MarketId]
    optional: frozenset[MarketId] = frozenset()
    evidence: str = ""


MODEL_ODDS_REQUIREMENTS = {
    "V091-modernization": ModelOddsRequirement(
        required=frozenset(),
        optional=frozenset((MarketId.MATCH_WINNER_1X2,)),
        evidence="V091 currently has no market feature; 1X2 is the additive modernization input.",
    ),
    "M10-v2": ModelOddsRequirement(
        required=frozenset((MarketId.MATCH_WINNER_1X2,)),
        evidence="M10R consumes outcome odds and market_probability as a fixed logit offset.",
    ),
    "M7-v2": ModelOddsRequirement(
        required=frozenset((MarketId.MATCH_WINNER_1X2,)),
        evidence="M7 candidate rows require odds, market_probability, rank and favorite state.",
    ),
    "M17-next": ModelOddsRequirement(
        required=frozenset((MarketId.MATCH_WINNER_1X2, MarketId.TOTAL_GOALS_25)),
        optional=frozenset((MarketId.BTTS,)),
        evidence="Current M17 audit includes 1X2 and OU2.5 candidate families; BTTS is explicitly absent.",
    ),
    "GoalDist-v2": ModelOddsRequirement(
        required=frozenset((
            MarketId.MATCH_WINNER_1X2,
            MarketId.TOTAL_GOALS_15,
            MarketId.TOTAL_GOALS_25,
            MarketId.TOTAL_GOALS_35,
            MarketId.BTTS,
        )),
        evidence="M16F reconstructs from coherent OU1.5/2.5/3.5, BTTS and 1X2 direction.",
    ),
}


def _available(context: OddsContext) -> frozenset[MarketId]:
    return frozenset(
        market for market, routed in context.markets.items()
        if routed.resolution.status is ResolutionStatus.EXACT_OR_GOOD
    )


def failure_reasons(context: OddsContext, market: MarketId) -> tuple[CoverageFailure, ...]:
    routed = context.markets.get(market)
    if routed is None or routed.resolution.status is ResolutionStatus.MISSING:
        if any(warning.startswith(f"INVALID_ODDS:{market.value}:") for warning in context.warnings):
            return (CoverageFailure.INVALID_ODDS,)
        if context.source_count == 0:
            return (CoverageFailure.NO_PROVIDER_EVENT,)
        return (CoverageFailure.MISSING_MARKET,)
    return {
        ResolutionStatus.PARTIAL: (CoverageFailure.INCOMPLETE_MARKET,),
        ResolutionStatus.STALE: (CoverageFailure.STALE_QUOTE,),
        ResolutionStatus.INVALID: (CoverageFailure.INVALID_ODDS,),
        ResolutionStatus.AMBIGUOUS_IDENTITY: (
            CoverageFailure.AMBIGUOUS_FIXTURE,
            CoverageFailure.NO_SAFE_IDENTITY,
        ),
    }.get(routed.resolution.status, ())


def model_ready(available: frozenset[MarketId], requirement: ModelOddsRequirement) -> bool:
    if not requirement.required.issubset(available):
        return False
    # A purely optional contract is "odds ready" only when at least one
    # optional market is usable; this avoids reporting every fixture as ready.
    return not requirement.optional or bool(requirement.optional & available)


def coverage_report(
    contexts: Iterable[OddsContext],
    *,
    requirements: Mapping[str, ModelOddsRequirement] = MODEL_ODDS_REQUIREMENTS,
) -> dict:
    rows = tuple(contexts)
    total = len(rows)
    market_counts = Counter()
    combination_counts = Counter()
    model_counts = Counter()
    failure_counts = Counter()
    uncovered = []
    any_source = 0
    provider_counts = Counter()

    for context in rows:
        available = _available(context)
        if context.source_count:
            any_source += 1
        for provider in context.provider_coverage:
            provider_counts[provider] += 1
        for market in MarketId:
            if market in available:
                market_counts[market.value] += 1
            else:
                reasons = failure_reasons(context, market)
                for reason in reasons:
                    failure_counts[reason.value] += 1
                uncovered.append({
                    "fixture_id": context.fixture_id,
                    "market": market.value,
                    "reasons": [reason.value for reason in reasons],
                })
        for label, markets in (("CORE_3", CORE_3), ("GOAL_MARKETS", GOAL_MARKETS), ("FULL_V1", FULL_V1)):
            if markets.issubset(available):
                combination_counts[label] += 1
        for model, requirement in requirements.items():
            if model_ready(available, requirement):
                model_counts[model] += 1

    def metric(count):
        return {"count": count, "percentage": round(100.0 * count / total, 3) if total else 0.0}

    return {
        "schema_version": "magicscore_odds_coverage_v1",
        "total_fixtures": total,
        "any_source": metric(any_source),
        "provider_coverage": {
            provider: metric(count) for provider, count in sorted(provider_counts.items())
        },
        "markets": {market.value: metric(market_counts[market.value]) for market in MarketId},
        "combinations": {label: metric(combination_counts[label]) for label in ("CORE_3", "GOAL_MARKETS", "FULL_V1")},
        "model_readiness": {model: metric(model_counts[model]) for model in requirements},
        # Failure events are fixture/market opportunities, not fixtures.  Use
        # that denominator so percentages remain meaningful and <= 100%.
        "failure_reasons": {
            reason.value: {
                "count": failure_counts[reason.value],
                "percentage": round(
                    100.0 * failure_counts[reason.value] / (total * len(MarketId)), 3
                ) if total else 0.0,
            }
            for reason in CoverageFailure
        },
        "uncovered": uncovered,
    }
