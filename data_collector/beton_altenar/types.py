"""Immutable normalized objects for the BETON/Altenar dry-run adapter."""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime
from decimal import Decimal
from typing import Any


@dataclass(frozen=True)
class NormalizedSelection:
    source_odd_id: str
    selection: str
    decimal_price: Decimal | None
    odd_status: int | str | None
    source_competitor_id: str | None = None

    @property
    def usable(self) -> bool:
        return self.odd_status == 0 and self.decimal_price is not None


@dataclass(frozen=True)
class NormalizedMarket:
    source_market_id: str
    source_type_id: str
    market_type: str
    line: Decimal | None
    selections: tuple[NormalizedSelection, ...] = ()
    variant: str | None = None

    @property
    def has_usable_odds(self) -> bool:
        return any(selection.usable for selection in self.selections)


@dataclass(frozen=True)
class NormalizedEvent:
    source_event_id: str
    source_ext_id: str | None
    kickoff: datetime | None
    source_category_id: str | None
    source_champ_id: str | None
    home_source_competitor_id: str | None
    away_source_competitor_id: str | None
    home_name: str | None
    away_name: str | None
    source_event_status: int | str | None
    raw_market_ids: tuple[str, ...]
    markets: tuple[NormalizedMarket, ...]
    raw_competitor_ids: tuple[str, ...]
    raw_competitor_names: tuple[str | None, ...] = ()
    source_category_name: str | None = None
    source_category_iso: str | None = None
    source_champ_name: str | None = None
    source_event_name: str | None = None
    source_parent_id: str | None = None
    source_code: str | None = None
    team_order_verified: bool = False
    source: str = "beton"
    provider: str = "altenar"


@dataclass
class ParseDiagnostics:
    raw_events: int = 0
    raw_markets: int = 0
    raw_odds: int = 0
    unknown_market_type_ids: dict[str, int] = field(default_factory=dict)
    unknown_odd_type_ids: dict[str, int] = field(default_factory=dict)
    odd_status_values: dict[str, int] = field(default_factory=dict)
    invalid_prices: int = 0
    duplicate_event_ids: int = 0
    duplicate_market_ids: int = 0
    duplicate_odd_ids: int = 0
    events_not_two_competitors: int = 0
    events_missing_kickoff: int = 0
    events_missing_markets: int = 0
    events_missing_competitor_metadata: int = 0
    events_unverified_team_order: int = 0
    missing_market_references: int = 0
    missing_odd_references: int = 0


@dataclass(frozen=True)
class ParseResult:
    events: tuple[NormalizedEvent, ...]
    diagnostics: ParseDiagnostics


@dataclass(frozen=True)
class FetchResult:
    endpoint_type: str
    payload: dict[str, Any]
    http_status: int | None
    cache_hit: bool
    elapsed_seconds: float


@dataclass(frozen=True)
class RequestRecord:
    request_number: int
    endpoint_type: str
    status: int | None
    elapsed_seconds: float
    retry_after: str | None = None
    error: str | None = None
