"""M16D latent-Poisson coherent goal-distribution engine.

One latent total-goals intensity per match:

    log(lambda_m16d)
        =
    log(lambda_market)
        +
    residual(features)

The same lambda generates O/U 1.5, 2.5 and 3.5.

Research/development only.
"""

from __future__ import annotations

import math
from dataclasses import dataclass
from typing import Any, Mapping, Sequence

import numpy as np
from scipy.optimize import (
    brentq,
    minimize,
    minimize_scalar,
)
from sklearn.preprocessing import (
    StandardScaler,
)


EXPERIMENT = (
    "m16d_latent_poisson_residual_dev_v1"
)

TARGET_LINES = (
    1.5,
    2.5,
    3.5,
)

EPS = 1e-8
L2_LAMBDA = 1.0

LAMBDA_MIN = 0.05
LAMBDA_MAX = 8.0


M16D_FEATURES = (
    "log_market_lambda",
    "m2b_log_lambda_ratio",
    "m2b_lambda_balance",
    "market_lambda_spread",
    "market_lambda_curvature",
)


class GoalDistributionError(
    ValueError
):
    pass


def _finite(
    value: Any,
    name: str,
) -> float:
    try:
        result = float(
            value
        )
    except (
        TypeError,
        ValueError,
    ) as exc:
        raise GoalDistributionError(
            f"{name} must be numeric"
        ) from exc

    if not np.isfinite(
        result
    ):
        raise GoalDistributionError(
            f"{name} must be finite"
        )

    return result


def poisson_over(
    lam: float,
    line: float,
) -> float:
    lam = _finite(
        lam,
        "lambda",
    )

    line = float(
        line
    )

    if line not in TARGET_LINES:
        raise GoalDistributionError(
            f"unsupported line {line}"
        )

    if lam <= 0.0:
        raise GoalDistributionError(
            "lambda must be positive"
        )

    max_under = int(
        math.floor(
            line
        )
    )

    term = math.exp(
        -lam
    )

    cdf = term

    for goals in range(
        1,
        max_under + 1,
    ):
        term *= (
            lam / float(goals)
        )

        cdf += term

    return float(
        np.clip(
            1.0 - cdf,
            0.0,
            1.0,
        )
    )


def implied_lambda(
    probability: float,
    line: float,
) -> float:
    probability = _finite(
        probability,
        "probability",
    )

    if not (
        0.0
        < probability
        < 1.0
    ):
        raise GoalDistributionError(
            "probability must be inside (0,1)"
        )

    return float(
        brentq(
            lambda lam: (
                poisson_over(
                    lam,
                    line,
                )
                - probability
            ),
            0.001,
            15.0,
        )
    )


def joint_market_lambda(
    probabilities: Mapping[
        float,
        float,
    ],
) -> float:
    for line in TARGET_LINES:
        if line not in probabilities:
            raise GoalDistributionError(
                f"missing market line {line}"
            )

        p = _finite(
            probabilities[line],
            f"market_probability_{line}",
        )

        if not (
            0.0 < p < 1.0
        ):
            raise GoalDistributionError(
                "invalid market probability"
            )

    def objective(
        lam,
    ):
        return sum(
            (
                poisson_over(
                    lam,
                    line,
                )
                - float(
                    probabilities[
                        line
                    ]
                )
            ) ** 2
            for line in TARGET_LINES
        )

    result = minimize_scalar(
        objective,
        bounds=(
            LAMBDA_MIN,
            LAMBDA_MAX,
        ),
        method="bounded",
    )

    if not result.success:
        raise GoalDistributionError(
            "joint market lambda fit failed"
        )

    return float(
        result.x
    )


def build_distribution_features(
    *,
    market_probabilities: Mapping[
        float,
        float,
    ],
    market_lambda: float,
    m2b_lambda_home: float,
    m2b_lambda_away: float,
) -> dict[str, float]:
    market_lambda = _finite(
        market_lambda,
        "market_lambda",
    )

    lh = _finite(
        m2b_lambda_home,
        "m2b_lambda_home",
    )

    la = _finite(
        m2b_lambda_away,
        "m2b_lambda_away",
    )

    if min(
        market_lambda,
        lh,
        la,
    ) <= 0.0:
        raise GoalDistributionError(
            "goal intensities must be positive"
        )

    implied = {
        line: implied_lambda(
            market_probabilities[
                line
            ],
            line,
        )
        for line in TARGET_LINES
    }

    values = [
        implied[line]
        for line in TARGET_LINES
    ]

    m2b_total = (
        lh + la
    )

    result = {
        "log_market_lambda": float(
            np.log(
                market_lambda
            )
        ),

        "m2b_log_lambda_ratio": float(
            np.log(
                m2b_total
                / market_lambda
            )
        ),

        "m2b_lambda_balance": float(
            abs(
                lh - la
            )
            / m2b_total
        ),

        "market_lambda_spread": float(
            max(values)
            - min(values)
        ),

        "market_lambda_curvature": float(
            implied[1.5]
            - 2.0
            * implied[2.5]
            + implied[3.5]
        ),
    }

    if not all(
        np.isfinite(
            value
        )
        for value in result.values()
    ):
        raise GoalDistributionError(
            "nonfinite M16D feature"
        )

    return result


