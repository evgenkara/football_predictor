"""M14 Total Goals Arena helpers.

Research-only helpers for independent O/U 1.5, 2.5 and 3.5 arenas.

Each line is treated as a separate binary market:
    OVER / UNDER

The bookmaker no-vig probability is the fixed logit offset.
The model learns only a residual correction over that market baseline.
"""

from __future__ import annotations

from dataclasses import dataclass
from math import exp
from typing import Iterable, Sequence

import numpy as np
from scipy.optimize import minimize
from sklearn.preprocessing import StandardScaler

from .market_residual_m10 import market_logit, sigmoid


TARGET_LINES = (1.5, 2.5, 3.5)

EPS = 1e-6
L2_LAMBDA = 1.0


M14_FEATURES = (
    "median_odds",
    "bookmaker_count",
    "outcome_over",
    "outcome_under",
    "m2b_lambda_home",
    "m2b_lambda_away",
    "m2b_lambda_sum",
    "m2b_lambda_abs_gap",
    "m2b_total_probability",
    "m2b_market_edge",
)


def _validate_line(line: float) -> float:
    """Accept only the three frozen half-goal M14 lines."""
    line = float(line)
    if line not in TARGET_LINES:
        raise ValueError(
            f"Unsupported M14 total line {line}; "
            f"expected one of {TARGET_LINES}"
        )
    return line


def poisson_total_under(
    lambda_home: float | Sequence[float] | np.ndarray,
    lambda_away: float | Sequence[float] | np.ndarray,
    line: float,
) -> np.ndarray:
    """Probability of UNDER for a half-goal line under independent Poisson.

    For example:
        U1.5 = P(total goals <= 1)
        U2.5 = P(total goals <= 2)
        U3.5 = P(total goals <= 3)
    """
    line = _validate_line(line)

    lh = np.asarray(lambda_home, dtype=float)
    la = np.asarray(lambda_away, dtype=float)

    if np.any(~np.isfinite(lh)) or np.any(~np.isfinite(la)):
        raise ValueError("Non-finite Poisson lambda")
    if np.any(lh < 0.0) or np.any(la < 0.0):
        raise ValueError("Poisson lambda must be >= 0")

    mu = lh + la
    max_under_goals = int(line - 0.5)

    # Poisson recurrence:
    # P(0) = exp(-mu)
    # P(k) = P(k-1) * mu / k
    term = np.exp(-mu)
    cdf = term.copy()

    for goals in range(1, max_under_goals + 1):
        term = term * mu / float(goals)
        cdf = cdf + term

    return np.clip(cdf, 0.0, 1.0)


def poisson_total_over(
    lambda_home: float | Sequence[float] | np.ndarray,
    lambda_away: float | Sequence[float] | np.ndarray,
    line: float,
) -> np.ndarray:
    """Probability of OVER for a half-goal line."""
    return np.clip(
        1.0 - poisson_total_under(lambda_home, lambda_away, line),
        0.0,
        1.0,
    )


def poisson_total_probability(
    lambda_home: float,
    lambda_away: float,
    line: float,
    outcome: str,
) -> float:
    """Candidate-specific Poisson probability for OVER or UNDER."""
    outcome = str(outcome).upper()

    if outcome == "OVER":
        return float(poisson_total_over(lambda_home, lambda_away, line))

    if outcome == "UNDER":
        return float(poisson_total_under(lambda_home, lambda_away, line))

    raise ValueError(f"Unsupported totals outcome: {outcome!r}")


def no_vig(over_odds: float, under_odds: float) -> tuple[float, float]:
    """Convert paired O/U decimal odds to normalized no-vig probabilities."""
    over_odds = float(over_odds)
    under_odds = float(under_odds)

    if not np.isfinite(over_odds) or not np.isfinite(under_odds):
        raise ValueError("Non-finite odds")
    if over_odds <= 1.0 or under_odds <= 1.0:
        raise ValueError("Decimal odds must be > 1")

    q_over = 1.0 / over_odds
    q_under = 1.0 / under_odds
    total = q_over + q_under

    return q_over / total, q_under / total


def total_result(home_goals: int, away_goals: int, line: float) -> str:
    """Settle a half-goal total market. No push is possible."""
    line = _validate_line(line)

    goals = int(home_goals) + int(away_goals)

    return "OVER" if goals > line else "UNDER"


def candidate_hit(
    home_goals: int,
    away_goals: int,
    line: float,
    outcome: str,
) -> int:
    return int(total_result(home_goals, away_goals, line) == str(outcome).upper())


def in_universe(odds: float, universe: str = "PRIMARY") -> bool:
    """Frozen M14 price universes."""
    odds = float(odds)

    if universe == "PRIMARY":
        return 1.40 <= odds < 2.50

    if universe == "SHADOW":
        return 1.40 <= odds <= 3.00

    raise ValueError(f"Unknown universe: {universe}")


def feature_vector(row: dict) -> np.ndarray:
    """Fixed M14 universal residual feature vector.

    NOTE:
    line itself is deliberately absent because M14_15/M14_25/M14_35
    are trained independently.
    """
    outcome = str(row["outcome"]).upper()

    if outcome not in {"OVER", "UNDER"}:
        raise ValueError(f"Invalid totals outcome: {outcome!r}")

    lh = float(row["m2b_lambda_home"])
    la = float(row["m2b_lambda_away"])
    probability = float(row["m2b_total_probability"])
    market_probability = float(row["market_probability"])

    values = np.asarray(
        [
            float(row["median_odds"]),
            float(row["bookmaker_count"]),
            1.0 if outcome == "OVER" else 0.0,
            1.0 if outcome == "UNDER" else 0.0,
            lh,
            la,
            lh + la,
            abs(lh - la),
            probability,
            probability - market_probability,
        ],
        dtype=float,
    )

    if values.shape != (len(M14_FEATURES),):
        raise RuntimeError("Unexpected M14 feature width")

    if not np.all(np.isfinite(values)):
        raise ValueError("Non-finite M14 feature value")

    return values


