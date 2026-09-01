import math
import re

from django.core.exceptions import ValidationError
from django.db import transaction
from django.utils import timezone


PROBABILITY_TOLERANCE = 1e-6
MARKETS_SCHEMA_V1 = "markets.v1"
_MARKET_NAMESPACES_V1 = {
    "match_result",
    "total_goals",
    "both_teams_to_score",
    "team_totals",
}
_CANONICAL_HALF_GOAL_LINE = re.compile(r"(?:0|[1-9][0-9]*)\.5\Z")


def _require_object(value, path):
    if not isinstance(value, dict) or not value:
        raise ValidationError(f"{path} must be a non-empty JSON object.")
    if any(not isinstance(key, str) for key in value):
        raise ValidationError(f"{path} object keys must be strings.")


def _validate_probability(value, path):
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ValidationError(f"{path} must be a JSON number, not a boolean or string.")
    if not math.isfinite(value):
        raise ValidationError(f"{path} must be finite.")
    if value < 0 or value > 1:
        raise ValidationError(f"{path} must be between 0 and 1 inclusive.")


def _validate_complete_group(group, expected_keys, path):
    _require_object(group, path)
    if set(group) != set(expected_keys):
        expected = ", ".join(expected_keys)
        raise ValidationError(f"{path} must contain exactly: {expected}.")
    for key in expected_keys:
        _validate_probability(group[key], f"{path}.{key}")
    if not math.isclose(
        sum(group[key] for key in expected_keys),
        1.0,
        rel_tol=0.0,
        abs_tol=PROBABILITY_TOLERANCE,
    ):
        raise ValidationError(
            f"{path} probabilities must sum to 1 within {PROBABILITY_TOLERANCE}."
        )


def _validate_over_under_lines(lines, path):
    _require_object(lines, path)
    for line, pair in lines.items():
        if not isinstance(line, str) or not _CANONICAL_HALF_GOAL_LINE.fullmatch(line):
            raise ValidationError(
                f"{path} line {line!r} must use canonical non-negative half-goal text."
            )
        _validate_complete_group(pair, ("over", "under"), f"{path}.{line}")


def validate_markets_payload(schema_version, markets):
    """Validate the canonical provider-neutral market schema without normalizing it."""

    if schema_version != MARKETS_SCHEMA_V1:
        raise ValidationError(f"Unsupported markets schema version: {schema_version!r}.")
    _require_object(markets, "markets")

    unknown = set(markets) - _MARKET_NAMESPACES_V1
    if unknown:
        names = ", ".join(sorted(unknown))
        raise ValidationError(f"Unknown {MARKETS_SCHEMA_V1} market namespace(s): {names}.")

    if "match_result" in markets:
        _validate_complete_group(
            markets["match_result"],
            ("home", "draw", "away"),
            "markets.match_result",
        )
    if "total_goals" in markets:
        _validate_over_under_lines(markets["total_goals"], "markets.total_goals")
    if "both_teams_to_score" in markets:
        _validate_complete_group(
            markets["both_teams_to_score"],
            ("yes", "no"),
            "markets.both_teams_to_score",
        )
    if "team_totals" in markets:
        team_totals = markets["team_totals"]
        _require_object(team_totals, "markets.team_totals")
        unknown_sides = set(team_totals) - {"home", "away"}
        if unknown_sides:
            sides = ", ".join(sorted(unknown_sides))
            raise ValidationError(f"Unknown team_totals side(s): {sides}.")
        for side, lines in team_totals.items():
            _validate_over_under_lines(lines, f"markets.team_totals.{side}")


@transaction.atomic
def publish_prediction_snapshot(snapshot):
    """Atomically select an existing immutable snapshot as official for its match."""

    from football.models import Match
    from predictions.models import PredictionPublication, PredictionSnapshot

    if not isinstance(snapshot, PredictionSnapshot) or snapshot.pk is None:
        raise ValidationError("A persisted PredictionSnapshot is required for publication.")

    stored_snapshot = PredictionSnapshot.objects.select_for_update().get(pk=snapshot.pk)
    stored_snapshot.full_clean()
    locked_match = Match.objects.select_for_update().get(pk=stored_snapshot.match_id)
    publication = PredictionPublication.objects.filter(match=locked_match).first()
    if publication is None:
        publication = PredictionPublication(
            match=locked_match,
            snapshot=stored_snapshot,
            published_at=timezone.now(),
        )
    else:
        publication.snapshot = stored_snapshot
        publication.published_at = timezone.now()
    publication.save()
    return publication


@transaction.atomic
def create_prediction_snapshot(*, publish=False, **snapshot_fields):
    """Create, validate and optionally publish a new immutable snapshot."""

    from predictions.models import PredictionSnapshot

    snapshot = PredictionSnapshot(**snapshot_fields)
    snapshot.save()
    if publish:
        publish_prediction_snapshot(snapshot)
    return snapshot


def get_official_prediction_snapshot(match):
    """Return only the selected Magicscore snapshot for a canonical match."""

    from football.models import Match
    from predictions.models import PredictionPublication

    if not isinstance(match, Match):
        raise TypeError("match must be a canonical football.Match instance")
    publication = (
        PredictionPublication.objects.select_related("snapshot")
        .filter(match=match)
        .first()
    )
    return publication.snapshot if publication else None


def get_official_prediction_snapshots(match_ids):
    """Bulk-read current official snapshots keyed by canonical Match ID."""

    from predictions.models import PredictionPublication

    normalized_ids = tuple(dict.fromkeys(match_ids))
    for match_id in normalized_ids:
        if isinstance(match_id, bool) or not isinstance(match_id, int) or match_id <= 0:
            raise ValueError("match_ids must contain positive canonical Match IDs.")
    if not normalized_ids:
        return {}
    publications = PredictionPublication.objects.filter(
        match_id__in=normalized_ids
    ).select_related("snapshot")
    return {
        publication.match_id: publication.snapshot
        for publication in publications
    }
