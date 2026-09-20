"""Chronological, leakage-safe feature state for v0.9.2."""

from collections import defaultdict, deque
from dataclasses import dataclass
from datetime import datetime
from itertools import groupby

import numpy as np

from football.models import MatchStatistics
from .elo import EloTracker, age_days, decay

from .constants import (
    ELO_HALF_LIFE_DAYS,
    FORM_HALF_LIFE_DAYS,
    HISTORY_START,
    PROVIDER,
    RAW_METRICS,
    ROLLING_WINDOW,
    TRAINING_START_YEAR,
)


DIRECT_FEATURES = [
    "home_goals_for",
    "home_goals_against",
    "away_goals_for",
    "away_goals_against",
]
for _metric in RAW_METRICS:
    DIRECT_FEATURES.extend(
        [
            f"home_{_metric}_for",
            f"home_{_metric}_against",
            f"away_{_metric}_for",
            f"away_{_metric}_against",
        ]
    )
ROLLING_FEATURES = tuple(DIRECT_FEATURES)
DIRECT_FEATURES.extend(f"{name}_decay" for name in ROLLING_FEATURES)
DIRECT_FEATURES.extend(["home_elo", "away_elo", "elo_diff"])
for _side in ("home", "away"):
    DIRECT_FEATURES.extend((
        f"{_side}_days_since_last_match", f"{_side}_mean_age_last5_days",
        f"{_side}_oldest_age_last5_days", f"{_side}_history_span_last5_days",
        f"{_side}_matches_last_30d", f"{_side}_matches_last_60d",
        f"{_side}_matches_last_90d", f"{_side}_raw_value_coverage",
        f"{_side}_raw_metric_dimension_coverage", f"{_side}_missing_metric_fraction",
        f"{_side}_elo_matches", f"{_side}_elo_inactivity_days",
    ))
DIRECT_FEATURES.extend(("max_days_since_last_match", "abs_days_since_last_match_diff"))
DIRECT_FEATURES = tuple(DIRECT_FEATURES)

SOS_FEATURES = DIRECT_FEATURES + (
    "home_recent_opp_elo",
    "away_recent_opp_elo",
    "home_schedule_strength",
    "away_schedule_strength",
    "home_elo_expected_form",
    "away_elo_expected_form",
    "home_elo_residual_form",
    "away_elo_residual_form",
    "home_recent_opp_elo_decay", "away_recent_opp_elo_decay",
    "home_elo_expected_form_decay", "away_elo_expected_form_decay",
    "home_elo_residual_form_decay", "away_elo_residual_form_decay",
)


def _safe_float(value):
    try:
        return float(value) if value is not None else np.nan
    except (TypeError, ValueError):
        return np.nan


def _average(history, key):
    total = 0.0
    count = 0
    for row in history:
        value = _safe_float(row.get(key))
        if np.isfinite(value):
            total += value
            count += 1
    return total / count if count else np.nan


def weighted_average(history, key, as_of, half_life):
    """Ignore missing values; weight available history by age at as_of."""
    weights = [decay(age_days(row["kickoff"], as_of), half_life) for row in history]
    return _weighted_average(history, key, weights)


def _weighted_average(history, key, weights):
    numerator = denominator = 0.0
    for row, weight in zip(history, weights):
        value = _safe_float(row.get(key))
        if np.isfinite(value):
            numerator += weight * value
            denominator += weight
    return numerator / denominator if denominator else np.nan


def finished_statistics(*, before, start=None, available_before=None):
    """Return canonical stats rows in the research chronology."""
    start = start or datetime.fromisoformat(HISTORY_START)
    filters = {
        "provider": PROVIDER,
        "match__status": "finished",
        "match__start_timestamp__gte": start,
        "match__start_timestamp__lt": before,
        "match__home_score__isnull": False,
        "match__away_score__isnull": False,
    }
    if available_before is not None:
        filters["created_at__lt"] = available_before
    return (
        MatchStatistics.objects.filter(**filters)
        .select_related(
            "match",
            "match__home_team",
            "match__away_team",
            "match__tournament",
        )
        .order_by("match__start_timestamp", "match_id", "id")
    )


@dataclass(frozen=True)
class TrainingSample:
    match_id: int
    kickoff: datetime
    home_goals: int
    away_goals: int
    outcome: int
    direct_features: tuple
    sos_features: tuple


