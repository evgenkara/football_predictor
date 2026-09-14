"""Chronological, leakage-safe feature state for v0.9.1."""

from collections import defaultdict, deque
from dataclasses import dataclass
from datetime import datetime

import numpy as np

from football.models import MatchStatistics
from football.services.elo import EloTracker

from .constants import (
    ELO_BASE_RATING,
    ELO_HOME_ADVANTAGE,
    ELO_K_FACTOR,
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
DIRECT_FEATURES.extend(["home_elo", "away_elo", "elo_diff"])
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
)


def _safe_float(value):
    try:
        return float(value) if value is not None else np.nan
    except (TypeError, ValueError):
        return np.nan


def _average(history, key):
    values = []
    for row in history:
        value = _safe_float(row.get(key))
        if np.isfinite(value):
            values.append(value)
    return float(np.mean(values)) if values else np.nan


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

    def __init__(self):
        self.history = defaultdict(lambda: deque(maxlen=ROLLING_WINDOW))
        self.elo = EloTracker(
            base_rating=ELO_BASE_RATING,
            k_factor=ELO_K_FACTOR,
            home_advantage=ELO_HOME_ADVANTAGE,
        )
        self.processed_matches = 0
        self.last_kickoff = None

    def ready(self, home_team_id, away_team_id):
        return (
            len(self.history[home_team_id]) >= ROLLING_WINDOW
            and len(self.history[away_team_id]) >= ROLLING_WINDOW
        )

    def build(self, home_team_id, away_team_id):
        home_history = self.history[home_team_id]
        away_history = self.history[away_team_id]
        home_elo = self.elo.rating(home_team_id)
        away_elo = self.elo.rating(away_team_id)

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
        return result

    def update(self, statistics):
        """Add one completed match only after callers have read pre-match state."""
        match = statistics.match
        home_id = match.home_team_id
        away_id = match.away_team_id
        home_elo = self.elo.rating(home_id)
        away_elo = self.elo.rating(away_id)
        expected_home = self.elo.expected_home(home_id, away_id)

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
        self.elo.update(match)
        self.processed_matches += 1
        self.last_kickoff = match.start_timestamp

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


def build_training_samples(cutoff):
    """Build target rows before ``cutoff`` while updating state afterward."""
    state = FeatureState()
    samples = []
    seen = set()
    for statistics in finished_statistics(before=cutoff).iterator(chunk_size=3000):
        if statistics.match_id in seen:
            continue
        seen.add(statistics.match_id)
        match = statistics.match
        if (
            match.start_timestamp.year >= TRAINING_START_YEAR
            and state.ready(match.home_team_id, match.away_team_id)
        ):
            features = state.build(match.home_team_id, match.away_team_id)
            home_goals = int(match.home_score)
            away_goals = int(match.away_score)
            outcome = 0 if home_goals > away_goals else (1 if home_goals == away_goals else 2)
            samples.append(
                TrainingSample(
                    match_id=match.id,
                    kickoff=match.start_timestamp,
                    home_goals=home_goals,
                    away_goals=away_goals,
                    outcome=outcome,
                    direct_features=tuple(features[name] for name in DIRECT_FEATURES),
                    sos_features=tuple(features[name] for name in SOS_FEATURES),
                )
            )
        state.update(statistics)
    return samples
