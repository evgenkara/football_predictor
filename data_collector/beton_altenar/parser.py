"""Pure Altenar response parser. It performs no I/O and no persistence."""

from __future__ import annotations

import re
import unicodedata
import logging

from collections import Counter
from datetime import datetime
from decimal import Decimal, InvalidOperation
from typing import Any

from django.utils import timezone

from .types import (
    NormalizedEvent,
    NormalizedMarket,
    NormalizedSelection,
    ParseDiagnostics,
    ParseResult,
)


logger = logging.getLogger(__name__)


MARKET_TYPES = {
    "1": "1X2",
    "18": "TOTAL",
    "29": "BTTS",
    "10": "DOUBLE_CHANCE",
    "11": "DNB",
}

SELECTION_TYPES = {
    "1": {"1": "HOME", "2": "DRAW", "3": "AWAY"},
    "18": {"12": "OVER", "13": "UNDER"},
    "29": {"74": "YES", "76": "NO"},
    "10": {"9": "1X", "10": "12", "11": "X2"},
    "11": {"1": "HOME", "3": "AWAY"},
}


def _identifier(value: Any) -> str | None:
    return None if value is None else str(value)


def _increment(mapping: dict[str, int], key: Any) -> None:
    normalized = "null" if key is None else str(key)
    mapping[normalized] = mapping.get(normalized, 0) + 1


def _datetime(value: Any) -> datetime | None:
    if not value:
        return None
    try:
        parsed = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    except (TypeError, ValueError):
        return None
    return parsed if timezone.is_aware(parsed) else timezone.make_aware(parsed)


def _decimal(value: Any, *, greater_than_one: bool = False) -> Decimal | None:
    try:
        parsed = Decimal(str(value))
    except (InvalidOperation, TypeError, ValueError):
        return None
    if not parsed.is_finite() or (greater_than_one and parsed <= 1):
        return None
    return parsed


def _name_key(value: Any) -> str:
    text = unicodedata.normalize("NFKC", str(value or "")).casefold()
    text = text.replace("’", "'").replace("`", "'")
    return " ".join(re.sub(r"[^\w]+", " ", text, flags=re.UNICODE).split())


def _event_name_sides(value: Any) -> tuple[str, str] | None:
    text = str(value or "").strip()
    # Observed BETON football events use "Team A vs. Team B". Do not infer
    # ordering from a generic hyphen because club names may contain one.
    sides = re.split(r"\s+vs\.?\s+", text, maxsplit=1, flags=re.IGNORECASE)
    if len(sides) != 2 or not all(side.strip() for side in sides):
        return None
    return sides[0].strip(), sides[1].strip()


def _index(
    rows: Any,
    diagnostics: ParseDiagnostics,
    duplicate_field: str | None = None,
) -> dict[str, dict]:
    result: dict[str, dict] = {}
    if not isinstance(rows, list):
        return result
    for row in rows:
        if not isinstance(row, dict) or row.get("id") is None:
            continue
        key = str(row["id"])
        if key in result and duplicate_field:
            setattr(diagnostics, duplicate_field, getattr(diagnostics, duplicate_field) + 1)
        result[key] = row
    return result


