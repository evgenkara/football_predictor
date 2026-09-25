"""M16G Compact coherent totals development model.

Pre-declared compact FP4A feature set.

Scientific contract:
- market probability is the fixed logit offset;
- one target per match: total goals > 2.5;
- UNDER = 1 - OVER exactly;
- fixed feature set;
- fixed L2=1.0;
- no threshold tuning;
- no prospective/product use.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Mapping, Sequence

import numpy as np
from scipy.optimize import minimize
from sklearn.preprocessing import StandardScaler

from .coherent_totals_m16 import (
    EPS,
    L2_LAMBDA,
    M16G_FEATURES,
    CoherentTotalsError,
    feature_vector as base_feature_vector,
    select_over_rows,
)
from .coherent_totals_m16_rich import (
    RICH_FEATURE_NAMES,
)
from .market_residual_m10 import (
    market_logit,
    sigmoid,
)


EXPERIMENT = "m16g_compact_coherent_totals_dev_v1"


# Chosen BEFORE walk-forward evaluation.
#
# Football rationale:
# - recency / reliability of rich observations;
# - shot quality proxy via shots on target;
# - territorial/box pressure via shots inside box;
# - attack-vs-opponent-defense matchup.
COMPACT_RICH_FEATURES = (
    "home_rich_count_365",
    "away_rich_count_365",
    "home_rich_days_since",
    "away_rich_days_since",

    "home_shots_on_goal_for5",
    "home_shots_on_goal_against5",
    "away_shots_on_goal_for5",
    "away_shots_on_goal_against5",

    "home_shots_inside_box_for5",
    "home_shots_inside_box_against5",
    "away_shots_inside_box_for5",
    "away_shots_inside_box_against5",

    "home_shots_on_goal_vs_away_defense",
    "away_shots_on_goal_vs_home_defense",

    "home_shots_inside_box_vs_away_defense",
    "away_shots_inside_box_vs_home_defense",
)


if len(set(COMPACT_RICH_FEATURES)) != len(
    COMPACT_RICH_FEATURES
):
    raise RuntimeError(
        "duplicate compact rich feature"
    )


for name in COMPACT_RICH_FEATURES:
    if name not in RICH_FEATURE_NAMES:
        raise RuntimeError(
            f"unknown FP4A rich feature: {name}"
        )


COMPACT_RICH_INDICES = tuple(
    RICH_FEATURE_NAMES.index(name)
    for name in COMPACT_RICH_FEATURES
)


M16G_COMPACT_FEATURES = (
    M16G_FEATURES
    + tuple(
        f"fp4a_{name}"
        for name in COMPACT_RICH_FEATURES
    )
)


def _rich_array(
    row: Mapping[str, Any],
) -> np.ndarray:
    if "rich_features" not in row:
        raise CoherentTotalsError(
            "rich_features is required"
        )

    try:
        values = np.asarray(
            row["rich_features"],
            dtype=float,
        )
    except (TypeError, ValueError) as exc:
        raise CoherentTotalsError(
            "rich_features must be numeric"
        ) from exc

    if values.shape != (
        len(RICH_FEATURE_NAMES),
    ):
        raise CoherentTotalsError(
            "rich feature width mismatch"
        )

    if not np.all(
        np.isfinite(values)
    ):
        raise CoherentTotalsError(
            "rich_features must be finite"
        )

    return values


def feature_vector(
    row: Mapping[str, Any],
) -> np.ndarray:
    base = base_feature_vector(
        row
    )

    rich = _rich_array(
        row
    )

    compact = rich[
        list(
            COMPACT_RICH_INDICES
        )
    ]

    result = np.concatenate(
        (
            base,
            compact,
        )
    )

    if result.shape != (
        len(M16G_COMPACT_FEATURES),
    ):
        raise RuntimeError(
            "compact feature width mismatch"
        )

    return result


def feature_matrix(
    rows: Sequence[
        Mapping[str, Any]
    ],
) -> np.ndarray:
    if not rows:
        return np.empty(
            (
                0,
                len(
                    M16G_COMPACT_FEATURES
                ),
            ),
            dtype=float,
        )

    return np.asarray(
        [
            feature_vector(row)
            for row in rows
        ],
        dtype=float,
    )


@dataclass
class CoherentTotalsCompactModel:
    scaler: StandardScaler
    coefficients: np.ndarray
    intercept: float
    line: float

    feature_names: tuple[str, ...] = (
        M16G_COMPACT_FEATURES
    )

    market_eps: float = EPS
    l2_lambda: float = L2_LAMBDA

    optimizer_success: bool = True
    optimizer_iterations: int = 0
    optimizer_objective: float = float(
        "nan"
    )

    def correction(
        self,
        rows,
    ) -> np.ndarray:
        if not rows:
            return np.asarray(
                [],
                dtype=float,
            )

        x = feature_matrix(
            rows
        )

        return (
            self.intercept
            + self.scaler.transform(x)
            @ np.asarray(
                self.coefficients,
                dtype=float,
            )
        )

    def predict_over(
        self,
        rows,
    ) -> np.ndarray:
        if not rows:
            return np.asarray(
                [],
                dtype=float,
            )

        offset = market_logit(
            [
                float(
                    row[
                        "market_probability"
                    ]
                )
                for row in rows
            ],
            self.market_eps,
        )

        probability = sigmoid(
            offset
            + self.correction(
                rows
            )
        )

        return np.clip(
            np.asarray(
                probability,
                dtype=float,
            ),
            self.market_eps,
            1.0 - self.market_eps,
        )

    def predict_under(
        self,
        rows,
    ) -> np.ndarray:
        return (
            1.0
            - self.predict_over(
                rows
            )
        )


def fit_coherent_totals_compact(
    rows,
    *,
    line: float,
) -> CoherentTotalsCompactModel:

    training = select_over_rows(
        rows,
        line=line,
    )

    x = feature_matrix(
        training
    )

    y = np.asarray(
        [
            row["hit"]
            for row in training
        ],
        dtype=float,
    )

    scaler = StandardScaler()

    xs = scaler.fit_transform(
        x
    )

    offset = market_logit(
        [
            float(
                row[
                    "market_probability"
                ]
            )
            for row in training
        ],
        EPS,
    )

    def objective(theta):
        intercept = float(
            theta[0]
        )

        beta = np.asarray(
            theta[1:],
            dtype=float,
        )

        z = (
            offset
            + intercept
            + xs @ beta
        )

        p = np.clip(
            np.asarray(
                sigmoid(z),
                dtype=float,
            ),
            EPS,
            1.0 - EPS,
        )

        residual = (
            p - y
        )

        loss = (
            -np.sum(
                y * np.log(p)
                + (1.0 - y)
                * np.log(
                    1.0 - p
                )
            )
            + 0.5
            * L2_LAMBDA
            * float(
                beta @ beta
            )
        )

        gradient = np.concatenate(
            (
                [
                    float(
                        np.sum(
                            residual
                        )
                    )
                ],
                xs.T @ residual
                + L2_LAMBDA
                * beta,
            )
        )

        return (
            float(loss),
            np.asarray(
                gradient,
                dtype=float,
            ),
        )

    result = minimize(
        objective,
        np.zeros(
            x.shape[1] + 1,
            dtype=float,
        ),
        jac=True,
        method="L-BFGS-B",
    )

    if not result.success:
        raise RuntimeError(
            "M16G Compact optimizer "
            f"failed: {result.message}"
        )

    return CoherentTotalsCompactModel(
        scaler=scaler,
        coefficients=np.asarray(
            result.x[1:],
            dtype=float,
        ),
        intercept=float(
            result.x[0]
        ),
        line=float(line),
        optimizer_success=True,
        optimizer_iterations=int(
            result.nit
        ),
        optimizer_objective=float(
            result.fun
        ),
    )
