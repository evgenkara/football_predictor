"""M16X coherent O/U2.5 xG specialist.

Research/development only.

Architecture:
    fixed market logit offset
    + existing M16G base features
    + lagged xG features

Only historical matches strictly before the target kickoff may
contribute xG features.

No target-match statistics.
No target lineups.
No target injuries.
No threshold tuning.
No prospective/product use.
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


EXPERIMENT = "m16x_coherent_totals_xg_dev_v1"

MIN_XG_HISTORY = 5


# Pre-declared before any M16X walk-forward result.
#
# last-3 = very recent attacking/defensive xG state
# last-5 = more stable recent xG state
# recency = freshness of the xG history
XG_FEATURES = (
    "xg_home_for3",
    "xg_home_against3",
    "xg_home_for5",
    "xg_home_against5",

    "xg_away_for3",
    "xg_away_against3",
    "xg_away_for5",
    "xg_away_against5",

    "xg_home_recency_log1p",
    "xg_away_recency_log1p",
)


M16X_FEATURES = (
    M16G_FEATURES
    + XG_FEATURES
)


def _finite(
    row: Mapping[str, Any],
    name: str,
) -> float:
    if name not in row:
        raise CoherentTotalsError(
            f"{name} is required"
        )

    try:
        value = float(
            row[name]
        )
    except (
        TypeError,
        ValueError,
    ) as exc:
        raise CoherentTotalsError(
            f"{name} must be numeric"
        ) from exc

    if not np.isfinite(
        value
    ):
        raise CoherentTotalsError(
            f"{name} must be finite"
        )

    return value


def feature_vector(
    row: Mapping[str, Any],
) -> np.ndarray:
    base = base_feature_vector(
        row
    )

    xg = np.asarray(
        [
            _finite(
                row,
                name,
            )
            for name in XG_FEATURES
        ],
        dtype=float,
    )

    result = np.concatenate(
        (
            base,
            xg,
        )
    )

    if result.shape != (
        len(
            M16X_FEATURES
        ),
    ):
        raise RuntimeError(
            "M16X feature width mismatch"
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
                    M16X_FEATURES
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
class CoherentTotalsXgModel:
    scaler: StandardScaler
    coefficients: np.ndarray
    intercept: float
    line: float

    feature_names: tuple[str, ...] = (
        M16X_FEATURES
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
        rows,
    ) -> np.ndarray:
        if not rows:
            return np.asarray(
                [],
                dtype=float,
            )

        market = [
            _finite(
                row,
                "market_probability",
            )
            for row in rows
        ]

        if any(
            not 0.0 < p < 1.0
            for p in market
        ):
            raise CoherentTotalsError(
                "market_probability "
                "must be inside (0, 1)"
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
        rows,
    ) -> np.ndarray:
        return (
            1.0
            - self.predict_over(
                rows
            )
        )


def fit_coherent_totals_xg(
    rows,
    *,
    line: float,
) -> CoherentTotalsXgModel:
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

    width = xs.shape[1]

    def objective(
        theta,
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
            float(loss),
            gradient,
        )

    result = minimize(
        objective,
        np.zeros(
            width + 1,
            dtype=float,
        ),
        jac=True,
        method="L-BFGS-B",
    )

    if not result.success:
        raise RuntimeError(
            "M16X optimizer failed: "
            f"{result.message}"
        )

    return CoherentTotalsXgModel(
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
