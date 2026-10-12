"""Deterministic OddsPapi-to-canonical normalization (no HTTP)."""

from __future__ import annotations

import json

from dataclasses import dataclass, field
from datetime import datetime
from decimal import Decimal, InvalidOperation
from pathlib import Path

from django.db import transaction
from django.utils import timezone

from football.models import ExternalProvider
from predictions.models import CanonicalOddsQuote, OddsPapiOddsSnapshot


NORMALIZER_VERSION = "oddspapi_v2"


@dataclass
class ParseResult:
    quotes: list[dict] = field(default_factory=list)
    raw_market_count: int = 0
    supported_market_count: int = 0
    canonical_quote_count: int = 0
    unsupported_market_count: int = 0
    malformed_market_count: int = 0

    def diagnostics(self):
        return {
            key: getattr(self, key)
            for key in (
                "raw_market_count",
                "supported_market_count",
                "canonical_quote_count",
                "unsupported_market_count",
                "malformed_market_count",
            )
        }


def load_market_definitions(path):
    """Load the official football dictionary, rejecting duplicate IDs."""
    rows = json.loads(Path(path).read_text(encoding="utf-8"))
    definitions = {}
    ambiguous = set()
    for row in rows:
        if row.get("sportId") != 10 or row.get("marketId") is None:
            continue
        market_id = str(row["marketId"])
        if market_id in definitions and definitions[market_id] != row:
            ambiguous.add(market_id)
        definitions[market_id] = row
    for market_id in ambiguous:
        definitions.pop(market_id, None)
    return definitions


PERIOD_MAP = {
    "fulltime": "FULL_TIME",
    "p1": "FIRST_HALF",
    "p2": "SECOND_HALF",
}


