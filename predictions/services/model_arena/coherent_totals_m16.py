"""M16G Coherent Totals Core v1.

Research-only coherent totals probability engine.

Unlike M14, M16G never models OVER and UNDER as separate
probabilities.

For each half-goal line:

    P(UNDER) = 1 - P(OVER)

exactly.

The bookmaker no-vig OVER probability is the fixed logit offset.
The model learns only a residual correction over that baseline.

The feature space is deliberately side-neutral: there are no
outcome_over / outcome_under indicators.

No ORM.
No filesystem I/O.
No current-time dependency.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Iterable, Mapping, Sequence

import numpy as np
from scipy.optimize import minimize
from sklearn.preprocessing import StandardScaler

from .market_residual_m10 import market_logit, sigmoid
from .totals_m14 import no_vig


EXPERIMENT = "m16g_coherent_totals_v1"

TARGET_LINES = (1.5, 2.5, 3.5)

EPS = 1e-6
L2_LAMBDA = 1.0


M16G_FEATURES = (
    "bookmaker_count",
    "m2b_lambda_home",
    "m2b_lambda_away",
    "m2b_lambda_sum",
    "m2b_lambda_abs_gap",
    "m2b_total_probability",
    "m2b_market_edge",
)


class CoherentTotalsError(ValueError):
    """Raised when an M16G contract is violated."""


def _validate_line(line: float) -> float:
    line = float(line)

    if line not in TARGET_LINES:
        raise CoherentTotalsError(
            f"unsupported totals line {line}; "
            f"expected one of {TARGET_LINES}"
        )

    return line


def _finite(value: Any, field: str) -> float:
    try:
        result = float(value)
    except (TypeError, ValueError) as exc:
        raise CoherentTotalsError(
            f"{field} must be numeric"
        ) from exc

    if not np.isfinite(result):
        raise CoherentTotalsError(
            f"{field} must be finite"
        )

    return result


def feature_vector(
    row: Mapping[str, Any],
) -> np.ndarray:
    """Build the side-neutral M16G feature vector.

    The row represents the OVER side only.

    m2b_total_probability must therefore mean P(OVER).
    """

    lh = _finite(
        row["m2b_lambda_home"],
        "m2b_lambda_home",
    )

    la = _finite(
        row["m2b_lambda_away"],
        "m2b_lambda_away",
    )

    m2b_probability = _finite(
        row["m2b_total_probability"],
        "m2b_total_probability",
    )

    market_probability = _finite(
        row["market_probability"],
        "market_probability",
    )

    bookmaker_count = _finite(
        row["bookmaker_count"],
        "bookmaker_count",
    )

    if lh < 0.0 or la < 0.0:
        raise CoherentTotalsError(
            "Poisson lambdas must be >= 0"
        )

    if bookmaker_count <= 0.0:
        raise CoherentTotalsError(
            "bookmaker_count must be > 0"
        )

    if not 0.0 < m2b_probability < 1.0:
        raise CoherentTotalsError(
            "m2b_total_probability must be in (0, 1)"
        )

    if not 0.0 < market_probability < 1.0:
        raise CoherentTotalsError(
            "market_probability must be in (0, 1)"
        )

    values = np.asarray(
        [
            bookmaker_count,
            lh,
            la,
            lh + la,
            abs(lh - la),
            m2b_probability,
            m2b_probability - market_probability,
        ],
        dtype=float,
    )

    if values.shape != (len(M16G_FEATURES),):
        raise RuntimeError(
            "unexpected M16G feature width"
        )

    return values


def feature_matrix(
    rows: Sequence[Mapping[str, Any]],
) -> np.ndarray:
    if not rows:
        return np.empty(
            (0, len(M16G_FEATURES)),
            dtype=float,
        )

    return np.asarray(
        [
            feature_vector(row)
            for row in rows
        ],
        dtype=float,
    )


def select_over_rows(
    rows: Iterable[Mapping[str, Any]],
    *,
    line: float,
) -> list[dict[str, Any]]:
    """Select one-sided OVER training rows.

    Historical M14-style datasets may contain both sides.
    UNDER rows are intentionally excluded because M16G learns
    one binary event only:

        total_goals > line

    UNDER probability is derived by complement.
    """

    line = _validate_line(line)

    selected: list[dict[str, Any]] = []

    for source in rows:
        row = dict(source)

        row_line = float(
            row.get("line", line)
        )

        if row_line != line:
            continue

        outcome = str(
            row.get("outcome", "")
        ).upper()

        if outcome != "OVER":
            continue

        hit = row.get("hit")

        if hit not in (0, 1, False, True):
            raise CoherentTotalsError(
                "OVER training row requires binary hit"
            )

        row["hit"] = int(hit)
        row["line"] = line

        # Validate feature contract now.
        feature_vector(row)

        selected.append(row)

    if not selected:
        raise CoherentTotalsError(
            f"no OVER training rows for line {line}"
        )

    labels = {
        row["hit"]
        for row in selected
    }

    if labels != {0, 1}:
        raise CoherentTotalsError(
            "training data must contain both classes"
        )

    return selected


@dataclass
class CoherentTotalsModel:
    """Fixed-market-logit residual model for P(OVER)."""

    scaler: StandardScaler
    coefficients: np.ndarray
    intercept: float
    line: float

    feature_names: tuple[str, ...] = M16G_FEATURES
    market_eps: float = EPS
    l2_lambda: float = L2_LAMBDA

    optimizer_success: bool = True
    optimizer_iterations: int = 0
    optimizer_objective: float = float("nan")

    def correction(
        self,
        rows: Sequence[Mapping[str, Any]],
    ) -> np.ndarray:
        if not rows:
            return np.asarray([], dtype=float)

        x = feature_matrix(rows)
        xs = self.scaler.transform(x)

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
        rows: Sequence[Mapping[str, Any]],
    ) -> np.ndarray:
        """Predict coherent P(OVER)."""

        if not rows:
            return np.asarray([], dtype=float)

        offset = market_logit(
            [
                _finite(
                    row["market_probability"],
                    "market_probability",
                )
                for row in rows
            ],
            self.market_eps,
        )

        p_over = sigmoid(
            offset
            + self.correction(rows)
        )

        return np.clip(
            np.asarray(
                p_over,
                dtype=float,
            ),
            self.market_eps,
            1.0 - self.market_eps,
        )

    def predict_under(
        self,
        rows: Sequence[Mapping[str, Any]],
    ) -> np.ndarray:
        """Derive P(UNDER) exactly as complement."""

        p_over = self.predict_over(rows)

        return 1.0 - p_over


def fit_coherent_totals(
    rows: Iterable[Mapping[str, Any]],
    *,
    line: float,
) -> CoherentTotalsModel:
    """Fit one coherent line-specific totals residual model."""

    line = _validate_line(line)

    training = select_over_rows(
        rows,
        line=line,
    )

    x = feature_matrix(training)

    y = np.asarray(
        [
            row["hit"]
            for row in training
        ],
        dtype=float,
    )

    scaler = StandardScaler()
    xs = scaler.fit_transform(x)

    offset = market_logit(
        [
            float(row["market_probability"])
            for row in training
        ],
        EPS,
    )

    n_features = xs.shape[1]

    def objective(
        theta: np.ndarray,
    ) -> tuple[float, np.ndarray]:
        intercept = float(theta[0])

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
            + (1.0 - y) * np.log(1.0 - p)
        )

        penalty = (
            0.5
            * L2_LAMBDA
            * float(beta @ beta)
        )

        loss = float(
            logloss_sum
            + penalty
        )

        residual = p - y

        grad_intercept = float(
            np.sum(residual)
        )

        grad_beta = (
            xs.T @ residual
            + L2_LAMBDA * beta
        )

        gradient = np.concatenate(
            (
                [grad_intercept],
                np.asarray(
                    grad_beta,
                    dtype=float,
                ),
            )
        )

        return loss, gradient

    initial = np.zeros(
        n_features + 1,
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
            "M16G optimizer failed: "
            f"{result.message}"
        )

    return CoherentTotalsModel(
        scaler=scaler,
        coefficients=np.asarray(
            result.x[1:],
            dtype=float,
        ),
        intercept=float(
            result.x[0]
        ),
        line=line,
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


def coherent_market_pair(
    over_odds: float,
    under_odds: float,
) -> tuple[float, float]:
    """Return exact two-way no-vig market probabilities."""

    p_over, p_under = no_vig(
        over_odds,
        under_odds,
    )

    # Defensive invariant.
    if abs(
        (p_over + p_under)
        - 1.0
    ) > 1e-12:
        raise RuntimeError(
            "no-vig totals market is not coherent"
        )

    return (
        float(p_over),
        float(p_under),
    )


def predict_pair(
    model: CoherentTotalsModel,
    over_row: Mapping[str, Any],
    *,
    over_odds: float,
    under_odds: float,
    market_tolerance: float = 1e-6,
) -> dict[str, Any]:
    """Produce an exact coherent O/U pair.

    The input row must carry the no-vig OVER market probability
    used by the fitted model.

    UNDER is never predicted independently.
    """

    over_odds = _finite(
        over_odds,
        "over_odds",
    )

    under_odds = _finite(
        under_odds,
        "under_odds",
    )

    if over_odds <= 1.0:
        raise CoherentTotalsError(
            "over_odds must be > 1"
        )

    if under_odds <= 1.0:
        raise CoherentTotalsError(
            "under_odds must be > 1"
        )

    market_over, market_under = (
        coherent_market_pair(
            over_odds,
            under_odds,
        )
    )

    row_market = _finite(
        over_row["market_probability"],
        "market_probability",
    )

    if abs(
        row_market
        - market_over
    ) > market_tolerance:
        raise CoherentTotalsError(
            "OVER row market_probability does not "
            "match supplied O/U odds pair"
        )

    p_over = float(
        model.predict_over(
            [over_row]
        )[0]
    )

    p_under = 1.0 - p_over

    result = {
        "line": float(model.line),
        "over": {
            "probability": p_over,
            "market_probability": market_over,
            "odds": over_odds,
            "predicted_ev": (
                p_over * over_odds
                - 1.0
            ),
        },
        "under": {
            "probability": p_under,
            "market_probability": market_under,
            "odds": under_odds,
            "predicted_ev": (
                p_under * under_odds
                - 1.0
            ),
        },
    }

    if abs(
        result["over"]["probability"]
        + result["under"]["probability"]
        - 1.0
    ) > 1e-12:
        raise RuntimeError(
            "M16G model probabilities are not coherent"
        )

    return result
