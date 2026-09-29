"""Provider normalization below the canonical boundary (pure functions)."""

from __future__ import annotations

import re
from collections import defaultdict
from datetime import datetime
from typing import Any, Iterable, Mapping

from .domain import CanonicalQuote, MarketId, QuoteStatus, SelectionId
from .identity import direct_identity
from .taxonomy import canonical_total_market


def _blocks(raw_data: Any):
    if not isinstance(raw_data, dict):
        return
    pages = raw_data.get("pages", [raw_data])
    if not isinstance(pages, list):
        return
    for page in pages:
        if not isinstance(page, dict):
            continue
        response = page.get("response", [])
        if isinstance(response, list):
            yield from (row for row in response if isinstance(row, dict))


def _market(bet: Mapping[str, Any]) -> str | None:
    market_id = str(bet.get("id") or "")
    name = str(bet.get("name") or "").strip().casefold()
    if market_id == "1" or name == "match winner":
        return "1X2"
    if market_id == "5" or name in {"goals over/under", "goals over under"}:
        return "TOTALS"
    if market_id == "8" or name in {"both teams score", "both teams to score"}:
        return "BTTS"
    if market_id == "12" or name == "double chance":
        return "DOUBLE_CHANCE"
    if market_id == "4" or name == "asian handicap":
        return "ASIAN_HANDICAP"
    return None


def _number_suffix(value: str) -> float | None:
    matched = re.search(r"([-+]?\d+(?:\.\d+)?)\s*$", value)
    return float(matched.group(1)) if matched else None


def _selection(market: str, raw: Any):
    value = " ".join(str(raw or "").strip().split())
    folded = value.casefold()
    if market == "1X2":
        return {
            "home": (MarketId.MATCH_WINNER_1X2, SelectionId.HOME, None),
            "draw": (MarketId.MATCH_WINNER_1X2, SelectionId.DRAW, None),
            "away": (MarketId.MATCH_WINNER_1X2, SelectionId.AWAY, None),
        }.get(folded)
    if market == "BTTS":
        return {
            "yes": (MarketId.BTTS, SelectionId.YES, None),
            "no": (MarketId.BTTS, SelectionId.NO, None),
        }.get(folded)
    if market == "DOUBLE_CHANCE":
        return {
            "home/draw": (MarketId.DOUBLE_CHANCE, SelectionId.HOME_DRAW, None),
            "home or draw": (MarketId.DOUBLE_CHANCE, SelectionId.HOME_DRAW, None),
            "draw/away": (MarketId.DOUBLE_CHANCE, SelectionId.DRAW_AWAY, None),
            "draw or away": (MarketId.DOUBLE_CHANCE, SelectionId.DRAW_AWAY, None),
            "home/away": (MarketId.DOUBLE_CHANCE, SelectionId.HOME_AWAY, None),
            "home or away": (MarketId.DOUBLE_CHANCE, SelectionId.HOME_AWAY, None),
        }.get(folded)
    if market == "TOTALS":
        line = _number_suffix(value)
        canonical = canonical_total_market(line) if line is not None else None
        side = SelectionId.OVER if folded.startswith("over") else SelectionId.UNDER if folded.startswith("under") else None
        return (canonical, side, line) if canonical and side else None
    if market == "ASIAN_HANDICAP":
        raw_line = _number_suffix(value)
        if raw_line is None:
            return None
        if folded.startswith("home"):
            return MarketId.ASIAN_HANDICAP, SelectionId.HOME, raw_line
        if folded.startswith("away"):
            return MarketId.ASIAN_HANDICAP, SelectionId.AWAY, -raw_line
    return None


