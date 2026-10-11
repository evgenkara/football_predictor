"""M1: leakage-safe Elo + multinomial logistic regression."""

from collections import Counter, defaultdict, deque

import numpy as np
from sklearn.linear_model import LogisticRegression
from sklearn.pipeline import Pipeline
from sklearn.preprocessing import StandardScaler

from predictions.services.magicscore_v091.constants import (
    ELO_BASE_RATING,
    ELO_HOME_ADVANTAGE,
    ELO_K_FACTOR,
)

from ..dataset import period_name
from ..replay import iter_kickoff_batches


MODEL_KEY = "m1_elo_logistic"
MODEL_NAME = "M1 Elo Logistic"

FORM_WINDOW = 5
PRIOR_SHRINKAGE_MATCHES = 100.0

FEATURE_NAMES = (
    "home_elo",
    "away_elo",
    "elo_diff",
    "elo_expected_home",
    "home_matches",
    "away_matches",
    "home_recent_form",
    "away_recent_form",
    "tournament_p_home",
    "tournament_p_draw",
    "tournament_p_away",
)

MODEL_PARAMETERS = {
    "C": 1.0,
    "solver": "lbfgs",
    "max_iter": 1000,
}


class EloLogisticState:
    """
    Online football state.

    IMPORTANT:
    callers build every feature row for one kickoff batch
    before calling update() for any match in that batch.
    """

    def __init__(self):
        self.ratings = {}
        self.matches_played = defaultdict(int)
        self.form = defaultdict(
            lambda: deque(maxlen=FORM_WINDOW)
        )

        self.global_counts = Counter()
        self.tournament_counts = defaultdict(Counter)

    def rating(self, team_id):
        return float(
            self.ratings.get(
                team_id,
                ELO_BASE_RATING,
            )
        )

    def expected_home(self, home_team_id, away_team_id):
        home = (
            self.rating(home_team_id)
            + ELO_HOME_ADVANTAGE
        )
        away = self.rating(away_team_id)

        return 1.0 / (
            1.0
            + 10.0 ** ((away - home) / 400.0)
        )

    def _global_prior(self):
        total = sum(
            self.global_counts.get(outcome, 0)
            for outcome in (0, 1, 2)
        )

        if total <= 0:
            return (
                1.0 / 3.0,
                1.0 / 3.0,
                1.0 / 3.0,
            )

        return tuple(
            self.global_counts.get(outcome, 0)
            / total
            for outcome in (0, 1, 2)
        )

    def tournament_prior(self, tournament_id):
        global_prior = self._global_prior()

        counts = self.tournament_counts.get(
            tournament_id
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
                + alpha * global_prior[outcome]
            )
            / (total + alpha)
            for outcome in (0, 1, 2)
        )

    def recent_form(self, team_id):
        history = self.form.get(team_id)

        if not history:
            return 0.5

        return float(
            sum(history) / len(history)
        )

    def build(self, target):
        home_elo = self.rating(
            target.home_team_id
        )
        away_elo = self.rating(
            target.away_team_id
        )

        prior = self.tournament_prior(
            target.tournament_id
        )

        return (
            home_elo,
            away_elo,
            home_elo - away_elo,
            self.expected_home(
                target.home_team_id,
                target.away_team_id,
            ),
            float(
                self.matches_played[
                    target.home_team_id
                ]
            ),
            float(
                self.matches_played[
                    target.away_team_id
                ]
            ),
            self.recent_form(
                target.home_team_id
            ),
            self.recent_form(
                target.away_team_id
            ),
            prior[0],
            prior[1],
            prior[2],
        )

    def update(self, target):
        home_id = target.home_team_id
        away_id = target.away_team_id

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

        actual_away = 1.0 - actual_home

        home_before = self.rating(home_id)
        away_before = self.rating(away_id)

        delta = (
            ELO_K_FACTOR
            * (actual_home - expected_home)
        )

        self.ratings[home_id] = (
            home_before + delta
        )
        self.ratings[away_id] = (
            away_before - delta
        )

        self.matches_played[home_id] += 1
        self.matches_played[away_id] += 1

        self.form[home_id].append(
            actual_home
        )
        self.form[away_id].append(
            actual_away
        )

        self.global_counts[
            target.outcome
        ] += 1

        self.tournament_counts[
            target.tournament_id
        ][target.outcome] += 1


def build_train_and_development_rows(targets):
    """
    Replay history -> train -> development once.

    Train and development features are built from state
    strictly preceding each kickoff.

    Every match at one kickoff sees identical pre-kickoff
    state with respect to all other matches in that batch.
    """
    state = EloLogisticState()

    train_features = []
    train_labels = []
    train_match_ids = []

    development_targets = []
    development_features = []

    for _, batch in iter_kickoff_batches(targets):
        prepared = []

        # PHASE 1:
        # build ALL rows before any result at this kickoff
        # is allowed to update state.
        for target in batch:
            period = period_name(
                target.kickoff
            )

            if period not in (
                "train",
                "development",
            ):
                continue

            features = state.build(target)

            prepared.append(
                (
                    period,
                    target,
                    features,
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
                train_labels.append(
                    target.outcome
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

        # PHASE 2:
        # only now may this kickoff's results enter state.
        for target in batch:
            state.update(target)

    return {
        "train_x": np.asarray(
            train_features,
            dtype=float,
        ),
        "train_y": np.asarray(
            train_labels,
            dtype=int,
        ),
        "train_match_ids": train_match_ids,
        "development_targets": (
            development_targets
        ),
        "development_x": np.asarray(
            development_features,
            dtype=float,
        ),
    }


def fit_model(train_x, train_y):
    model = Pipeline(
        steps=[
            (
                "scale",
                StandardScaler(),
            ),
            (
                "classifier",
                LogisticRegression(
                    **MODEL_PARAMETERS
                ),
            ),
        ]
    )

    model.fit(
        train_x,
        train_y,
    )

    classes = list(
        model.named_steps[
            "classifier"
        ].classes_
    )

    if classes != [0, 1, 2]:
        raise ValueError(
            f"Unexpected M1 class order: {classes}"
        )

    return model


def predict_probabilities(model, features):
    probabilities = model.predict_proba(
        features
    )

    if probabilities.shape[1] != 3:
        raise ValueError(
            "M1 did not return three 1X2 probabilities"
        )

    return probabilities
