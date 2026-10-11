"""M3: direct HGB 1X2 classifier using the same FP2 data as M2."""

import numpy as np
from sklearn.ensemble import HistGradientBoostingClassifier

from predictions.services.magicscore_v091.constants import (
    HGB_COMMON_PARAMETERS,
)

from ..dataset import period_name
from ..replay import iter_kickoff_batches
from .poisson import (
    FEATURE_NAMES,
    PoissonFeatureState,
)


MODEL_KEY = "m3_direct_hgb"
MODEL_NAME = "M3 Direct HGB"

FEATURE_PACK = "FP2_ELO_FORM_GOALS_PRIORS"


def build_train_and_development_rows(targets):
    """
    Build exactly the same football feature representation as M2,
    but use final 1X2 outcome as target.

    Same-kickoff invariant:
    every row at one kickoff is built before any result from that
    kickoff enters state.
    """
    state = PoissonFeatureState()

    train_features = []
    train_labels = []
    train_match_ids = []

    development_targets = []
    development_features = []

    for _, batch in iter_kickoff_batches(targets):
        prepared = []

        # PHASE 1 — build complete kickoff batch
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

        # PHASE 2 — results become available only now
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

    classes = list(
        model.classes_
    )

    if classes != [0, 1, 2]:
        raise ValueError(
            f"Unexpected M3 class order: {classes}"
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
            "M3 did not return H/D/A probabilities"
        )

    return matrix
