"""Explainable multi-source canonical market routing."""

from __future__ import annotations

import logging
from dataclasses import dataclass

from .domain import ResolutionStatus, RoutedMarket, RoutingMetadata, SnapshotResolution


logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class RouterConfig:
    provider_preference: tuple[str, ...] = ("api_football", "beton_altenar", "oddspapi")

    def preference(self, provider: str | None) -> int:
        try:
            return self.provider_preference.index(provider or "")
        except ValueError:
            return len(self.provider_preference)


DEFAULT_ROUTER_CONFIG = RouterConfig()


def _rank(resolution: SnapshotResolution, config: RouterConfig) -> tuple:
    market = resolution.market
    identity_confidence = (
        market.identity.confidence
        if market is not None and market.identity is not None and market.identity.confidence is not None
        else 1.0
    )
    status_rank = {
        ResolutionStatus.EXACT_OR_GOOD: 0,
        ResolutionStatus.STALE: 1,
        ResolutionStatus.PARTIAL: 2,
    }.get(resolution.status, 9)
    return (
        -identity_confidence,
        0 if market is not None and market.complete else 1,
        status_rank,
        resolution.age_from_target_seconds if resolution.age_from_target_seconds is not None else float("inf"),
        config.preference(resolution.provider),
        resolution.provider or "",
        market.bookmaker if market is not None and market.bookmaker else "",
    )


def route_market(
    resolutions: list[SnapshotResolution] | tuple[SnapshotResolution, ...],
    *,
    config: RouterConfig = DEFAULT_ROUTER_CONFIG,
) -> RoutedMarket:
    usable = [
        row for row in resolutions
        if row.market is not None and row.status in {
            ResolutionStatus.EXACT_OR_GOOD,
            ResolutionStatus.STALE,
            ResolutionStatus.PARTIAL,
        }
    ]
    if not usable:
        resolution = resolutions[0] if resolutions else SnapshotResolution(
            requested_cutoff=None,  # type: ignore[arg-type]
            status=ResolutionStatus.MISSING,
            market=None,
            selected_captured_at=None,
            actual_seconds_to_kickoff=None,
            age_from_target_seconds=None,
            provider=None,
            completeness=0.0,
            reason="no source candidates",
        )
        return RoutedMarket(
            resolution=resolution,
            routing=RoutingMetadata(None, (), "no usable safe source", False),
        )

    ranked = sorted(usable, key=lambda row: _rank(row, config))
    chosen = ranked[0]
    alternates = tuple(dict.fromkeys(
        row.provider for row in ranked[1:] if row.provider and row.provider != chosen.provider
    ))
    fallback = config.preference(chosen.provider) > 0
    reason = (
        "ranked by safe identity confidence, completeness, cutoff quality, "
        "freshness, then configured provider preference"
    )
    logger.debug(
        "canonical odds provider selected",
        extra={
            "odds_provider": chosen.provider,
            "odds_fallback_used": fallback,
            "odds_resolution_status": chosen.status.value,
            "odds_alternate_providers": alternates,
        },
    )
    return RoutedMarket(
        resolution=chosen,
        routing=RoutingMetadata(chosen.provider, alternates, reason, fallback),
    )