def feature_vector(
    row: Mapping[
        str,
        Any,
    ],
) -> np.ndarray:
    result = np.asarray(
        [
            _finite(
                row[name],
                name,
            )
            for name in M16D_FEATURES
        ],
        dtype=float,
    )

    if result.shape != (
        len(
            M16D_FEATURES
        ),
    ):
        raise RuntimeError(
            "M16D feature width mismatch"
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
                    M16D_FEATURES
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
class GoalDistributionM16D:
    scaler: StandardScaler
    coefficients: np.ndarray
    intercept: float

    feature_names: tuple[
        str,
        ...
    ] = M16D_FEATURES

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
            float(
                self.intercept
            )
            + self.scaler.transform(
                x
            )
            @ np.asarray(
                self.coefficients,
                dtype=float,
            )
        )

    def predict_lambda(
        self,
        rows,
    ) -> np.ndarray:
        if not rows:
            return np.asarray(
                [],
                dtype=float,
            )

        market = np.asarray(
            [
                _finite(
                    row[
                        "market_lambda"
                    ],
                    "market_lambda",
                )
                for row in rows
            ],
            dtype=float,
        )

        if np.any(
            market <= 0.0
        ):
            raise GoalDistributionError(
                "market lambda must be positive"
            )

        eta = (
            np.log(
                market
            )
            + self.correction(
                rows
            )
        )

        result = np.exp(
            eta
        )

        return np.clip(
            result,
            LAMBDA_MIN,
            LAMBDA_MAX,
        )

    def predict_over(
        self,
        rows,
        line: float,
    ) -> np.ndarray:
        return np.asarray(
            [
                poisson_over(
                    lam,
                    line,
                )
                for lam in self.predict_lambda(
                    rows
                )
            ],
            dtype=float,
        )

    def predict_under(
        self,
        rows,
        line: float,
    ) -> np.ndarray:
        return (
            1.0
            - self.predict_over(
                rows,
                line,
            )
        )


def fit_goal_distribution_m16d(
    rows,
) -> GoalDistributionM16D:
    if not rows:
        raise GoalDistributionError(
            "training rows required"
        )

    x = feature_matrix(
        rows
    )

    y = np.asarray(
        [
            _finite(
                row[
                    "total_goals"
                ],
                "total_goals",
            )
            for row in rows
        ],
        dtype=float,
    )

    if np.any(
        y < 0.0
    ):
        raise GoalDistributionError(
            "total_goals must be non-negative"
        )

    market = np.asarray(
        [
            _finite(
                row[
                    "market_lambda"
                ],
                "market_lambda",
            )
            for row in rows
        ],
        dtype=float,
    )

    if np.any(
        market <= 0.0
    ):
        raise GoalDistributionError(
            "market lambda must be positive"
        )

    scaler = StandardScaler()

    xs = scaler.fit_transform(
        x
    )

    offset = np.log(
        market
    )

    width = (
        xs.shape[1]
    )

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

        eta = (
            offset
            + intercept
            + xs @ beta
        )

        lam = np.exp(
            eta
        )

        residual = (
            lam - y
        )

        # Poisson NLL excluding log(y!),
        # which is constant w.r.t parameters.
        loss = (
            np.sum(
                lam
                - y * eta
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
            "M16D optimizer failed: "
            f"{result.message}"
        )

    return GoalDistributionM16D(
        scaler=scaler,
        coefficients=np.asarray(
            result.x[1:],
            dtype=float,
        ),
        intercept=float(
            result.x[0]
        ),
        optimizer_success=True,
        optimizer_iterations=int(
            result.nit
        ),
        optimizer_objective=float(
            result.fun
        ),
    )