class BetonAltenarParser:
    def normalize_response(self, payload: dict[str, Any]) -> ParseResult:
        if not isinstance(payload, dict):
            raise ValueError("Altenar response must be a JSON object")

        diagnostics = ParseDiagnostics(
            raw_events=len(payload.get("events", [])) if isinstance(payload.get("events"), list) else 0,
            raw_markets=len(payload.get("markets", [])) if isinstance(payload.get("markets"), list) else 0,
            raw_odds=len(payload.get("odds", [])) if isinstance(payload.get("odds"), list) else 0,
        )
        markets = _index(payload.get("markets"), diagnostics, "duplicate_market_ids")
        odds = _index(payload.get("odds"), diagnostics, "duplicate_odd_ids")
        competitors = _index(payload.get("competitors"), diagnostics)
        categories = _index(payload.get("categories"), diagnostics)
        champs = _index(payload.get("champs"), diagnostics)

        seen_event_ids: set[str] = set()
        events: list[NormalizedEvent] = []
        raw_events = payload.get("events") if isinstance(payload.get("events"), list) else []
        for raw_event in raw_events:
            if not isinstance(raw_event, dict) or raw_event.get("id") is None:
                continue
            event_id = str(raw_event["id"])
            if event_id in seen_event_ids:
                diagnostics.duplicate_event_ids += 1
            seen_event_ids.add(event_id)

            competitor_ids = tuple(str(value) for value in (raw_event.get("competitorIds") or []))
            market_ids = tuple(str(value) for value in (raw_event.get("marketIds") or []))
            if len(competitor_ids) != 2:
                diagnostics.events_not_two_competitors += 1
            if not market_ids:
                diagnostics.events_missing_markets += 1

            competitor_rows = [competitors.get(value) for value in competitor_ids]
            if any(row is None for row in competitor_rows):
                diagnostics.events_missing_competitor_metadata += 1
            competitor_names = [
                str(row.get("name")) if row and row.get("name") is not None else None
                for row in competitor_rows
            ]
            name_sides = _event_name_sides(raw_event.get("name"))
            order_verified = bool(
                len(competitor_names) == 2
                and all(competitor_names)
                and name_sides
                and _name_key(competitor_names[0]) == _name_key(name_sides[0])
                and _name_key(competitor_names[1]) == _name_key(name_sides[1])
            )
            if not order_verified:
                diagnostics.events_unverified_team_order += 1

            normalized_markets: list[NormalizedMarket] = []
            for market_id in market_ids:
                raw_market = markets.get(market_id)
                if raw_market is None:
                    diagnostics.missing_market_references += 1
                    continue
                type_id = str(raw_market.get("typeId"))
                market_type = MARKET_TYPES.get(type_id)
                if market_type is None:
                    _increment(diagnostics.unknown_market_type_ids, type_id)
                    market_type = f"UNKNOWN:{type_id}"
                line = _decimal(raw_market.get("sv")) if type_id == "18" else None

                normalized_selections: list[NormalizedSelection] = []
                for odd_id in (raw_market.get("oddIds") or []):
                    odd_key = str(odd_id)
                    raw_odd = odds.get(odd_key)
                    if raw_odd is None:
                        diagnostics.missing_odd_references += 1
                        continue
                    odd_type_id = str(raw_odd.get("typeId"))
                    selection = SELECTION_TYPES.get(type_id, {}).get(odd_type_id)
                    if selection is None:
                        _increment(diagnostics.unknown_odd_type_ids, odd_type_id)
                        selection = f"UNKNOWN:{odd_type_id}"
                    status = raw_odd.get("oddStatus")
                    _increment(diagnostics.odd_status_values, status)
                    price = _decimal(raw_odd.get("price"), greater_than_one=True)
                    if price is None:
                        diagnostics.invalid_prices += 1
                    normalized_selections.append(NormalizedSelection(
                        source_odd_id=odd_key,
                        selection=selection,
                        decimal_price=price,
                        odd_status=status,
                        source_competitor_id=_identifier(raw_odd.get("competitorId")),
                    ))
                normalized_markets.append(NormalizedMarket(
                    source_market_id=market_id,
                    source_type_id=type_id,
                    market_type=market_type,
                    line=line,
                    selections=tuple(normalized_selections),
                    variant=_identifier(raw_market.get("variant")),
                ))

            kickoff = _datetime(raw_event.get("startDate"))
            if kickoff is None:
                diagnostics.events_missing_kickoff += 1
            category_id = _identifier(raw_event.get("catId"))
            champ_id = _identifier(raw_event.get("champId"))
            category = categories.get(category_id) if category_id else None
            champ = champs.get(champ_id) if champ_id else None
            events.append(NormalizedEvent(
                source_event_id=event_id,
                source_ext_id=_identifier(raw_event.get("extId")),
                kickoff=kickoff,
                source_category_id=category_id,
                source_champ_id=champ_id,
                home_source_competitor_id=competitor_ids[0] if order_verified else None,
                away_source_competitor_id=competitor_ids[1] if order_verified else None,
                home_name=competitor_names[0] if order_verified else None,
                away_name=competitor_names[1] if order_verified else None,
                source_event_status=raw_event.get("status"),
                raw_market_ids=market_ids,
                markets=tuple(normalized_markets),
                raw_competitor_ids=competitor_ids,
                raw_competitor_names=tuple(competitor_names),
                source_category_name=str(category.get("name")) if category and category.get("name") else None,
                source_category_iso=str(category.get("iso")) if category and category.get("iso") else None,
                source_champ_name=str(champ.get("name")) if champ and champ.get("name") else None,
                source_event_name=str(raw_event.get("name")) if raw_event.get("name") else None,
                source_parent_id=_identifier(raw_event.get("pId")),
                source_code=_identifier(raw_event.get("code")),
                team_order_verified=order_verified,
            ))

        logger.info(
            "beton_parse_summary events=%s markets=%s odds=%s unknown_markets=%s invalid_prices=%s",
            diagnostics.raw_events,
            diagnostics.raw_markets,
            diagnostics.raw_odds,
            sum(diagnostics.unknown_market_type_ids.values()),
            diagnostics.invalid_prices,
        )
        return ParseResult(events=tuple(events), diagnostics=diagnostics)


def deduplicate_events(event_groups: list[tuple[NormalizedEvent, ...]]) -> tuple[list[NormalizedEvent], int]:
    """Keep the latest occurrence within this run, keyed only by source ID."""
    unique: dict[str, NormalizedEvent] = {}
    duplicates = 0
    for group in event_groups:
        for event in group:
            if event.source_event_id in unique:
                duplicates += 1
            unique[event.source_event_id] = event
    return list(unique.values()), duplicates
