"""Pure, deterministic feature extraction for content opportunities."""

from datetime import timezone
import math

from predictions.services.snapshots import MARKETS_SCHEMA_V1, validate_markets_payload


MARKET_COVERAGE_FULL_SIGNAL_COUNT = 4
DEFAULT_COMPETITION_PRIORITY = 0.5


def _aware_utc(value, field_name):
    if value is None or value.tzinfo is None or value.utcoffset() is None:
        raise ValueError(f"{field_name} must be a timezone-aware datetime.")
    return value.astimezone(timezone.utc)


def time_proximity(kickoff_at, now):
    """Score future kickoff distance in explicit, inclusive step bands.

    ``0..6h`` is 1.0, ``>6..12h`` is 0.8, ``>12..24h`` is 0.6, and
    ``>24h`` is 0.3. Past kickoffs are invalid for this pre-match feature.
    """

    kickoff_at = _aware_utc(kickoff_at, "kickoff_at")
    now = _aware_utc(now, "now")
    seconds = (kickoff_at - now).total_seconds()
    if seconds < 0:
        raise ValueError("time_proximity is defined only for current/future kickoffs.")
    hours = seconds / 3600.0
    if hours <= 6:
        return 1.0
    if hours <= 12:
        return 0.8
    if hours <= 24:
        return 0.6
    return 0.3


def post_match_recency(kickoff_at, now):
    """Use the same documented bands for elapsed time after a finished kickoff."""

    kickoff_at = _aware_utc(kickoff_at, "kickoff_at")
    now = _aware_utc(now, "now")
    seconds = (now - kickoff_at).total_seconds()
    if seconds < 0:
        raise ValueError("post_match_recency requires a past kickoff.")
    hours = seconds / 3600.0
    if hours <= 6:
        return 1.0
    if hours <= 12:
        return 0.8
    if hours <= 24:
        return 0.6
    return 0.3


def _probability_groups(markets):
    if "match_result" in markets:
        yield tuple(markets["match_result"].values())
    for pair in markets.get("total_goals", {}).values():
        yield tuple(pair.values())
    if "both_teams_to_score" in markets:
        yield tuple(markets["both_teams_to_score"].values())
    for lines in markets.get("team_totals", {}).values():
        for pair in lines.values():
            yield tuple(pair.values())


def prediction_signal_features(markets, schema_version=MARKETS_SCHEMA_V1):
    """Return ``(strength, signal_count, coverage)`` for a valid public payload.

    Strength is the mean gap between the largest and second-largest probability
    in every published probability group. Coverage reaches 1.0 at four groups.
    The gap is a content distinctiveness heuristic, not model confidence.
    """

    if markets is None:
        return 0.0, 0, 0.0
    validate_markets_payload(schema_version, markets)
    separations = []
    for group in _probability_groups(markets):
        ordered = sorted(group, reverse=True)
        separations.append(float(ordered[0] - ordered[1]))
    signal_count = len(separations)
    if signal_count == 0:
        return 0.0, 0, 0.0
    strength = math.fsum(separations) / signal_count
    coverage = min(signal_count, MARKET_COVERAGE_FULL_SIGNAL_COUNT) / float(
        MARKET_COVERAGE_FULL_SIGNAL_COUNT
    )
    return strength, signal_count, coverage


def competition_priority(tournament_id, overrides=None):
    """Return a neutral default or caller-supplied canonical Tournament-ID value."""

    overrides = {} if overrides is None else overrides
    for canonical_id, priority in overrides.items():
        if isinstance(canonical_id, bool) or not isinstance(canonical_id, int) or canonical_id <= 0:
            raise ValueError("Competition priority keys must be canonical Tournament IDs.")
        if (
            isinstance(priority, bool)
            or not isinstance(priority, (int, float))
            or not math.isfinite(priority)
            or priority < 0.0
            or priority > 1.0
        ):
            raise ValueError("Competition priorities must be finite values in 0..1.")
    return float(overrides.get(tournament_id, DEFAULT_COMPETITION_PRIORITY))


def data_completeness(match):
    """Fraction of required canonical home/away/tournament/kickoff fields present."""

    present = (
        getattr(match, "home_team_id", None) is not None,
        getattr(match, "away_team_id", None) is not None,
        getattr(match, "tournament_id", None) is not None,
        getattr(match, "start_timestamp", None) is not None,
    )
    return sum(present) / len(present)