class FeatureState:
    """Rolling RAW, result, Elo, and SOS state shared by both HGB branches."""

    def __init__(self, form_half_life=FORM_HALF_LIFE_DAYS, elo_half_life=None, *, elo_decay=True):
        self.form_half_life = form_half_life
        self.history = defaultdict(lambda: deque(maxlen=ROLLING_WINDOW))
        self.activity = defaultdict(deque)
        self.elo = EloTracker(half_life=elo_half_life or ELO_HALF_LIFE_DAYS,
                              decay_enabled=elo_decay)
        self.processed_matches = 0
        self.last_kickoff = None

    def ready(self, home_team_id, away_team_id):
        return (
            len(self.history[home_team_id]) >= ROLLING_WINDOW
            and len(self.history[away_team_id]) >= ROLLING_WINDOW
        )

    def build(self, home_team_id, away_team_id, as_of):
        home_history = self.history[home_team_id]
        away_history = self.history[away_team_id]
        home_elo = self.elo.rating(home_team_id, as_of)
        away_elo = self.elo.rating(away_team_id, as_of)

        result = {
            "home_goals_for": _average(home_history, "goals_for"),
            "home_goals_against": _average(home_history, "goals_against"),
            "away_goals_for": _average(away_history, "goals_for"),
            "away_goals_against": _average(away_history, "goals_against"),
        }
        for metric in RAW_METRICS:
            result[f"home_{metric}_for"] = _average(
                home_history, f"{metric}_for"
            )
            result[f"home_{metric}_against"] = _average(
                home_history, f"{metric}_against"
            )
            result[f"away_{metric}_for"] = _average(
                away_history, f"{metric}_for"
            )
            result[f"away_{metric}_against"] = _average(
                away_history, f"{metric}_against"
            )

        for side, history, team_id in (("home", home_history, home_team_id), ("away", away_history, away_team_id)):
            weights = [decay(age_days(row["kickoff"], as_of), self.form_half_life) for row in history]
            for key in ("goals_for", "goals_against", *(f"{metric}_{direction}" for metric in RAW_METRICS for direction in ("for", "against"))):
                result[f"{side}_{key}_decay"] = _weighted_average(history, key, weights)
            ages = [age_days(row["kickoff"], as_of) for row in history]
            result[f"{side}_days_since_last_match"] = min(ages) if ages else np.nan
            result[f"{side}_mean_age_last5_days"] = float(np.mean(ages)) if ages else np.nan
            result[f"{side}_oldest_age_last5_days"] = max(ages) if ages else np.nan
            result[f"{side}_history_span_last5_days"] = max(ages) - min(ages) if ages else np.nan
            activity_ages = [age_days(kickoff, as_of) for kickoff in self.activity[team_id]]
            for days in (30, 60, 90):
                result[f"{side}_matches_last_{days}d"] = sum(age <= days for age in activity_ages)
            # Denominator: available rolling rows x nine metrics x two directions.
            values = [(_safe_float(row.get(f"{metric}_{direction}"))) for row in history for metric in RAW_METRICS for direction in ("for", "against")]
            coverage = sum(np.isfinite(value) for value in values) / len(values) if values else np.nan
            dimensions = [any(np.isfinite(_safe_float(row.get(f"{metric}_{direction}"))) for row in history) for metric in RAW_METRICS for direction in ("for", "against")]
            result[f"{side}_raw_value_coverage"] = coverage
            result[f"{side}_raw_metric_dimension_coverage"] = sum(dimensions) / len(dimensions)
            result[f"{side}_missing_metric_fraction"] = 1.0 - coverage
            result[f"{side}_elo_matches"] = self.elo.match_count(team_id)
            result[f"{side}_elo_inactivity_days"] = self.elo.inactivity_days(team_id, as_of)
        latest_home, latest_away = result["home_days_since_last_match"], result["away_days_since_last_match"]
        result["max_days_since_last_match"] = max(latest_home, latest_away)
        result["abs_days_since_last_match_diff"] = abs(latest_home - latest_away)

        result.update(
            home_elo=home_elo,
            away_elo=away_elo,
            elo_diff=home_elo - away_elo,
        )
        home_recent_opp_elo = _average(home_history, "opponent_elo_before")
        away_recent_opp_elo = _average(away_history, "opponent_elo_before")
        result.update(
            home_recent_opp_elo=home_recent_opp_elo,
            away_recent_opp_elo=away_recent_opp_elo,
            home_schedule_strength=(
                home_recent_opp_elo - home_elo
                if np.isfinite(home_recent_opp_elo)
                else np.nan
            ),
            away_schedule_strength=(
                away_recent_opp_elo - away_elo
                if np.isfinite(away_recent_opp_elo)
                else np.nan
            ),
            home_elo_expected_form=_average(
                home_history, "elo_expected_result"
            ),
            away_elo_expected_form=_average(
                away_history, "elo_expected_result"
            ),
            home_elo_residual_form=_average(
                home_history, "elo_result_residual"
            ),
            away_elo_residual_form=_average(
                away_history, "elo_result_residual"
            ),
        )
        for side, history in (("home", home_history), ("away", away_history)):
            weights = [decay(age_days(row["kickoff"], as_of), self.form_half_life) for row in history]
            for name, key in (("recent_opp_elo", "opponent_elo_before"), ("elo_expected_form", "elo_expected_result"), ("elo_residual_form", "elo_result_residual")):
                result[f"{side}_{name}_decay"] = _weighted_average(history, key, weights)
        return result

    def update(self, statistics):
        """Add one completed match only after callers have read pre-match state."""
        match = statistics.match
        home_id = match.home_team_id
        away_id = match.away_team_id
        kickoff = match.start_timestamp
        home_elo = self.elo.rating(home_id, kickoff)
        away_elo = self.elo.rating(away_id, kickoff)
        expected_home = self.elo.expected_home(home_id, away_id, kickoff)

        self.history[home_id].append(
            self._history_record(
                statistics, "home", home_elo, away_elo, expected_home
            )
        )
        self.history[away_id].append(
            self._history_record(
                statistics, "away", away_elo, home_elo, 1.0 - expected_home
            )
        )
        for team_id in (home_id, away_id):
            activity = self.activity[team_id]
            activity.append(kickoff)
            while activity and age_days(activity[0], kickoff) > 90:
                activity.popleft()
        self.elo.update(match)
        self.processed_matches += 1
        self.last_kickoff = max(self.last_kickoff, kickoff) if self.last_kickoff else kickoff

    @staticmethod
    def _history_record(statistics, side, team_elo, opponent_elo, expected):
        other = "away" if side == "home" else "home"
        match = statistics.match
        goals_for = match.home_score if side == "home" else match.away_score
        goals_against = match.away_score if side == "home" else match.home_score
        if goals_for > goals_against:
            actual = 1.0
        elif goals_for == goals_against:
            actual = 0.5
        else:
            actual = 0.0

        row = {
            "kickoff": match.start_timestamp,
            "season_id": getattr(match, "season_id", None),
            "goals_for": float(goals_for),
            "goals_against": float(goals_against),
            "team_elo_before": float(team_elo),
            "opponent_elo_before": float(opponent_elo),
            "elo_expected_result": float(expected),
            "elo_result_residual": float(actual - expected),
        }
        for metric in RAW_METRICS:
            row[f"{metric}_for"] = _safe_float(
                getattr(statistics, f"{side}_{metric}")
            )
            row[f"{metric}_against"] = _safe_float(
                getattr(statistics, f"{other}_{metric}")
            )
        return row


