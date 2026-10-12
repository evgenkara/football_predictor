"""Read-only market-first prediction serving."""

from .snapshot_bridge import evaluate_snapshot, aware
from .unified import build_profile


def predict_snapshot(snapshot, *, as_of):
    now = aware(as_of)
    kickoff = aware(snapshot.kickoff)

    result = {
        "match_id": snapshot.match_id,
        "snapshot_id": snapshot.id,
        "as_of": now.isoformat(),
        "kickoff": kickoff.isoformat(),
        "status": "NO_DATA",
        "reason": None,
        "source": "MARKET_CONSENSUS",
        "markets": {},
        "official_pick": "NO_PICK",
    }

    def reject(reason):
        return {**result, "reason": reason}

    if now >= kickoff:
        return reject("AFTER_KICKOFF")

    if snapshot.match_id is None:
        return reject("MISSING_MATCH")

    actual_kickoff = snapshot.match.start_timestamp

    if (
        actual_kickoff is None
        or aware(actual_kickoff) != kickoff
    ):
        return reject("SCHEDULE_CHANGED")

    source_updated = getattr(
        snapshot, "source_updated_at", None
    )

    if (
        source_updated is not None
        and aware(source_updated) > now
    ):
        return reject("FUTURE_SOURCE_UPDATE")

    market = evaluate_snapshot(
        snapshot,
        as_of=now,
    )

    if not market["markets"]:
        return reject(market["status"])

    profile = build_profile(
        match_id=snapshot.match_id,
        kickoff=kickoff,
        as_of=now,
        market_consensus=market["markets"],
        market_snapshot_id=snapshot.id,
        market_captured_at=snapshot.captured_at,
    )

    markets = {}

    for view in profile.markets:
        if view.consensus is None:
            continue

        markets[view.market] = {
            "probabilities": dict(
                view.consensus.probabilities
            ),
            "bookmaker_count": (
                view.consensus.bookmaker_count
            ),
            "source": "MARKET_CONSENSUS",
        }

    return {
        **result,
        "status": "READY",
        "markets": markets,
    }
