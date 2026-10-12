"""M16G-Rich v2 coherent totals specialist.

Research-only model.

This extends M16G v1 with the pre-defined leakage-safe FP4A
rich-only feature vector.

Important scientific constraints:

- one binary target per match: total_goals > line;
- UNDER is always 1 - P(OVER);
- bookmaker no-vig probability remains the fixed logit offset;
- rich feature set is fixed before validation;
- L2 is fixed at 1.0;
- no threshold or policy optimization;
- no prospective/product use.

The model is a specialist and may only score matches with an
eligible FP4A rich profile.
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
from .market_residual_m10 import (
    market_logit,
    sigmoid,
)
EXPERIMENT = "m16g_rich_coherent_totals_v2"

RICH_FIELD = "rich_features"

# Keep the model-service Django-free.
#
# This schema mirrors the canonical FP4A rich-only feature names.
# The historical management command verifies exact equality against
# models.rich_stats_context.RICH_FEATURE_NAMES before fitting.
RICH_METRICS = (
    "shots",
    "shots_on_goal",
    "shots_inside_box",
    "possession",
    "corners",
    "passes",
    "passes_accurate",
    "pass_accuracy",
)


def _rich_feature_names():
    names = [
        "home_rich_count_365",
        "away_rich_count_365",
        "home_rich_days_since",
        "away_rich_days_since",
    ]

    for metric in RICH_METRICS:
        names.extend(
            [
                f"home_{metric}_for5",
                f"home_{metric}_against5",
                f"away_{metric}_for5",
                f"away_{metric}_against5",
                f"home_{metric}_vs_away_defense",
                f"away_{metric}_vs_home_defense",
            ]
        )

    return tuple(names)


RICH_FEATURE_NAMES = _rich_feature_names()


M16G_RICH_FEATURES = (
    M16G_FEATURES
    + tuple(
        f"fp4a_{name}"
        for name in RICH_FEATURE_NAMES
    )
)


def _rich_array(
    row: Mapping[str, Any],
) -> np.ndarray:
    if RICH_FIELD not in row:
        raise CoherentTotalsError(
            f"{RICH_FIELD} is required"
        )

    try:
        values = np.asarray(
            row[RICH_FIELD],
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
            "rich feature width mismatch: "
            f"got {values.shape}, "
            f"expected "
            f"({len(RICH_FEATURE_NAMES)},)"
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

    values = np.concatenate(
        (
            base,
            rich,
        )
    )

    if values.shape != (
        len(M16G_RICH_FEATURES),
    ):
        raise RuntimeError(
            "unexpected M16G-Rich "
            "feature width"
        )

    return values


def feature_matrix(
    rows: Sequence[Mapping[str, Any]],
) -> np.ndarray:
    if not rows:
        return np.empty(
            (
                0,
                len(M16G_RICH_FEATURES),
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
class CoherentTotalsRichModel:
    scaler: StandardScaler
    coefficients: np.ndarray
    intercept: float
    line: float

    feature_names: tuple[str, ...] = (
        M16G_RICH_FEATURES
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
        rows: Sequence[
            Mapping[str, Any]
        ],
    ) -> np.ndarray:
        if not rows:
            return np.asarray(
                [],
                dtype=float,
            )

        x = feature_matrix(
            rows
        )

        xs = self.scaler.transform(
            x
        )

        return (
            self.intercept
            + xs
            @ np.asarray(
                self.coefficients,
                dtype=float,
            )
        )

    def predict_over(
        self,
        rows: Sequence[
            Mapping[str, Any]
        ],
    ) -> np.ndarray:
        if not rows:
            return np.asarray(
                [],
                dtype=float,
            )

        market = []

        for row in rows:
            value = float(
                row[
                    "market_probability"
                ]
            )

            if (
                not np.isfinite(value)
                or not 0.0 < value < 1.0
            ):
                raise CoherentTotalsError(
                    "market_probability "
                    "must be finite and "
                    "inside (0, 1)"
                )

            market.append(
                value
            )

        offset = market_logit(
            market,
            self.market_eps,
        )

        result = sigmoid(
            offset
            + self.correction(
                rows
            )
        )

        return np.clip(
            np.asarray(
                result,
                dtype=float,
            ),
            self.market_eps,
            1.0 - self.market_eps,
        )

    def predict_under(
        self,
        rows: Sequence[
            Mapping[str, Any]
        ],
    ) -> np.ndarray:
        return (
            1.0
            - self.predict_over(
                rows
            )
        )


def fit_coherent_totals_rich(
    rows,
    *,
    line: float,
) -> CoherentTotalsRichModel:
    """Fit fixed-offset coherent rich specialist."""

    training = select_over_rows(
        rows,
        line=line,
    )

    # select_over_rows validates the base
    # M16G contract. Validate rich contract too.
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

    width = xs.shape[1]

    def objective(
        theta: np.ndarray,
    ):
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

        p = np.asarray(
            sigmoid(z),
            dtype=float,
        )

        p = np.clip(
            p,
            EPS,
            1.0 - EPS,
        )

        logloss_sum = -np.sum(
            y * np.log(p)
            + (1.0 - y)
            * np.log(
                1.0 - p
            )
        )

        penalty = (
            0.5
            * L2_LAMBDA
            * float(
                beta @ beta
            )
        )

        residual = (
            p - y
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
                np.asarray(
                    xs.T
                    @ residual
                    + L2_LAMBDA
                    * beta,
                    dtype=float,
                ),
            )
        )

        return (
            float(
                logloss_sum
                + penalty
            ),
            gradient,
        )

    initial = np.zeros(
        width + 1,
        dtype=float,
    )

    result = minimize(
        objective,
        initial,
        jac=True,
        method="L-BFGS-B",
    )

    if not result.success:
        raise RuntimeError(
            "M16G-Rich optimizer "
            f"failed: {result.message}"
        )

    return CoherentTotalsRichModel(
        scaler=scaler,
        coefficients=np.asarray(
            result.x[1:],
            dtype=float,
        ),
        intercept=float(
            result.x[0]
        ),
        line=float(line),
        optimizer_success=bool(
            result.success
        ),
        optimizer_iterations=int(
            result.nit
        ),
        optimizer_objective=float(
            result.fun
        ),
    )
