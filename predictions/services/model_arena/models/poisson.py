"""M2: independent Poisson goals model for Magicscore Model Arena."""

from collections import Counter, defaultdict, deque

import numpy as np
from scipy.stats import skellam
from sklearn.ensemble import HistGradientBoostingRegressor

from predictions.services.magicscore_v091.constants import (
    ELO_BASE_RATING,
    ELO_HOME_ADVANTAGE,
    ELO_K_FACTOR,
    HGB_COMMON_PARAMETERS,
    STARTUP_AWAY_GOALS,
    STARTUP_HOME_GOALS,
)

from ..dataset import period_name
from ..metrics import validate_probability_vector
from ..replay import iter_kickoff_batches


MODEL_KEY = "m2_poisson"
MODEL_NAME = "M2 Independent Poisson"

FORM_WINDOW = 5
PRIOR_SHRINKAGE_MATCHES = 100.0

LAMBDA_MIN = 0.05
LAMBDA_MAX = 6.0

FEATURE_NAMES = (
    "home_elo",
    "away_elo",
    "elo_diff",
    "elo_expected_home",

    "home_matches",
    "away_matches",

    "home_recent_form",
    "away_recent_form",

    "home_recent_goals_for",
    "home_recent_goals_against",
    "away_recent_goals_for",
    "away_recent_goals_against",

    "tournament_home_goal_rate",
    "tournament_away_goal_rate",

    "tournament_p_home",
    "tournament_p_draw",
    "tournament_p_away",
)


def _average(values, default):
    if not values:
        return float(default)

    return float(
        sum(values) / len(values)
    )


class PoissonFeatureState:
    def __init__(self):
        self.ratings = {}

        self.matches_played = defaultdict(int)

        self.form = defaultdict(
            lambda: deque(maxlen=FORM_WINDOW)
        )

        self.goals_for = defaultdict(
            lambda: deque(maxlen=FORM_WINDOW)
        )

        self.goals_against = defaultdict(
            lambda: deque(maxlen=FORM_WINDOW)
        )

        self.global_outcome_counts = Counter()
        self.tournament_outcome_counts = defaultdict(
            Counter
        )

        self.global_goal_matches = 0
        self.global_home_goals = 0
        self.global_away_goals = 0

        self.tournament_goal_matches = defaultdict(int)
        self.tournament_home_goals = defaultdict(int)
        self.tournament_away_goals = defaultdict(int)

    def rating(self, team_id):
        return float(
            self.ratings.get(
                team_id,
                ELO_BASE_RATING,
            )
        )

    def expected_home(
        self,
        home_team_id,
        away_team_id,
    ):
        home = (
            self.rating(home_team_id)
            + ELO_HOME_ADVANTAGE
        )

        away = self.rating(
            away_team_id
        )

        return 1.0 / (
            1.0
            + 10.0 ** (
                (away - home) / 400.0
            )
        )

    def global_goal_rates(self):
        if self.global_goal_matches <= 0:
            return (
                STARTUP_HOME_GOALS,
                STARTUP_AWAY_GOALS,
            )

        return (
            self.global_home_goals
            / self.global_goal_matches,
            self.global_away_goals
            / self.global_goal_matches,
        )

    def tournament_goal_rates(
        self,
        tournament_id,
    ):
        count = self.tournament_goal_matches[
            tournament_id
        ]

        if count <= 0:
            return self.global_goal_rates()

        return (
            self.tournament_home_goals[
                tournament_id
            ]
            / count,
            self.tournament_away_goals[
                tournament_id
            ]
            / count,
        )

    def global_prior(self):
        total = sum(
            self.global_outcome_counts.get(
                outcome,
                0,
            )
            for outcome in (0, 1, 2)
        )

        if total <= 0:
            return (
                1.0 / 3.0,
                1.0 / 3.0,
                1.0 / 3.0,
            )

        return tuple(
            self.global_outcome_counts.get(
                outcome,
                0,
            )
            / total
            for outcome in (0, 1, 2)
        )

    def tournament_prior(
        self,
        tournament_id,
    ):
        global_prior = self.global_prior()

        counts = (
            self.tournament_outcome_counts.get(
                tournament_id
            )
        )

        if not counts:
            return global_prior

        total = sum(
            counts.get(outcome, 0)
            for outcome in (0, 1, 2)
        )

        alpha = PRIOR_SHRINKAGE_MATCHES

        return tuple(
            (
                counts.get(outcome, 0)
                + alpha
                * global_prior[outcome]
            )
            / (total + alpha)
            for outcome in (0, 1, 2)
        )

    def recent_form(
        self,
        team_id,
    ):
        return _average(
            self.form.get(team_id),
            0.5,
        )

    def build(self, target):
        home_id = target.home_team_id
        away_id = target.away_team_id

        home_elo = self.rating(
            home_id
        )

        away_elo = self.rating(
            away_id
        )

        tournament_home_rate, tournament_away_rate = (
            self.tournament_goal_rates(
                target.tournament_id
            )
        )

        prior = self.tournament_prior(
            target.tournament_id
        )

        return (
            home_elo,
            away_elo,
            home_elo - away_elo,
            self.expected_home(
                home_id,
                away_id,
            ),

            float(
                self.matches_played[
                    home_id
                ]
            ),
            float(
                self.matches_played[
                    away_id
                ]
            ),

            self.recent_form(
                home_id
            ),
            self.recent_form(
                away_id
            ),

            _average(
                self.goals_for.get(
                    home_id
                ),
                tournament_home_rate,
            ),
            _average(
                self.goals_against.get(
                    home_id
                ),
                tournament_away_rate,
            ),
            _average(
                self.goals_for.get(
                    away_id
                ),
                tournament_away_rate,
            ),
            _average(
                self.goals_against.get(
                    away_id
                ),
                tournament_home_rate,
            ),

            tournament_home_rate,
            tournament_away_rate,

            prior[0],
            prior[1],
            prior[2],
        )

    def update(self, target):
        home_id = target.home_team_id
        away_id = target.away_team_id

        home_goals = int(
            target.home_score
        )
        away_goals = int(
            target.away_score
        )

        expected_home = self.expected_home(
            home_id,
            away_id,
        )

        if target.outcome == 0:
            actual_home = 1.0
        elif target.outcome == 1:
            actual_home = 0.5
        else:
            actual_home = 0.0

        actual_away = (
            1.0 - actual_home
        )

        home_before = self.rating(
            home_id
        )

        away_before = self.rating(
            away_id
        )

        delta = (
            ELO_K_FACTOR
            * (
                actual_home
                - expected_home
            )
        )

        self.ratings[home_id] = (
            home_before + delta
        )

        self.ratings[away_id] = (
            away_before - delta
        )

        self.matches_played[
            home_id
        ] += 1

        self.matches_played[
            away_id
        ] += 1

        self.form[home_id].append(
            actual_home
        )

        self.form[away_id].append(
            actual_away
        )

        self.goals_for[
            home_id
        ].append(
            float(home_goals)
        )

        self.goals_against[
            home_id
        ].append(
            float(away_goals)
        )

        self.goals_for[
            away_id
        ].append(
            float(away_goals)
        )

        self.goals_against[
            away_id
        ].append(
            float(home_goals)
        )

        self.global_outcome_counts[
            target.outcome
        ] += 1

        self.tournament_outcome_counts[
            target.tournament_id
        ][target.outcome] += 1

        self.global_goal_matches += 1

        self.global_home_goals += (
            home_goals
        )

        self.global_away_goals += (
            away_goals
        )

        self.tournament_goal_matches[
            target.tournament_id
        ] += 1

        self.tournament_home_goals[
            target.tournament_id
        ] += home_goals

        self.tournament_away_goals[
            target.tournament_id
        ] += away_goals