def _market_shape(definition, market=None):
    """
    Map an official OddsPapi football market definition to the canonical
    Magicscore schema.

    v2 deliberately remains deterministic: only explicitly understood
    provider market types are accepted. No fuzzy/name guessing.
    """
    if not definition:
        return None

    provider_period = str(
        definition.get("period") or ""
    ).lower()

    period = PERIOD_MAP.get(provider_period)

    if period is None:
        return None

    market_type = str(
        definition.get("marketType") or ""
    ).lower()

    market_name = str(
        definition.get("marketName") or ""
    ).lower()

    raw_market_id = ""

    if isinstance(market, dict):
        raw_market_id = str(
            market.get("bookmakerMarketId") or ""
        ).lower()

    # -------------------------------------------------------------
    # Existing v1 football markets.
    # Keep their exact historical contract: FULL_TIME only.
    # -------------------------------------------------------------

    if period == "FULL_TIME":

        if (
            market_type == "1x2"
            and market_name == "full time result"
        ):
            return (
                period,
                "RESULT_1X2",
                "NONE",
                None,
                {
                    "1": "HOME",
                    "X": "DRAW",
                    "2": "AWAY",
                },
            )

        if (
            market_type == "bothteamsscore"
            and market_name == "both teams to score"
        ):
            return (
                period,
                "BTTS",
                "NONE",
                None,
                {
                    "YES": "YES",
                    "NO": "NO",
                },
            )

        if (
            market_type == "doublechance"
            and market_name == "double chance full time"
        ):
            return (
                period,
                "DOUBLE_CHANCE",
                "NONE",
                None,
                {
                    "1X": "HOME_DRAW",
                    "X2": "DRAW_AWAY",
                    "2X": "DRAW_AWAY",
                    "12": "HOME_AWAY",
                },
            )

        if (
            market_type == "totals"
            and market_name == "over under full time"
        ):
            return (
                period,
                "TOTALS",
                "NONE",
                _line(definition.get("handicap")),
                {
                    "OVER": "OVER",
                    "UNDER": "UNDER",
                },
            )

        if (
            market_type == "spreads"
            and market_name == "asian handicap"
        ):
            return (
                period,
                "ASIAN_HANDICAP",
                "NONE",
                _line(definition.get("handicap")),
                {
                    "1": "HOME",
                    "2": "AWAY",
                },
            )

        if (
            market_type == "teamtotals-team1"
            and market_name == "over under team 1"
        ):
            return (
                period,
                "TEAM_TOTAL",
                "HOME",
                _line(definition.get("handicap")),
                {
                    "OVER": "OVER",
                    "UNDER": "UNDER",
                },
            )

        if (
            market_type == "teamtotals-team2"
            and market_name == "over under team 2"
        ):
            return (
                period,
                "TEAM_TOTAL",
                "AWAY",
                _line(definition.get("handicap")),
                {
                    "OVER": "OVER",
                    "UNDER": "UNDER",
                },
            )

    # -------------------------------------------------------------
    # Corners
    # -------------------------------------------------------------

    if market_type == "totals-corners":
        return (
            period,
            "CORNERS_TOTAL",
            "NONE",
            _line(definition.get("handicap")),
            {
                "OVER": "OVER",
                "UNDER": "UNDER",
            },
        )

    if market_type == "teamtotals-corners-team1":
        return (
            period,
            "CORNERS_TEAM_TOTAL",
            "HOME",
            _line(definition.get("handicap")),
            {
                "OVER": "OVER",
                "UNDER": "UNDER",
            },
        )

    if market_type == "teamtotals-corners-team2":
        return (
            period,
            "CORNERS_TEAM_TOTAL",
            "AWAY",
            _line(definition.get("handicap")),
            {
                "OVER": "OVER",
                "UNDER": "UNDER",
            },
        )

    # OddsPapi dictionary currently contains both singular and plural
    # spellings depending on period.
    if market_type in {
        "spread-corners",
        "spreads-corners",
    }:
        return (
            period,
            "CORNERS_ASIAN_HANDICAP",
            "NONE",
            _line(definition.get("handicap")),
            {
                "1": "HOME",
                "2": "AWAY",
            },
        )

    if market_type == "1x2-corners":
        return (
            period,
            "CORNERS_1X2",
            "NONE",
            None,
            {
                "1": "HOME",
                "X": "DRAW",
                "2": "AWAY",
            },
        )

    # -------------------------------------------------------------
    # Yellow cards / bookings.
    #
    # The provider dictionary calls these "Bookings", while the actual
    # 1xbet receipt explicitly identifies them as "Yellow Cards".
    # Do not silently classify generic booking markets from another
    # bookmaker as yellow-card counts.
    # -------------------------------------------------------------

    is_explicit_yellow = "yellow card" in raw_market_id

    if is_explicit_yellow:

        if market_type == "totals-bookings":
            return (
                period,
                "YELLOW_CARDS_TOTAL",
                "NONE",
                _line(definition.get("handicap")),
                {
                    "OVER": "OVER",
                    "UNDER": "UNDER",
                },
            )

        if market_type == "teamtotals-bookings-team1":
            return (
                period,
                "YELLOW_CARDS_TEAM_TOTAL",
                "HOME",
                _line(definition.get("handicap")),
                {
                    "OVER": "OVER",
                    "UNDER": "UNDER",
                },
            )

        if market_type == "teamtotals-bookings-team2":
            return (
                period,
                "YELLOW_CARDS_TEAM_TOTAL",
                "AWAY",
                _line(definition.get("handicap")),
                {
                    "OVER": "OVER",
                    "UNDER": "UNDER",
                },
            )

        if market_type in {
            "spread-bookings",
            "spreads-bookings",
        }:
            return (
                period,
                "YELLOW_CARDS_ASIAN_HANDICAP",
                "NONE",
                _line(definition.get("handicap")),
                {
                    "1": "HOME",
                    "2": "AWAY",
                },
            )

        if market_type == "1x2-bookings":
            return (
                period,
                "YELLOW_CARDS_1X2",
                "NONE",
                None,
                {
                    "1": "HOME",
                    "X": "DRAW",
                    "2": "AWAY",
                },
            )

    return None


def _line(value):
    try:
        return Decimal(str(value)).quantize(Decimal("0.001"))
    except (InvalidOperation, TypeError, ValueError):
        return None


def _price(value):
    try:
        price = Decimal(str(value)).quantize(Decimal("0.0001"))
    except (InvalidOperation, TypeError, ValueError):
        return None
    return price if price.is_finite() and price > 1 else None


def _datetime(value):
    if not value:
        return None
    try:
        parsed = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    except (TypeError, ValueError):
        return None
    return parsed if timezone.is_aware(parsed) else timezone.make_aware(parsed)


def _outcome_prices(market, definition, selection_map):
    source_outcomes = market.get("outcomes")
    if not isinstance(source_outcomes, dict):
        return None
    parsed = []
    definition_outcomes = definition.get("outcomes")
    if not isinstance(definition_outcomes, list):
        return None
    for outcome in definition_outcomes:
        source_id = str(outcome.get("outcomeId") or "")
        source_name = str(outcome.get("outcomeName") or "").upper()
        selection = selection_map.get(source_name)
        source = source_outcomes.get(source_id)
        players = source.get("players") if isinstance(source, dict) else None
        if not selection or not isinstance(players, dict) or not players:
            return None
        candidates = []
        for player_key in sorted(players, key=str):
            player = players[player_key]
            if not isinstance(player, dict):
                continue
            price = _price(player.get("price"))
            if price is not None:
                candidates.append((price, _datetime(player.get("changedAt"))))
        if not candidates:
            return None
        parsed.append((selection, *candidates[0]))
    if set(selection for selection, _price_value, _updated in parsed) != set(selection_map.values()):
        return None
    return parsed


