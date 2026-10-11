"""M3b: Direct HGB using FP3 contextual feature pack."""

import numpy as np
from sklearn.ensemble import HistGradientBoostingClassifier

from predictions.services.magicscore_v091.constants import (
    HGB_COMMON_PARAMETERS,
)

from ..dataset import period_name
from ..replay import iter_kickoff_batches
from .context_features import (
    FEATURE_NAMES,
    FEATURE_PACK,
    ContextFeatureState,
)


MODEL_KEY = "m3b_direct_hgb_context"
MODEL_NAME = "M3b Direct HGB Context"


def build_train_and_development_rows(
    targets,
):
    state = ContextFeatureState()

    train_features = []
    train_labels = []
    train_match_ids = []

    development_targets = []
    development_features = []

    for _, batch in iter_kickoff_batches(
        targets
    ):
        prepared = []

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


def fit_model(
    train_x,
    train_y,
):
    model = HistGradientBoostingClassifier(
        loss="log_loss",
        **HGB_COMMON_PARAMETERS,
    )

    model.fit(
        train_x,
        train_y,
    )

    if list(
        model.classes_
    ) != [0, 1, 2]:
        raise ValueError(
            "Unexpected M3b class order"
        )

    return model


def predict_probabilities(
    model,
    features,
):
    """Return validated-shape H/D/A probability matrix."""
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
            "M3b did not return H/D/A probabilities"
        )

    return matrix
