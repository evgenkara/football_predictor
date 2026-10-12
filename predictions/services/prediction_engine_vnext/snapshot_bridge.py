"""Read-only bridge: API-Football snapshot -> market consensus."""

import json

from datetime import datetime, timedelta

from .api_football_adapter import adapt_api_football_odds
from .market import consensus


MARKET_NAMES = ("1X2", "OU25", "BTTS")


def aware(value):
    if not isinstance(value, datetime):
        value = datetime.fromisoformat(
            str(value).replace("Z", "+00:00")
        )

    if value.tzinfo is None or value.utcoffset() is None:
        raise ValueError("Timezone-aware timestamp required")

    return value


def evaluate_snapshot(
    snapshot,
    *,
    as_of,
    min_books=2,
    max_age=timedelta(hours=48),
):
    """
    Deterministic, read-only evaluation of one RAW snapshot.

    Does not independently certify the canonical Match
    <-> API-Football fixture identity mapping.
    """

    def rejected(reason):
        return {
            "status": reason,
            "snapshot_id": snapshot.id,
            "quotes": 0,
            "markets": {},
        }

    decision_time = aware(as_of)
    captured = aware(snapshot.captured_at)
    kickoff = aware(snapshot.kickoff)

    if captured > decision_time:
        return rejected("FUTURE_SNAPSHOT")

    if decision_time >= kickoff:
        return rejected("AFTER_KICKOFF")

    if not snapshot.available:
        return rejected("UNAVAILABLE")

    raw = snapshot.raw_data

    if isinstance(raw, str):
        try:
            raw = json.loads(raw)
        except ValueError:
            return rejected("INVALID_JSON")

    if not isinstance(raw, dict):
        return rejected("INVALID_RAW")

    events = raw.get("response")

    if not isinstance(events, list) or len(events) != 1:
        return rejected("EMPTY_OR_MULTIPLE_RESPONSE")

    event = events[0]

    if not isinstance(event, dict):
        return rejected("INVALID_EVENT")

    fixture = event.get("fixture")

    if not isinstance(fixture, dict):
        return rejected("MISSING_FIXTURE")

    try:
        raw_fixture_id = int(fixture["id"])
        raw_kickoff = aware(fixture["date"])
    except (KeyError, ValueError, TypeError):
        return rejected("INVALID_FIXTURE")

    try:
        stored_fixture_id = int(snapshot.fixture_id)
    except (TypeError, ValueError):
        return rejected("INVALID_STORED_FIXTURE_ID")

    if stored_fixture_id <= 0:
        return rejected("INVALID_STORED_FIXTURE_ID")

    if raw_fixture_id != stored_fixture_id:
        return rejected("FIXTURE_ID_MISMATCH")

    if raw_kickoff != kickoff:
        return rejected("RAW_KICKOFF_MISMATCH")

    if snapshot.match_id is None:
        return rejected("MISSING_CANONICAL_MATCH")

    # Independent canonical identity verification.
    # Never derive the mapping from the tested RAW.
    external_ids = list(
        snapshot.match.external_ids.filter(
            provider="api_football"
        ).values_list("external_id", flat=True)
    )

    try:
        mapped_ids = {int(value) for value in external_ids}
    except (TypeError, ValueError):
        return rejected("INVALID_IDENTITY_GRAPH")

    if mapped_ids != {raw_fixture_id}:
        return rejected("IDENTITY_GRAPH_MISMATCH")

    quotes = adapt_api_football_odds(
        raw,
        match_id=snapshot.match_id,
        provider_fixture_id=raw_fixture_id,
        snapshot_id=snapshot.id,
        available_at=captured,
    )

    markets = {}

    for market in MARKET_NAMES:
        result = consensus(
            quotes,
            match_id=snapshot.match_id,
            market=market,
            as_of=decision_time,
            max_age=max_age,
            min_books=min_books,
        )

        if result is not None:
            markets[market] = result

    return {
        "status": "OK" if markets else "NO_CONSENSUS",
        "snapshot_id": snapshot.id,
        "quotes": len(quotes),
        "markets": markets,
    }
