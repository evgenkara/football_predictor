"""Deterministic persisted-data selection for the Weekend Radar collection."""

from dataclasses import dataclass
from datetime import datetime, time, timedelta, timezone
import math
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from django.conf import settings
from django.core.exceptions import ValidationError

from content_engine.assets.resolver import verified_team_crest_ids
from content_engine.opportunities.features import (
    competition_priority,
    data_completeness,
    prediction_signal_features,
)
from football.application.matches import normalize_public_status
from football.models import Match
from predictions.services.snapshots import get_official_prediction_snapshots


TARGET_MATCH_COUNT = 5
MINIMUM_MATCH_COUNT = 3
MAXIMUM_CANDIDATES = 50
MINIMUM_DIVERSITY_SCORE = 0.30
MAX_MATCHES_PER_TOURNAMENT = 2

SCORE_WEIGHTS = {
    "competition_priority": 0.30,
    "one_x_two_uncertainty": 0.15,
    "goals_interest": 0.20,
    "prediction_strength": 0.10,
    "prediction_available": 0.10,
    "data_completeness": 0.15,
}


@dataclass(frozen=True, slots=True)
class WeekendWindow:
    timezone: str
    start_at: datetime
    end_at: datetime

    @property
    def start_date(self):
        return self.start_at.astimezone(ZoneInfo(self.timezone)).date()


@dataclass(frozen=True, slots=True)
class WeekendRadarCandidate:
    match: Match
    prediction_snapshot: object | None
    score: float
    score_factors: tuple[tuple[str, float], ...]


@dataclass(frozen=True, slots=True)
class WeekendRadarSelection:
    window: WeekendWindow
    matches: tuple[WeekendRadarCandidate, ...]

    def __post_init__(self):
        if not MINIMUM_MATCH_COUNT <= len(self.matches) <= TARGET_MATCH_COUNT:
            raise ValueError("Weekend Radar selections must contain three to five matches.")
        match_ids = [candidate.match.pk for candidate in self.matches]
        if len(match_ids) != len(set(match_ids)):
            raise ValueError("Weekend Radar cannot contain a duplicate match.")


def _aware_utc(value, field_name):
    if not isinstance(value, datetime) or value.tzinfo is None or value.utcoffset() is None:
        raise ValueError(f"{field_name} must be a timezone-aware datetime.")
    return value.astimezone(timezone.utc)


def presentation_timezone_name():
    value = getattr(settings, "CONTENT_PRESENTATION_TIMEZONE", None)
    if not isinstance(value, str) or not value.strip():
        raise ValueError("CONTENT_PRESENTATION_TIMEZONE must be an explicit IANA timezone.")
    try:
        ZoneInfo(value)
    except (ZoneInfoNotFoundError, ValueError) as exc:
        raise ValueError("CONTENT_PRESENTATION_TIMEZONE must be an explicit IANA timezone.") from exc
    return value


def weekend_window(now, *, timezone_name=None):
    """Return Friday noon through Monday midnight as a UTC half-open window."""

    now_utc = _aware_utc(now, "now")
    name = timezone_name or presentation_timezone_name()
    try:
        zone = ZoneInfo(name)
    except (ZoneInfoNotFoundError, ValueError) as exc:
        raise ValueError("timezone_name must be a valid IANA timezone.") from exc
    local_now = now_utc.astimezone(zone)
    weekday = local_now.weekday()
    days_to_friday = 4 - weekday
    friday = local_now.date() + timedelta(days=days_to_friday)
    start_local = datetime.combine(friday, time(12, 0), tzinfo=zone)
    end_local = datetime.combine(friday + timedelta(days=3), time(0, 0), tzinfo=zone)
    return WeekendWindow(
        timezone=name,
        start_at=start_local.astimezone(timezone.utc),
        end_at=end_local.astimezone(timezone.utc),
    )


def _valid_snapshot(match, snapshot):
    if snapshot is None or snapshot.match_id != match.pk:
        return False
    kickoff = match.start_timestamp
    timestamps = (snapshot.created_at, snapshot.generated_at, snapshot.data_cutoff_at)
    if any(
        value is None or value.tzinfo is None or value.utcoffset() is None
        for value in timestamps
    ):
        return False
    if any(value >= kickoff for value in timestamps):
        return False
    try:
        prediction_signal_features(snapshot.markets, snapshot.markets_schema_version)
    except ValidationError:
        return False
    return True


def _prediction_factors(snapshot):
    if snapshot is None:
        return 0.0, 0.0, 0.0, 0.0
    markets = snapshot.markets
    strength, _signal_count, _coverage = prediction_signal_features(
        markets, snapshot.markets_schema_version
    )
    match_result = markets.get("match_result")
    uncertainty = 0.0
    if match_result:
        values = tuple(float(value) for value in match_result.values())
        uncertainty = 1.0 - (max(values) - min(values))
    goal_values = []
    btts = markets.get("both_teams_to_score")
    if btts:
        goal_values.append(float(btts["yes"]))
    over_25 = markets.get("total_goals", {}).get("2.5")
    if over_25:
        goal_values.append(float(over_25["over"]))
    goals_interest = max(goal_values, default=0.0)
    return 1.0, strength, uncertainty, goals_interest


