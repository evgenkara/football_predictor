"""Strict API-Football odds adapter. No database writes."""

import json
import math
import re

from datetime import datetime

from .market import Quote


# Exact API-Football full-time market identities.
# Unrecognized IDs or names are rejected.
MARKETS = {
    (1, "MATCH WINNER"): "1X2",
    (5, "GOALS OVER/UNDER"): "OU25",
    (8, "BOTH TEAMS SCORE"): "BTTS",
}


def outcome_for(market, value):
    value = " ".join(str(value or "").upper().split())

    if market == "1X2":
        return {
            "HOME": "H",
            "DRAW": "D",
            "AWAY": "A",
        }.get(value)

    if market == "BTTS":
        return {
            "YES": "YES",
            "NO": "NO",
        }.get(value)

    if market == "OU25":
        match = re.fullmatch(
            r"(OVER|UNDER)\s+2[.]5",
            value,
        )
        return match.group(1) if match else None

    return None


def adapt_api_football_odds(
    raw,
    *,
    match_id,
    provider_fixture_id,
    snapshot_id,
    available_at: datetime,
):
    """
    Parse one verified API-Football fixture snapshot.

    match_id: canonical Magicscore match ID.
    provider_fixture_id: independently resolved API-Football ID.
    snapshot_id: immutable RAW snapshot identifier.
    available_at: time the RAW snapshot became available.

    Fail closed on missing fixture identity, invalid
    market identity or unsupported payload structure.
    """

    if (
        available_at.tzinfo is None
        or available_at.utcoffset() is None
    ):
        raise ValueError("available_at must be timezone-aware")

    if (
        not isinstance(match_id, int)
        or not isinstance(provider_fixture_id, int)
        or not isinstance(snapshot_id, (str, int))
        or str(snapshot_id).strip() == ""
    ):
        raise ValueError("Invalid fixture or snapshot identity")

    if isinstance(raw, str):
        try:
            raw = json.loads(raw)
        except ValueError:
            return []

    if isinstance(raw, dict):
        payload = raw.get("response", raw)
    else:
        payload = raw

    if isinstance(payload, dict):
        payload = [payload]

    # Never combine different fixture response blocks.
    if not isinstance(payload, list) or len(payload) != 1:
        return []

    event = payload[0]

    if not isinstance(event, dict):
        return []

    fixture = event.get("fixture")

    if not isinstance(fixture, dict):
        return []

    try:
        fixture_id = int(fixture["id"])
    except (ValueError, TypeError, KeyError):
        return []

    if fixture_id != provider_fixture_id:
        return []

    bookmakers = event.get("bookmakers")

    if not isinstance(bookmakers, list):
        return []

    quotes = []

    for bookmaker in bookmakers:

        if not isinstance(bookmaker, dict):
            continue

        bookmaker_id = bookmaker.get("id")

        if bookmaker_id is None or str(bookmaker_id).strip() == "":
            continue

        for bet in bookmaker.get("bets") or []:

            if not isinstance(bet, dict):
                continue

            try:
                market_id = int(bet["id"])
            except (ValueError, TypeError, KeyError):
                continue

            market_name = " ".join(
                str(bet.get("name") or "").upper().split()
            )

            market = MARKETS.get(
                (market_id, market_name)
            )

            if market is None:
                continue

            for value in bet.get("values") or []:

                if not isinstance(value, dict):
                    continue

                side = outcome_for(
                    market,
                    value.get("value"),
                )

                if side is None:
                    continue

                try:
                    odd = float(value["odd"])
                except (ValueError, TypeError, KeyError):
                    continue

                if not math.isfinite(odd) or odd <= 1:
                    continue

                quotes.append(
                    Quote(
                        match_id=match_id,
                        source="API_FOOTBALL",
                        bookmaker_id=str(bookmaker_id),
                        snapshot_id=str(snapshot_id),
                        market=market,
                        period="FT",
                        line="2.5" if market == "OU25" else None,
                        outcome=side,
                        odd=odd,
                        available_at=available_at,
                        identity_verified=True,
                    )
                )

    return quotes
