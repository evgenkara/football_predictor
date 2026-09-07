"""Bounded canonical feature primitives; no ORM, providers or target payload reads."""
from collections import deque
from dataclasses import dataclass, field
from datetime import datetime
from math import isfinite

from django.utils.timezone import is_aware

from football.services.elo import EloTracker

WINDOWS = (5, 10, 20)
STATS = (
    "shots", "shots_on_goal", "shots_off_goal", "blocked_shots",
    "shots_inside_box", "shots_outside_box", "possession", "corners",
    "offsides", "fouls", "yellow_cards", "red_cards", "goalkeeper_saves",
    "passes", "passes_accurate", "passes_pct",
)
ENRICHMENTS = (*STATS, "xg")
CORE = (
    "matches", "points_per_match", "win_rate", "draw_rate", "loss_rate",
    "goals_for_avg", "goals_against_avg", "goal_difference_avg",
    "clean_sheet_rate", "failed_to_score_rate",
)
WINDOW_FIELDS = (*CORE, *(f"{name}_{suffix}" for name in ENRICHMENTS
                          for suffix in ("avg", "count")))
FEATURE_COLUMNS = (
    "home_prior_matches", "home_days_since_previous_match",
    "away_prior_matches", "away_days_since_previous_match",
    *(f"{side}_{scope}_last_{window}_{name}"
      for side in ("home", "away") for scope in ("overall", "venue")
      for window in WINDOWS for name in WINDOW_FIELDS),
    "elo_home", "elo_away", "elo_diff", "elo_expected_home",
    "elo_home_matches", "elo_away_matches",
)


@dataclass(frozen=True, slots=True)
class Observation:
    kickoff: datetime
    goals_for: int
    goals_against: int
    enrichment: tuple


@dataclass(slots=True)
class TeamState:
    prior_matches: int = 0
    overall: deque = field(default_factory=lambda: deque(maxlen=20))
    home: deque = field(default_factory=lambda: deque(maxlen=20))
    away: deque = field(default_factory=lambda: deque(maxlen=20))
    elo_delta: float = 0.0

    def add(self, observation, venue):
        self.prior_matches += 1
        self.overall.append(observation)
        getattr(self, venue).append(observation)


def rolling_features(history, window):
    observations = list(history)[-window:]
    count = len(observations)
    wins = sum(o.goals_for > o.goals_against for o in observations)
    draws = sum(o.goals_for == o.goals_against for o in observations)

    def avg(value):
        return value / count if count else None

    result = dict(zip(CORE, (
        count, avg(3 * wins + draws), avg(wins), avg(draws),
        avg(count - wins - draws), avg(sum(o.goals_for for o in observations)),
        avg(sum(o.goals_against for o in observations)),
        avg(sum(o.goals_for - o.goals_against for o in observations)),
        avg(sum(o.goals_against == 0 for o in observations)),
        avg(sum(o.goals_for == 0 for o in observations)),
    )))
    for index, name in enumerate(ENRICHMENTS):
        values = [o.enrichment[index] for o in observations
                  if o.enrichment[index] is not None]
        result[f"{name}_avg"] = sum(values) / len(values) if values else None
        result[f"{name}_count"] = len(values)
    return result


class PointInTimeState:
    """Only committed timestamps are feature inputs.

    Pending results use bounded per-team deques too, so even a large equal-time
    group need not be retained in RAM. Elo deltas use the group's pre-match
    ratings and are summed, making shared-team equal-time updates order-safe.
    """

    def __init__(self):
        self.teams = {}
        self.pending = {}
        self.elo = EloTracker()
        self.kickoff = None
        self.last_key = None

    def begin(self, kickoff, match_id):
        if not is_aware(kickoff):
            raise ValueError("Kickoff must be timezone-aware")
        key = (kickoff, match_id)
        if self.last_key is not None and key <= self.last_key:
            raise ValueError("Matches must be unique and ordered by kickoff, match_id")
        if self.kickoff is not None and kickoff != self.kickoff:
            self._commit()
        self.kickoff, self.last_key = kickoff, key

    def _commit(self):
        for team_id, pending in self.pending.items():
            state = self.teams.setdefault(team_id, TeamState())
            state.prior_matches += pending.prior_matches
            for scope in ("overall", "home", "away"):
                getattr(state, scope).extend(getattr(pending, scope))
            self.elo.ratings[team_id] = self.elo.rating(team_id) + pending.elo_delta
            self.elo.matches_played[team_id] = state.prior_matches
        self.pending.clear()

    def features(self, home_id, away_id, kickoff):
        # Deliberately accepts no target score, stats, raw payload or Match.
        if kickoff != self.kickoff:
            raise ValueError("Call begin before generating features")
        result = {}
        for side, team_id in (("home", home_id), ("away", away_id)):
            state = self.teams.get(team_id, TeamState())
            previous = state.overall[-1].kickoff if state.overall else None
            if previous is not None and previous >= kickoff:
                raise ValueError("History cutoff must be strictly before kickoff")
            result[f"{side}_prior_matches"] = state.prior_matches
            result[f"{side}_days_since_previous_match"] = (
                (kickoff - previous).total_seconds() / 86400 if previous else None
            )
            for scope, history in (("overall", state.overall),
                                   ("venue", getattr(state, side))):
                for window in WINDOWS:
                    result.update({f"{side}_{scope}_last_{window}_{name}": value
                                   for name, value in rolling_features(history, window).items()})
        result.update(self.elo.features(home_id, away_id))
        return result

    def stage_result(self, home_id, away_id, home_score, away_score, statistics):
        if self.kickoff is None:
            raise ValueError("Call begin before staging results")
        actual = 1.0 if home_score > away_score else 0.5 if home_score == away_score else 0.0
        change = self.elo.k_factor * (actual - self.elo.expected_home(home_id, away_id))
        for side, team_id, gf, ga, delta in (
            ("home", home_id, home_score, away_score, change),
            ("away", away_id, away_score, home_score, -change),
        ):
            values = []
            for name in ENRICHMENTS:
                value = statistics.get(f"{side}_{name}")
                values.append(value if value is not None and isfinite(value) else None)
            pending = self.pending.setdefault(team_id, TeamState())
            pending.add(Observation(self.kickoff, gf, ga, tuple(values)), side)
            pending.elo_delta += delta
