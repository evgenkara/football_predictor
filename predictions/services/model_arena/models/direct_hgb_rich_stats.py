"""M5: Direct HGB Rich-Stats Specialist using FP4A."""

import numpy as np
from sklearn.ensemble import (
    HistGradientBoostingClassifier,
)

from predictions.services.magicscore_v091.constants import (
    HGB_COMMON_PARAMETERS,
)

from ..dataset import period_name
from ..replay import iter_kickoff_batches
from .context_features import (
    FEATURE_NAMES as FP3_FEATURE_NAMES,
)
from .rich_stats_context import (
    FEATURE_NAMES,
    FEATURE_PACK,
    RichStatsFeatureState,
)


MODEL_KEY = (
    "m5_direct_hgb_rich_stats"
)

MODEL_NAME = (
    "M5 Direct HGB Rich-Stats Specialist"
)


def build_train_and_development_rows(
    targets,
    stats_by_match,
):
    state = RichStatsFeatureState(
        stats_by_match
    )

    train_features = []
    train_labels = []
    train_match_ids = []

    development_targets = []
    development_features = []
    development_fp3_features = []
    development_match_ids = []

    for _, batch in iter_kickoff_batches(
        targets
    ):
        prepared = []

        # --------------------------------------------------
        # Build ALL features before any result/stat from this
        # kickoff enters state.
        # --------------------------------------------------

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

                train_labels.append(
                    target.outcome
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

        # --------------------------------------------------
        # Update only AFTER complete same-kickoff batch.
        # --------------------------------------------------

        for target in batch:
            state.update(
                target
            )

    return {
        "train_x": np.asarray(
            train_features,
            dtype=float,
        ),

        "train_y": np.asarray(
            train_labels,
            dtype=int,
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

        "development_fp3_x": (
            np.asarray(
                development_fp3_features,
                dtype=float,
            )
        ),

        "development_match_ids": (
            development_match_ids
        ),
    }


def fit_model(
    train_x,
    train_y,
):
    model = (
        HistGradientBoostingClassifier(
            loss="log_loss",
            **HGB_COMMON_PARAMETERS,
        )
    )

    model.fit(
        train_x,
        train_y,
    )

    if list(
        model.classes_
    ) != [
        0,
        1,
        2,
    ]:
        raise ValueError(
            "Unexpected M5 class order"
        )

    return model


def predict_probabilities(
    model,
    features,
):
    matrix = np.asarray(
        model.predict_proba(
            features
        ),
        dtype=float,
    )

    if (
        matrix.ndim != 2
        or matrix.shape[1] != 3
    ):
        raise ValueError(
            "M5 did not return "
            "H/D/A probabilities"
        )

    return matrix
