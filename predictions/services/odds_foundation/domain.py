"""Typed canonical odds contract with no framework dependencies."""

from __future__ import annotations

import math
from dataclasses import dataclass, field, replace
from datetime import datetime
from enum import StrEnum
from types import MappingProxyType
from typing import Any, Mapping


class MarketId(StrEnum):
    MATCH_WINNER_1X2 = "MATCH_WINNER_1X2"
    TOTAL_GOALS_15 = "TOTAL_GOALS_15"
    TOTAL_GOALS_25 = "TOTAL_GOALS_25"
    TOTAL_GOALS_35 = "TOTAL_GOALS_35"
    BTTS = "BTTS"
    DOUBLE_CHANCE = "DOUBLE_CHANCE"
    ASIAN_HANDICAP = "ASIAN_HANDICAP"


class SelectionId(StrEnum):
    HOME = "HOME"
    DRAW = "DRAW"
    AWAY = "AWAY"
    YES = "YES"
    NO = "NO"
    OVER = "OVER"
    UNDER = "UNDER"
    HOME_DRAW = "HOME_DRAW"
    DRAW_AWAY = "DRAW_AWAY"
    HOME_AWAY = "HOME_AWAY"


class Cutoff(StrEnum):
    T24 = "T24"
    T12 = "T12"
    T6 = "T6"
    T3 = "T3"
    T1 = "T1"
    CLOSE = "CLOSE"


class QuoteStatus(StrEnum):
    ACTIVE = "ACTIVE"
    SUSPENDED = "SUSPENDED"
    UNKNOWN = "UNKNOWN"


class ResolutionStatus(StrEnum):
    EXACT_OR_GOOD = "EXACT_OR_GOOD"
    STALE = "STALE"
    PARTIAL = "PARTIAL"
    MISSING = "MISSING"
    AMBIGUOUS_IDENTITY = "AMBIGUOUS_IDENTITY"
    INVALID = "INVALID"


class IdentityClass(StrEnum):
    SAFE = "SAFE"
    REVIEW = "REVIEW"
    AMBIGUOUS = "AMBIGUOUS"
    UNMATCHED = "UNMATCHED"


@dataclass(frozen=True)
class IdentityResolution:
    canonical_fixture_id: int | str | None
    provider_fixture_id: str | None
    classification: IdentityClass
    confidence: float | None
    method: str
    evidence: Mapping[str, Any] = field(default_factory=dict)

    @property
    def is_safe(self) -> bool:
        return (
            self.classification is IdentityClass.SAFE
            and self.canonical_fixture_id is not None
            and self.confidence is not None
            and math.isfinite(self.confidence)
            and 0.0 <= self.confidence <= 1.0
        )


@dataclass(frozen=True)
class CanonicalQuote:
    """One provider selection at one immutable capture time.

    ``line`` is null except totals and Asian handicap.  For Asian handicap it
    is the HOME handicap for the paired market; ``selection`` identifies the
    quoted side.  Provider-native identifiers are provenance only.
    """

    fixture_id: int | str
    market: MarketId
    selection: SelectionId
    line: float | None
    decimal_odds: float
    provider: str
    bookmaker: str | None
    captured_at: datetime
    kickoff_at: datetime
    status: QuoteStatus = QuoteStatus.UNKNOWN
    provider_event_id: str | None = None
    provider_market_id: str | None = None
    provider_selection_id: str | None = None
    identity: IdentityResolution | None = None
    implied_probability: float | None = None
    no_vig_probability: float | None = None
    raw_provenance: Mapping[str, Any] = field(default_factory=dict)

    def __post_init__(self) -> None:
        if not isinstance(self.market, MarketId):
            object.__setattr__(self, "market", MarketId(self.market))
        if not isinstance(self.selection, SelectionId):
            object.__setattr__(self, "selection", SelectionId(self.selection))
        if not isinstance(self.status, QuoteStatus):
            object.__setattr__(self, "status", QuoteStatus(self.status))
        if self.captured_at.tzinfo is None or self.kickoff_at.tzinfo is None:
            raise ValueError("captured_at and kickoff_at must be timezone-aware")
        odds = float(self.decimal_odds)
        if not math.isfinite(odds) or odds <= 1.0:
            raise ValueError("decimal_odds must be finite and > 1.0")
        object.__setattr__(self, "decimal_odds", odds)
        if self.line is not None:
            line = float(self.line)
            if not math.isfinite(line):
                raise ValueError("line must be finite")
            object.__setattr__(self, "line", line)
        object.__setattr__(self, "raw_provenance", MappingProxyType(dict(self.raw_provenance)))

    @property
    def seconds_to_kickoff(self) -> float:
        return (self.kickoff_at - self.captured_at).total_seconds()

    @property
    def quote_age_seconds(self) -> float:
        return self.seconds_to_kickoff


@dataclass(frozen=True)
class CanonicalMarket:
    fixture_id: int | str
    market: MarketId
    line: float | None
    provider: str
    bookmaker: str | None
    captured_at: datetime
    kickoff_at: datetime
    quotes: tuple[CanonicalQuote, ...]
    complete: bool
    valid: bool
    overround: float | None

    @property
    def probabilities(self) -> Mapping[SelectionId, float | None]:
        return MappingProxyType({q.selection: q.no_vig_probability for q in self.quotes})

    @property
    def decimal_odds(self) -> Mapping[SelectionId, float]:
        return MappingProxyType({q.selection: q.decimal_odds for q in self.quotes})

    @property
    def identity(self) -> IdentityResolution | None:
        return self.quotes[0].identity if self.quotes else None


@dataclass(frozen=True)
class SnapshotResolution:
    requested_cutoff: Cutoff
    status: ResolutionStatus
    market: CanonicalMarket | None
    selected_captured_at: datetime | None
    actual_seconds_to_kickoff: float | None
    age_from_target_seconds: float | None
    provider: str | None
    completeness: float
    reason: str


@dataclass(frozen=True)
class RoutingMetadata:
    chosen_provider: str | None
    alternate_providers: tuple[str, ...]
    routing_reason: str
    fallback_used: bool


@dataclass(frozen=True)
class RoutedMarket:
    resolution: SnapshotResolution
    routing: RoutingMetadata


@dataclass(frozen=True)
class OddsContext:
    fixture_id: int | str
    cutoff: Cutoff
    markets: Mapping[MarketId, RoutedMarket]
    provider_coverage: Mapping[str, tuple[MarketId, ...]]
    source_count: int
    completeness: float
    quote_quality: float
    captured_at_range: tuple[datetime, datetime] | None
    missing_markets: tuple[MarketId, ...]
    warnings: tuple[str, ...]

    def __post_init__(self) -> None:
        object.__setattr__(self, "markets", MappingProxyType(dict(self.markets)))
        object.__setattr__(self, "provider_coverage", MappingProxyType(dict(self.provider_coverage)))


def quote_with_probabilities(
    quote: CanonicalQuote,
    *,
    implied: float,
    no_vig: float | None,
) -> CanonicalQuote:
    return replace(quote, implied_probability=implied, no_vig_probability=no_vig)
