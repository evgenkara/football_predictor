"""M2b: independent Poisson goals model using FP3 contextual features."""

import numpy as np

from ..dataset import period_name
from ..replay import iter_kickoff_batches
from .context_features import (
    FEATURE_NAMES,
    FEATURE_PACK,
    ContextFeatureState,
)
from .poisson import (
    LAMBDA_MAX,
    LAMBDA_MIN,
    fit_models,
    lambdas_to_probabilities,
    predict_lambdas,
)


MODEL_KEY = "m2b_poisson_context"
MODEL_NAME = "M2b Poisson Context"


def build_train_and_development_rows(targets):
    state = ContextFeatureState()

    train_features = []
    train_home_goals = []
    train_away_goals = []
    train_match_ids = []

    development_targets = []
    development_features = []

    for _, batch in iter_kickoff_batches(targets):
        prepared = []

        # Build every feature row before any result
        # at the same kickoff enters state.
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

        # Only now may results at this kickoff update state.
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


__all__ = (
    "FEATURE_NAMES",
    "FEATURE_PACK",
    "LAMBDA_MIN",
    "LAMBDA_MAX",
    "MODEL_KEY",
    "MODEL_NAME",
    "build_train_and_development_rows",
    "fit_models",
    "predict_lambdas",
    "lambdas_to_probabilities",
)
