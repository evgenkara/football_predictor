"""Public provider-independent OddsContext API."""

from __future__ import annotations

from collections import defaultdict
from typing import Protocol, Sequence

from .domain import (
    CanonicalQuote,
    Cutoff,
    MarketId,
    OddsContext,
    ResolutionStatus,
)
from .normalization import MarketNormalizationError, normalize_market
from .router import DEFAULT_ROUTER_CONFIG, RouterConfig, route_market
from .snapshots import DEFAULT_CUTOFF_POLICY, CutoffPolicy, resolve_snapshot
from .taxonomy import ALL_V1_MARKETS


class OddsRepository(Protocol):
    def quotes_for_fixture(self, fixture_id: int | str) -> Sequence[CanonicalQuote]: ...


def _group_quotes(quotes: Sequence[CanonicalQuote]):
    grouped = defaultdict(list)
    for quote in quotes:
        grouped[(
            quote.market,
            quote.line,
            quote.provider,
            quote.bookmaker,
            quote.captured_at,
            quote.kickoff_at,
        )].append(quote)
    return grouped


def get_odds_context(
    fixture_id: int | str,
    cutoff: Cutoff | str = Cutoff.T24,
    required_markets: Sequence[MarketId | str] | None = None,
    *,
    repository: OddsRepository | None = None,
    router_config: RouterConfig = DEFAULT_ROUTER_CONFIG,
    cutoff_policy: CutoffPolicy = DEFAULT_CUTOFF_POLICY,
) -> OddsContext:
    """Resolve a canonical context without exposing physical providers.

    Supplying ``repository`` keeps the call fully offline.  The lazy default is
    the Django adapter and is the only ORM dependency in the call chain.
    """
    if repository is None:
        from .repository import DjangoOddsRepository
        repository = DjangoOddsRepository()

    cutoff = Cutoff(cutoff)
    requested = tuple(MarketId(value) for value in (required_markets or ALL_V1_MARKETS))
    raw_quotes = tuple(repository.quotes_for_fixture(fixture_id))
    by_market = defaultdict(list)
    warnings = []
    provider_seen = defaultdict(set)
    for key, group in _group_quotes(raw_quotes).items():
        try:
            normalized = normalize_market(group)
        except (MarketNormalizationError, ValueError) as exc:
            warnings.append(f"INVALID_ODDS:{key[0].value}:{key[2]}:{exc}")
            continue
        by_market[normalized.market].append(normalized)
        if normalized.identity is None or normalized.identity.is_safe:
            provider_seen[normalized.provider].add(normalized.market)

    routed = {}
    captured = []
    good = 0
    for market in requested:
        per_source = defaultdict(list)
        for candidate in by_market.get(market, ()): 
            per_source[(candidate.provider, candidate.bookmaker)].append(candidate)
        resolutions = [
            resolve_snapshot(rows, cutoff, policy=cutoff_policy)
            for rows in per_source.values()
        ]
        if resolutions:
            result = route_market(resolutions, config=router_config)
        else:
            result = route_market((resolve_snapshot((), cutoff, policy=cutoff_policy),), config=router_config)
        routed[market] = result
        status = result.resolution.status
        if status is ResolutionStatus.EXACT_OR_GOOD:
            good += 1
        elif status is not ResolutionStatus.MISSING:
            warnings.append(f"{status.value}:{market.value}:{result.resolution.reason}")
        if result.resolution.selected_captured_at is not None:
            captured.append(result.resolution.selected_captured_at)

    missing = tuple(
        market for market, result in routed.items()
        if result.resolution.status is not ResolutionStatus.EXACT_OR_GOOD
    )
    providers = {
        provider: tuple(sorted(markets, key=lambda value: value.value))
        for provider, markets in sorted(provider_seen.items())
    }
    return OddsContext(
        fixture_id=fixture_id,
        cutoff=cutoff,
        markets=routed,
        provider_coverage=providers,
        source_count=len(providers),
        completeness=(len(requested) - len(missing)) / len(requested) if requested else 1.0,
        quote_quality=good / len(requested) if requested else 1.0,
        captured_at_range=(min(captured), max(captured)) if captured else None,
        missing_markets=missing,
        warnings=tuple(sorted(set(warnings))),
    )
