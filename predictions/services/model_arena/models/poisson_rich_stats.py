"""M6: independent Poisson goals specialist using FP4A rich statistics."""

import numpy as np

from ..dataset import period_name
from ..replay import iter_kickoff_batches

from .context_features import (
    FEATURE_NAMES as FP3_FEATURE_NAMES,
)

from .poisson import (
    LAMBDA_MAX,
    LAMBDA_MIN,
    fit_models,
    lambdas_to_probabilities,
    predict_lambdas,
)

from .rich_stats_context import (
    FEATURE_NAMES,
    FEATURE_PACK,
    RichStatsFeatureState,
)


MODEL_KEY = "m6_poisson_rich_stats"
MODEL_NAME = "M6 Poisson Rich-Stats Specialist"


def build_train_and_development_rows(
    targets,
    stats_by_match,
):
    state = RichStatsFeatureState(
        stats_by_match
    )

    train_features = []
    train_home_goals = []
    train_away_goals = []
    train_match_ids = []

    development_targets = []
    development_features = []
    development_fp3_features = []
    development_match_ids = []

    for _, batch in iter_kickoff_batches(
        targets
    ):
        prepared = []

        # Build all rows BEFORE any same-kickoff result enters state.
        for target in batch:
            period = period_name(
                target.kickoff
            )

            if period not in (
                "train",
                "development",
            ):
                continue

            if not state.is_eligible(
                target
            ):
                continue

            features = state.build(
                target
            )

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

                train_home_goals.append(
                    target.home_score
                )

                train_away_goals.append(
                    target.away_score
                )

                train_match_ids.append(
                    target.match_id
                )

            else:
                development_targets.append(
                    target
                )

                development_features.append(
                    features
                )

                development_fp3_features.append(
                    features[
                        :len(
                            FP3_FEATURE_NAMES
                        )
                    ]
                )

                development_match_ids.append(
                    target.match_id
                )

        # Same-kickoff safety.
        for target in batch:
            state.update(
                target
            )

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

        "development_fp3_x": np.asarray(
            development_fp3_features,
            dtype=float,
        ),

        "development_match_ids": (
            development_match_ids
        ),
    }


__all__ = (
    "FEATURE_NAMES",
    "FEATURE_PACK",
    "FP3_FEATURE_NAMES",
    "LAMBDA_MIN",
    "LAMBDA_MAX",
    "MODEL_KEY",
    "MODEL_NAME",
    "build_train_and_development_rows",
    "fit_models",
    "predict_lambdas",
    "lambdas_to_probabilities",
)