def api_football_quotes(
    *,
    fixture_id: int | str,
    provider_fixture_id: str,
    kickoff_at: datetime,
    captured_at: datetime,
    raw_data: Mapping[str, Any],
    snapshot_id: int | str | None = None,
) -> tuple[CanonicalQuote, ...]:
    """Normalize supported API-Football markets without touching the DB."""
    quotes = []
    identity = direct_identity(fixture_id, provider_fixture_id)
    for response in _blocks(raw_data):
        for bookmaker in response.get("bookmakers") or ():
            if not isinstance(bookmaker, dict):
                continue
            bookmaker_id = str(bookmaker.get("id") or bookmaker.get("name") or "") or None
            bookmaker_name = str(bookmaker.get("name") or bookmaker_id or "") or None
            for bet in bookmaker.get("bets") or ():
                if not isinstance(bet, dict):
                    continue
                family = _market(bet)
                if family is None:
                    continue
                bet_id = str(bet.get("id") or bet.get("name") or "") or None
                for value in bet.get("values") or ():
                    if not isinstance(value, dict):
                        continue
                    semantic = _selection(family, value.get("value"))
                    if semantic is None:
                        continue
                    market, selection, line = semantic
                    try:
                        odds = float(value.get("odd"))
                        quote = CanonicalQuote(
                            fixture_id=fixture_id,
                            market=market,
                            selection=selection,
                            line=line,
                            decimal_odds=odds,
                            provider="api_football",
                            bookmaker=bookmaker_name,
                            captured_at=captured_at,
                            kickoff_at=kickoff_at,
                            status=(QuoteStatus.SUSPENDED if value.get("suspended") is True else QuoteStatus.ACTIVE),
                            provider_event_id=provider_fixture_id,
                            provider_market_id=bet_id,
                            provider_selection_id=str(value.get("value") or "") or None,
                            identity=identity,
                            raw_provenance={
                                "model": "predictions.ApiFootballOddsSnapshot",
                                "snapshot_id": snapshot_id,
                                "bookmaker_id": bookmaker_id,
                            },
                        )
                    except (TypeError, ValueError):
                        continue
                    quotes.append(quote)
    return tuple(quotes)


def canonical_record_quotes(records: Iterable[Mapping[str, Any]]) -> tuple[CanonicalQuote, ...]:
    """Normalize provider adapters that already emit canonical semantic IDs."""
    return tuple(CanonicalQuote(**dict(record)) for record in records)


def beton_altenar_quotes(
    *,
    event: Any,
    captured_at: datetime,
    identity: Any,
) -> tuple[CanonicalQuote, ...]:
    """Adapt the existing Altenar parser output after safe fixture resolution."""
    if not identity.is_safe or event.kickoff is None:
        return ()
    market_map = {
        "1X2": MarketId.MATCH_WINNER_1X2,
        "BTTS": MarketId.BTTS,
        "DOUBLE_CHANCE": MarketId.DOUBLE_CHANCE,
    }
    selection_map = {
        "HOME": SelectionId.HOME,
        "DRAW": SelectionId.DRAW,
        "AWAY": SelectionId.AWAY,
        "YES": SelectionId.YES,
        "NO": SelectionId.NO,
        "OVER": SelectionId.OVER,
        "UNDER": SelectionId.UNDER,
        "1X": SelectionId.HOME_DRAW,
        "X2": SelectionId.DRAW_AWAY,
        "12": SelectionId.HOME_AWAY,
    }
    result = []
    for raw_market in event.markets:
        line = float(raw_market.line) if raw_market.line is not None else None
        canonical = (
            canonical_total_market(line)
            if raw_market.market_type == "TOTAL" and line is not None
            else market_map.get(raw_market.market_type)
        )
        if canonical is None:
            continue
        for raw_selection in raw_market.selections:
            selection = selection_map.get(raw_selection.selection)
            if selection is None or raw_selection.decimal_price is None:
                continue
            try:
                result.append(CanonicalQuote(
                    fixture_id=identity.canonical_fixture_id,
                    market=canonical,
                    selection=selection,
                    line=line,
                    decimal_odds=float(raw_selection.decimal_price),
                    provider="beton_altenar",
                    bookmaker="beton",
                    captured_at=captured_at,
                    kickoff_at=event.kickoff,
                    status=(QuoteStatus.ACTIVE if raw_selection.odd_status == 0 else QuoteStatus.SUSPENDED),
                    provider_event_id=event.source_event_id,
                    provider_market_id=raw_market.source_market_id,
                    provider_selection_id=raw_selection.source_odd_id,
                    identity=identity,
                    raw_provenance={
                        "adapter": "data_collector.beton_altenar.parser",
                        "source_type_id": raw_market.source_type_id,
                    },
                ))
            except ValueError:
                continue
    return tuple(result)
