"""Frozen online attack/defense branch."""

import math
from collections import defaultdict

from .constants import (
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


class AttackDefenseState:
    def __init__(self):
        self.attack = defaultdict(float)
        self.defense = defaultdict(float)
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

    def expected_goals(self, home_team_id, away_team_id, tournament_id):
        base_home, base_away = self.baselines(tournament_id)
        lambda_home = base_home * math.exp(
            self.attack[home_team_id] - self.defense[away_team_id]
        )
        lambda_away = base_away * math.exp(
            self.attack[away_team_id] - self.defense[home_team_id]
        )
        return (
            float(min(LAMBDA_MAX, max(LAMBDA_MIN, lambda_home))),
            float(min(LAMBDA_MAX, max(LAMBDA_MIN, lambda_away))),
        )

    def predict(self, home_team_id, away_team_id, tournament_id):
        lambda_home, lambda_away = self.expected_goals(
            home_team_id, away_team_id, tournament_id
        )
        return {
            "lambda_home": lambda_home,
            "lambda_away": lambda_away,
            **skellam_1x2(lambda_home, lambda_away),
        }

    def update(self, home_team_id, away_team_id, tournament_id, home_goals, away_goals):
        """Apply the result using lambdas and baselines from prior state only."""
        lambda_home, lambda_away = self.expected_goals(
            home_team_id, away_team_id, tournament_id
        )
        home_attack = self.attack[home_team_id]
        home_defense = self.defense[home_team_id]
        away_attack = self.attack[away_team_id]
        away_defense = self.defense[away_team_id]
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

    @staticmethod
    def _clip(value):
        return float(
            min(
                ATTACK_DEFENSE_RATING_LIMIT,
                max(-ATTACK_DEFENSE_RATING_LIMIT, value),
            )
        )