def parse_bookmaker_payload(payload, bookmaker, market_definitions):
    """Parse one fixture receipt for one bookmaker without touching the DB."""
    result = ParseResult()
    bookmaker_data = (payload.get("bookmakerOdds") or {}).get(bookmaker) or {}
    markets = bookmaker_data.get("markets") or {}
    if not isinstance(markets, dict):
        result.malformed_market_count = 1
        return result
    result.raw_market_count = len(markets)
    for source_market_id, market in markets.items():
        definition = market_definitions.get(str(source_market_id))
        shape = _market_shape(definition, market)
        if shape is None:
            result.unsupported_market_count += 1
            continue

        period, family, team_scope, line, selection_map = shape

        if family in {
            "TOTALS",
            "ASIAN_HANDICAP",
            "TEAM_TOTAL",
            "CORNERS_TOTAL",
            "CORNERS_TEAM_TOTAL",
            "CORNERS_ASIAN_HANDICAP",
            "YELLOW_CARDS_TOTAL",
            "YELLOW_CARDS_TEAM_TOTAL",
            "YELLOW_CARDS_ASIAN_HANDICAP",
        } and line is None:
            result.malformed_market_count += 1
            continue
        if not isinstance(market, dict):
            result.malformed_market_count += 1
            continue
        outcomes = _outcome_prices(market, definition, selection_map)
        if outcomes is None:
            result.malformed_market_count += 1
            continue
        result.supported_market_count += 1
        for selection, price, updated_at in outcomes:
            # OddsPapi's handicap is represented from the home-side definition;
            # preserve that signed canonical line for both paired selections.
            result.quotes.append({
                "period": period,
                "market_family": family,
                "team_scope": team_scope,
                "line": line,
                "selection": selection,
                "decimal_odds": price,
                "source_market_id": str(source_market_id),
                "source_updated_at": updated_at,
            })
    result.canonical_quote_count = len(result.quotes)
    return result


def normalize_snapshot(snapshot, market_definitions):
    """Create canonical rows once and safely retry pending/error snapshots."""
    parsed = parse_bookmaker_payload(
        snapshot.raw_data,
        snapshot.bookmaker,
        market_definitions,
    )
    try:
        with transaction.atomic():
            locked = OddsPapiOddsSnapshot.objects.select_for_update().get(pk=snapshot.pk)
            existing = locked.canonical_quotes.count()
            if (
                locked.normalization_status
                == OddsPapiOddsSnapshot.NormalizationStatus.SUCCESS
                and locked.normalization_version == NORMALIZER_VERSION
            ):
                return {
                    **parsed.diagnostics(),
                    "quotes_created": 0,
                    "quotes_existing": existing,
                }
            rows = [
                CanonicalOddsQuote(
                    match=locked.match,
                    provider=ExternalProvider.ODDSPAPI,
                    bookmaker=locked.bookmaker,
                    snapshot_label=locked.snapshot_label,
                    captured_at=locked.captured_at,
                    normalizer_version=NORMALIZER_VERSION,
                    oddspapi_snapshot=locked,
                    source_snapshot_key=f"oddspapi:{locked.pk}",
                    source_event_id=str(locked.fixture_id),
                    source_provenance={
                        "model": "predictions.OddsPapiOddsSnapshot",
                        "snapshot_id": locked.pk,
                        "fixture_id": str(locked.fixture_id),
                    },
                    **quote,
                )
                for quote in parsed.quotes
            ]
            CanonicalOddsQuote.objects.bulk_create(rows, ignore_conflicts=True)
            final_count = locked.canonical_quotes.count()
            OddsPapiOddsSnapshot.objects.filter(pk=locked.pk).update(
                normalization_status=OddsPapiOddsSnapshot.NormalizationStatus.SUCCESS,
                normalization_error="",
                normalized_at=timezone.now(),
                normalization_version=NORMALIZER_VERSION,
            )
    except Exception as exc:
        # This update runs after the quote transaction has rolled back, so the
        # retryable lifecycle error is not rolled back with it.
        OddsPapiOddsSnapshot.objects.filter(pk=snapshot.pk).update(
            normalization_status=OddsPapiOddsSnapshot.NormalizationStatus.ERROR,
            normalization_error=str(exc)[:4000],
            normalized_at=timezone.now(),
        )
        raise
    return {
        **parsed.diagnostics(),
        "quotes_created": final_count - existing,
        "quotes_existing": existing,
    }