def feature_matrix(rows: Sequence[dict]) -> np.ndarray:
    if not rows:
        return np.empty((0, len(M14_FEATURES)), dtype=float)

    return np.asarray([feature_vector(row) for row in rows], dtype=float)


@dataclass
class OffsetTotalsModel:
    """Fixed-market-logit residual model for one totals line."""

    scaler: StandardScaler
    coefficients: np.ndarray
    intercept: float
    line: float
    feature_names: tuple[str, ...] = M14_FEATURES
    market_eps: float = EPS
    l2_lambda: float = L2_LAMBDA
    optimizer_success: bool = True
    optimizer_iterations: int = 0
    optimizer_objective: float = float("nan")

    def correction(self, rows: Sequence[dict]) -> np.ndarray:
        if not rows:
            return np.asarray([], dtype=float)

        x = feature_matrix(rows)
        xs = self.scaler.transform(x)

        return self.intercept + xs @ np.asarray(
            self.coefficients,
            dtype=float,
        )

    def predict_proba(self, rows: Sequence[dict]) -> np.ndarray:
        if not rows:
            return np.asarray([], dtype=float)

        offset = market_logit(
            [float(row["market_probability"]) for row in rows],
            self.market_eps,
        )

        probabilities = sigmoid(offset + self.correction(rows))

        return np.clip(
            np.asarray(probabilities, dtype=float),
            self.market_eps,
            1.0 - self.market_eps,
        )


def fit_offset(
    rows: Sequence[dict],
    line: float,
) -> OffsetTotalsModel:
    """Fit one M14 line-specific fixed-offset residual model."""
    line = _validate_line(line)

    if not rows:
        raise ValueError("Cannot fit M14 on empty rows")

    x = feature_matrix(rows)
    y = np.asarray([int(row["hit"]) for row in rows], dtype=float)

    if not np.all(np.isin(y, (0.0, 1.0))):
        raise ValueError("M14 target must be binary")

    scaler = StandardScaler()
    xs = scaler.fit_transform(x)

    offset = market_logit(
        [float(row["market_probability"]) for row in rows],
        EPS,
    )

    n_features = xs.shape[1]

    def objective(theta: np.ndarray) -> tuple[float, np.ndarray]:
        intercept = float(theta[0])
        beta = np.asarray(theta[1:], dtype=float)

        z = offset + intercept + xs @ beta
        p = sigmoid(z)
        p = np.clip(p, EPS, 1.0 - EPS)

        logloss_sum = -np.sum(
            y * np.log(p) + (1.0 - y) * np.log(1.0 - p)
        )

        penalty = 0.5 * L2_LAMBDA * float(beta @ beta)
        loss = float(logloss_sum + penalty)

        residual = p - y

        grad_intercept = float(np.sum(residual))
        grad_beta = xs.T @ residual + L2_LAMBDA * beta

        gradient = np.concatenate(
            ([grad_intercept], np.asarray(grad_beta, dtype=float))
        )

        return loss, gradient

    initial = np.zeros(n_features + 1, dtype=float)

    result = minimize(
        fun=lambda theta: objective(theta)[0],
        x0=initial,
        jac=lambda theta: objective(theta)[1],
        method="L-BFGS-B",
        options={"maxiter": 5000},
    )

    if not bool(result.success):
        raise RuntimeError(
            "M14 optimizer failed: "
            f"status={result.status} message={result.message}"
        )

    return OffsetTotalsModel(
        scaler=scaler,
        coefficients=np.asarray(result.x[1:], dtype=float),
        intercept=float(result.x[0]),
        line=line,
        feature_names=M14_FEATURES,
        market_eps=EPS,
        l2_lambda=L2_LAMBDA,
        optimizer_success=True,
        optimizer_iterations=int(result.nit),
        optimizer_objective=float(result.fun),
    )


def pair_two_way_market(rows: Iterable[dict], line: float) -> list[dict]:
    """Return deterministic complete OVER/UNDER match pairs for one line."""
    line = _validate_line(line)

    grouped: dict[int, dict[str, dict]] = {}

    for row in rows:
        if str(row.get("market_family")) != "TOTAL_GOALS":
            continue

        try:
            row_line = float(row.get("line"))
        except (TypeError, ValueError):
            continue

        if row_line != line:
            continue

        if not row.get("pre_match_valid", False):
            continue

        outcome = str(row.get("outcome", "")).upper()
        if outcome not in {"OVER", "UNDER"}:
            continue

        grouped.setdefault(int(row["match_id"]), {})[outcome] = row

    result = []

    for match_id in sorted(grouped):
        sides = grouped[match_id]

        if set(sides) != {"OVER", "UNDER"}:
            continue

        over = sides["OVER"]
        under = sides["UNDER"]

        over_odds = float(over["median_odds"])
        under_odds = float(under["median_odds"])

        if over_odds <= 1.0 or under_odds <= 1.0:
            continue

        p_over, p_under = no_vig(over_odds, under_odds)

        result.append(
            {
                "match_id": match_id,
                "line": line,
                "kickoff": over["kickoff"],
                "local_date": over.get("local_date"),
                "phase": over.get("phase"),
                "over": over,
                "under": under,
                "market_probability_over": p_over,
                "market_probability_under": p_under,
            }
        )

    return result
