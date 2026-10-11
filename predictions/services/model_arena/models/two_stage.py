"""M4: two-stage Draw vs Non-Draw -> Home vs Away model."""

import numpy as np
from sklearn.ensemble import HistGradientBoostingClassifier

from predictions.services.magicscore_v091.constants import (
    HGB_COMMON_PARAMETERS,
)

from ..dataset import period_name
from ..metrics import validate_probability_vector
from ..replay import iter_kickoff_batches
from .context_features import (
    FEATURE_NAMES,
    ContextFeatureState,
)


MODEL_KEY = "m4_two_stage"
MODEL_NAME = "M4 Two-Stage Draw/H-A"
FEATURE_PACK = "FP3_CONTEXT"


def build_train_and_development_rows(targets):
    state = ContextFeatureState()

    train_x = []
    train_outcomes = []
    train_match_ids = []

    development_x = []
    development_targets = []

    for _, batch in iter_kickoff_batches(targets):
        prepared = []

        # Build every feature vector first.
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

        for period, target, features in prepared:
            if period == "train":
                train_x.append(features)
                train_outcomes.append(
                    target.outcome
                )
                train_match_ids.append(
                    target.match_id
                )

            elif period == "development":
                development_x.append(
                    features
                )
                development_targets.append(
                    target
                )

        # Same-kickoff results enter state only now.
        for target in batch:
            state.update(target)

    return {
        "train_x": np.asarray(
            train_x,
            dtype=float,
        ),
        "train_outcomes": np.asarray(
            train_outcomes,
            dtype=int,
        ),
        "train_match_ids": train_match_ids,
        "development_x": np.asarray(
            development_x,
            dtype=float,
        ),
        "development_targets": (
            development_targets
        ),
    }


def fit_models(
    train_x,
    outcomes,
):
    # ----------------------------------------------------------
    # Stage A: DRAW vs NON-DRAW
    # 1 = draw
    # 0 = non-draw
    # ----------------------------------------------------------

    draw_y = (
        outcomes == 1
    ).astype(int)

    draw_model = (
        HistGradientBoostingClassifier(
            loss="log_loss",
            **HGB_COMMON_PARAMETERS,
        )
    )

    draw_model.fit(
        train_x,
        draw_y,
    )

    if list(draw_model.classes_) != [0, 1]:
        raise ValueError(
            "Unexpected draw-model classes"
        )

    # ----------------------------------------------------------
    # Stage B: HOME vs AWAY
    # trained ONLY on actual non-draws
    #
    # 1 = home
    # 0 = away
    # ----------------------------------------------------------

    side_mask = outcomes != 1

    side_x = train_x[
        side_mask
    ]

    side_outcomes = outcomes[
        side_mask
    ]

    side_y = (
        side_outcomes == 0
    ).astype(int)

    side_model = (
        HistGradientBoostingClassifier(
            loss="log_loss",
            **HGB_COMMON_PARAMETERS,
        )
    )

    side_model.fit(
        side_x,
        side_y,
    )

    if list(side_model.classes_) != [0, 1]:
        raise ValueError(
            "Unexpected side-model classes"
        )

    return {
        "draw": draw_model,
        "side": side_model,
        "side_training_count": int(
            len(side_y)
        ),
    }


def predict_probabilities(
    models,
    features,
):
    draw_matrix = (
        models["draw"].predict_proba(
            features
        )
    )

    side_matrix = (
        models["side"].predict_proba(
            features
        )
    )

    draw_classes = list(
        models["draw"].classes_
    )

    side_classes = list(
        models["side"].classes_
    )

    draw_index = (
        draw_classes.index(1)
    )

    home_index = (
        side_classes.index(1)
    )

    p_draw = draw_matrix[
        :,
        draw_index,
    ]

    p_home_given_non_draw = (
        side_matrix[
            :,
            home_index,
        ]
    )

    non_draw = (
        1.0 - p_draw
    )

    p_home = (
        non_draw
        * p_home_given_non_draw
    )

    p_away = (
        non_draw
        * (
            1.0
            - p_home_given_non_draw
        )
    )

    probabilities = np.column_stack(
        (
            p_home,
            p_draw,
            p_away,
        )
    )

    probabilities /= (
        probabilities.sum(
            axis=1,
            keepdims=True,
        )
    )

    for row in probabilities:
        validate_probability_vector(
            row
        )

    return probabilities