def build_train_and_development_rows(
    targets,
):
    state = PoissonFeatureState()

    train_features = []
    train_home_goals = []
    train_away_goals = []
    train_match_ids = []

    development_targets = []
    development_features = []

    for _, batch in iter_kickoff_batches(
        targets
    ):
        prepared = []

        # Build every row at this kickoff before
        # any result at this kickoff enters state.
        for target in batch:
            period = period_name(
                target.kickoff
            )

            if period not in (
                "train",
                "development",
            ):
                continue

            prepared.append(
                (
                    period,
                    target,
                    state.build(target),
                )
            )

        for (
            period,
            target,
            features,
        ) in prepared:
            if period == "train":
                train_features.append(
                    features
                )

                train_home_goals.append(
                    target.home_score
                )

                train_away_goals.append(
                    target.away_score
                )

                train_match_ids.append(
                    target.match_id
                )

            elif period == "development":
                development_targets.append(
                    target
                )

                development_features.append(
                    features
                )

        # Only now may this kickoff update state.
        for target in batch:
            state.update(target)

    return {
        "train_x": np.asarray(
            train_features,
            dtype=float,
        ),
        "train_home_y": np.asarray(
            train_home_goals,
            dtype=float,
        ),
        "train_away_y": np.asarray(
            train_away_goals,
            dtype=float,
        ),
        "train_match_ids": (
            train_match_ids
        ),
        "development_targets": (
            development_targets
        ),
        "development_x": np.asarray(
            development_features,
            dtype=float,
        ),
    }


def fit_models(
    train_x,
    home_y,
    away_y,
):
    home_model = (
        HistGradientBoostingRegressor(
            loss="poisson",
            **HGB_COMMON_PARAMETERS,
        )
    )

    away_model = (
        HistGradientBoostingRegressor(
            loss="poisson",
            **HGB_COMMON_PARAMETERS,
        )
    )

    home_model.fit(
        train_x,
        home_y,
    )

    away_model.fit(
        train_x,
        away_y,
    )

    return {
        "home": home_model,
        "away": away_model,
    }


def predict_lambdas(
    models,
    features,
):
    home = np.asarray(
        models["home"].predict(
            features
        ),
        dtype=float,
    )

    away = np.asarray(
        models["away"].predict(
            features
        ),
        dtype=float,
    )

    home = np.clip(
        home,
        LAMBDA_MIN,
        LAMBDA_MAX,
    )

    away = np.clip(
        away,
        LAMBDA_MIN,
        LAMBDA_MAX,
    )

    return home, away


def lambdas_to_probabilities(
    lambda_home,
    lambda_away,
):
    """
    Independent Poisson goals imply a Skellam distribution
    for goal difference.

    This gives exact H/D/A probabilities without truncating
    the score matrix.
    """
    lambda_home = np.asarray(
        lambda_home,
        dtype=float,
    )

    lambda_away = np.asarray(
        lambda_away,
        dtype=float,
    )

    p_draw = skellam.pmf(
        0,
        lambda_home,
        lambda_away,
    )

    p_away = skellam.cdf(
        -1,
        lambda_home,
        lambda_away,
    )

    p_home = (
        1.0
        - skellam.cdf(
            0,
            lambda_home,
            lambda_away,
        )
    )

    matrix = np.column_stack(
        (
            p_home,
            p_draw,
            p_away,
        )
    )

    totals = matrix.sum(
        axis=1,
        keepdims=True,
    )

    matrix = (
        matrix / totals
    )

    for probabilities in matrix:
        validate_probability_vector(
            probabilities
        )

    return matrix