def _candidate(match, snapshot, competition_priorities):
    prediction_available, strength, uncertainty, goals_interest = _prediction_factors(
        snapshot
    )
    factors = {
        "competition_priority": competition_priority(
            match.tournament_id, competition_priorities
        ),
        "one_x_two_uncertainty": uncertainty,
        "goals_interest": goals_interest,
        "prediction_strength": strength,
        "prediction_available": prediction_available,
        "data_completeness": data_completeness(match),
    }
    score = math.fsum(
        factors[name] * SCORE_WEIGHTS[name] for name in SCORE_WEIGHTS
    )
    return WeekendRadarCandidate(
        match=match,
        prediction_snapshot=snapshot,
        score=round(score, 9),
        score_factors=tuple((name, factors[name]) for name in SCORE_WEIGHTS),
    )


def _apply_diversity(candidates):
    chosen = []
    used_teams = set()
    tournament_counts = {}

    def add(candidate):
        match = candidate.match
        chosen.append(candidate)
        used_teams.update((match.home_team_id, match.away_team_id))
        tournament_counts[match.tournament_id] = (
            tournament_counts.get(match.tournament_id, 0) + 1
        )

    # First pass enforces both documented constraints.
    deferred_tournament = []
    for candidate in candidates:
        match = candidate.match
        if match.home_team_id in used_teams or match.away_team_id in used_teams:
            continue
        if (
            tournament_counts.get(match.tournament_id, 0)
            >= MAX_MATCHES_PER_TOURNAMENT
            and candidate.score >= MINIMUM_DIVERSITY_SCORE
        ):
            deferred_tournament.append(candidate)
            continue
        add(candidate)
        if len(chosen) == TARGET_MATCH_COUNT:
            return tuple(chosen)

    # Relax only tournament concentration when no qualifying alternative can
    # fill the collection. Canonical teams remain unique in every case.
    for candidate in deferred_tournament:
        match = candidate.match
        if match.home_team_id in used_teams or match.away_team_id in used_teams:
            continue
        add(candidate)
        if len(chosen) == TARGET_MATCH_COUNT:
            break
    return tuple(chosen)


def select_weekend_radar(
    *, now, match_queryset=None, competition_priorities=None, asset_root=None,
    timezone_name=None,
):
    """Select rank #1 first, or return None when fewer than three survive."""

    now_utc = _aware_utc(now, "now")
    window = weekend_window(now_utc, timezone_name=timezone_name)
    priorities = dict(competition_priorities or {})
    competition_priority(None, priorities)
    queryset = Match.objects.all() if match_queryset is None else match_queryset
    matches = list(
        queryset.filter(
            start_timestamp__gte=window.start_at,
            start_timestamp__lt=window.end_at,
            start_timestamp__gt=now_utc,
        )
        .select_related("home_team", "away_team", "tournament", "season")
        .order_by("start_timestamp", "id")[:MAXIMUM_CANDIDATES]
    )
    eligible = [
        match
        for match in matches
        if (
            normalize_public_status(match.status) == "scheduled"
            and data_completeness(match) == 1.0
            and bool(match.home_team.name.strip())
            and bool(match.away_team.name.strip())
            and bool(match.tournament.name.strip())
            and "\n" not in match.home_team.name
            and "\r" not in match.home_team.name
            and "\n" not in match.away_team.name
            and "\r" not in match.away_team.name
            and "\n" not in match.tournament.name
            and "\r" not in match.tournament.name
            and match.home_team_id != match.away_team_id
        )
    ]
    crest_ids = verified_team_crest_ids(
        (
            team_id
            for match in eligible
            for team_id in (match.home_team_id, match.away_team_id)
        ),
        asset_root=asset_root,
    )
    eligible = [
        match
        for match in eligible
        if match.home_team_id in crest_ids and match.away_team_id in crest_ids
    ]
    snapshots = get_official_prediction_snapshots(match.pk for match in eligible)
    candidates = []
    for match in eligible:
        snapshot = snapshots.get(match.pk)
        if not _valid_snapshot(match, snapshot):
            snapshot = None
        candidate = _candidate(match, snapshot, priorities)
        if candidate.score >= MINIMUM_DIVERSITY_SCORE:
            candidates.append(candidate)
    candidates.sort(
        key=lambda candidate: (
            -candidate.score,
            candidate.match.start_timestamp,
            candidate.match.pk,
        )
    )
    selected = _apply_diversity(candidates)
    if len(selected) < MINIMUM_MATCH_COUNT:
        return None
    return WeekendRadarSelection(window=window, matches=selected)