def feature_vector(features, schema):
    return np.asarray([[features.get(name, np.nan) for name in schema]], dtype=float)


def build_training_samples(cutoff, *, form_half_life=FORM_HALF_LIFE_DAYS, elo_half_life=None):
    """Build target rows before ``cutoff`` while updating state afterward."""
    state = FeatureState(form_half_life, elo_half_life)
    samples = []
    seen = set()
    rows = finished_statistics(before=cutoff).iterator(chunk_size=3000)
    for _, simultaneous in groupby(rows, key=lambda row: row.match.start_timestamp):
        pending = []
        for statistics in simultaneous:
            if statistics.match_id in seen:
                continue
            seen.add(statistics.match_id)
            pending.append(statistics)
            match = statistics.match
            if (match.start_timestamp.year >= TRAINING_START_YEAR
                    and state.ready(match.home_team_id, match.away_team_id)):
                features = state.build(match.home_team_id, match.away_team_id, match.start_timestamp)
                home_goals, away_goals = int(match.home_score), int(match.away_score)
                outcome = 0 if home_goals > away_goals else (1 if home_goals == away_goals else 2)
                samples.append(TrainingSample(
                    match_id=match.id, kickoff=match.start_timestamp,
                    home_goals=home_goals, away_goals=away_goals, outcome=outcome,
                    direct_features=tuple(features[name] for name in DIRECT_FEATURES),
                    sos_features=tuple(features[name] for name in SOS_FEATURES),
                ))
        for statistics in pending:
            state.update(statistics)
    return samples
