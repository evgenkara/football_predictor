"""Frozen online attack/defense branch."""

import math
from collections import defaultdict

from .constants import (
    AD_HALF_LIFE_DAYS,
    ATTACK_DEFENSE_LEARNING_RATE,
    ATTACK_DEFENSE_RATING_LIMIT,
    ATTACK_DEFENSE_RATING_SHRINK,
    AWAY_BASELINE_MAX,
    AWAY_BASELINE_MIN,
    HOME_BASELINE_MAX,
    HOME_BASELINE_MIN,
    LAMBDA_MAX,
    LAMBDA_MIN,
    MIN_GLOBAL_MATCHES,
    MIN_TOURNAMENT_MATCHES,
    STARTUP_AWAY_GOALS,
    STARTUP_HOME_GOALS,
)
from .markets import skellam_1x2
from .elo import age_days, decay


class AttackDefenseState:
    def __init__(self, half_life=AD_HALF_LIFE_DAYS, *, decay_enabled=True):
        self.half_life = half_life
        self.decay_enabled = decay_enabled
        self.attack = defaultdict(float)
        self.defense = defaultdict(float)
        self.last_seen = {}
        self.tournament_goal_env = defaultdict(lambda: [0, 0.0, 0.0])
        self.global_matches = 0
        self.global_home_goals = 0.0
        self.global_away_goals = 0.0

    def baselines(self, tournament_id):
        tournament = self.tournament_goal_env[tournament_id]
        if tournament[0] >= MIN_TOURNAMENT_MATCHES:
            home = tournament[1] / tournament[0]
            away = tournament[2] / tournament[0]
        elif self.global_matches >= MIN_GLOBAL_MATCHES:
            home = self.global_home_goals / self.global_matches
            away = self.global_away_goals / self.global_matches
        else:
            home = STARTUP_HOME_GOALS
            away = STARTUP_AWAY_GOALS
        return (
            float(min(HOME_BASELINE_MAX, max(HOME_BASELINE_MIN, home))),
            float(min(AWAY_BASELINE_MAX, max(AWAY_BASELINE_MIN, away))),
        )

    def effective(self, team_id, as_of):
        last_seen = self.last_seen.get(team_id)
        age = age_days(last_seen, as_of) if last_seen is not None else None
        factor = 1.0 if age is None or not self.decay_enabled else decay(age, self.half_life)
        return self.attack[team_id] * factor, self.defense[team_id] * factor

    def expected_goals(self, home_team_id, away_team_id, tournament_id, as_of):
        base_home, base_away = self.baselines(tournament_id)
        home_attack, home_defense = self.effective(home_team_id, as_of)
        away_attack, away_defense = self.effective(away_team_id, as_of)
        lambda_home = base_home * math.exp(
            home_attack - away_defense
        )
        lambda_away = base_away * math.exp(
            away_attack - home_defense
        )
        return (
            float(min(LAMBDA_MAX, max(LAMBDA_MIN, lambda_home))),
            float(min(LAMBDA_MAX, max(LAMBDA_MIN, lambda_away))),
        )

    def predict(self, home_team_id, away_team_id, tournament_id, as_of):
        lambda_home, lambda_away = self.expected_goals(
            home_team_id, away_team_id, tournament_id, as_of
        )
        return {
            "lambda_home": lambda_home,
            "lambda_away": lambda_away,
            **skellam_1x2(lambda_home, lambda_away),
        }

    def update(self, home_team_id, away_team_id, tournament_id, home_goals, away_goals, kickoff):
        """Apply the result using lambdas and baselines from prior state only."""
        lambda_home, lambda_away = self.expected_goals(
            home_team_id, away_team_id, tournament_id, kickoff
        )
        home_attack, home_defense = self.effective(home_team_id, kickoff)
        away_attack, away_defense = self.effective(away_team_id, kickoff)
        error_home = home_goals - lambda_home
        error_away = away_goals - lambda_away

        self.attack[home_team_id] = self._clip(
            ATTACK_DEFENSE_RATING_SHRINK * home_attack
            + ATTACK_DEFENSE_LEARNING_RATE * error_home
        )
        self.defense[away_team_id] = self._clip(
            ATTACK_DEFENSE_RATING_SHRINK * away_defense
            - ATTACK_DEFENSE_LEARNING_RATE * error_home
        )
        self.attack[away_team_id] = self._clip(
            ATTACK_DEFENSE_RATING_SHRINK * away_attack
            + ATTACK_DEFENSE_LEARNING_RATE * error_away
        )
        self.defense[home_team_id] = self._clip(
            ATTACK_DEFENSE_RATING_SHRINK * home_defense
            - ATTACK_DEFENSE_LEARNING_RATE * error_away
        )

        tournament = self.tournament_goal_env[tournament_id]
        tournament[0] += 1
        tournament[1] += home_goals
        tournament[2] += away_goals
        self.global_matches += 1
        self.global_home_goals += home_goals
        self.global_away_goals += away_goals
        self.last_seen[home_team_id] = kickoff
        self.last_seen[away_team_id] = kickoff

    @staticmethod
    def _clip(value):
        return float(
            min(
                ATTACK_DEFENSE_RATING_LIMIT,
                max(-ATTACK_DEFENSE_RATING_LIMIT, value),
            )
        )
