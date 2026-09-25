"""M16E Goal Split Baseline v0.

Parameter-free research baseline.

Architecture
------------
1. Compress the native O/U 1.5 / 2.5 / 3.5 market curve into one
   coherent latent market lambda_total using the existing M16D
   joint-market representation.

2. Use leakage-safe historical M2B lambdas only for the HOME/AWAY
   goal share:

       home_share = lambda_home_m2b
                    / (lambda_home_m2b + lambda_away_m2b)

3. Re-scale that share to the market total:

       lambda_home_m16e = lambda_market * home_share
       lambda_away_m16e = lambda_market * (1 - home_share)

4. Derive BTTS from the two Poisson intensities.

No fit.
No learned parameters.
No thresholds.
No prospective freeze.
No product use.
"""

from __future__ import annotations

import math
from typing import Iterable

import numpy as np

from predictions.services.model_arena.btts_m13 import (
    btts_poisson,
)
from predictions.services.model_arena.goal_distribution_m16d import (
    poisson_over,
)


EXPERIMENT = "m16e_goal_split_baseline_v0"

TRAINING_CUTOFF = (
    "2026-09-15T00:00:00+00:00"
)


class GoalSplitError(ValueError):
    pass


def _finite_positive(
    value: float,
    name: str,
) -> float:
    value = float(value)

    if (
        not math.isfinite(value)
        or value <= 0.0
    ):
        raise GoalSplitError(
            f"Invalid {name}: {value!r}"
        )

    return value


def m2b_home_share(
    lambda_home: float,
    lambda_away: float,
) -> float:
    """Return M2B home share without using its absolute total level."""

    lh = float(lambda_home)
    la = float(lambda_away)

    if (
        not math.isfinite(lh)
        or not math.isfinite(la)
        or lh < 0.0
        or la < 0.0
    ):
        raise GoalSplitError(
            "Invalid M2B lambdas"
        )

    total = lh + la

    if total <= 0.0:
        raise GoalSplitError(
            "M2B lambda total must be positive"
        )

    share = lh / total

    if not 0.0 <= share <= 1.0:
        raise GoalSplitError(
            "Invalid home share"
        )

    return float(share)


def hybrid_lambdas(
    market_lambda: float,
    m2b_lambda_home: float,
    m2b_lambda_away: float,
) -> tuple[float, float]:
    """Market total + M2B goal balance."""

    market_lambda = _finite_positive(
        market_lambda,
        "market_lambda",
    )

    share = m2b_home_share(
        m2b_lambda_home,
        m2b_lambda_away,
    )

    lh = market_lambda * share
    la = market_lambda - lh

    if (
        lh < 0.0
        or la < 0.0
        or not math.isclose(
            lh + la,
            market_lambda,
            rel_tol=0.0,
            abs_tol=1e-12,
        )
    ):
        raise GoalSplitError(
            "Goal split failed total preservation"
        )

    return float(lh), float(la)


def m16e_btts_yes(
    market_lambda: float,
    m2b_lambda_home: float,
    m2b_lambda_away: float,
) -> float:
    lh, la = hybrid_lambdas(
        market_lambda,
        m2b_lambda_home,
        m2b_lambda_away,
    )

    return float(
        btts_poisson(
            lh,
            la,
        )
    )


def m2b_btts_yes(
    lambda_home: float,
    lambda_away: float,
) -> float:
    return float(
        btts_poisson(
            lambda_home,
            lambda_away,
        )
    )


def coherent_totals(
    market_lambda: float,
    lines: Iterable[float],
) -> dict[float, float]:
    market_lambda = _finite_positive(
        market_lambda,
        "market_lambda",
    )

    return {
        float(line): float(
            poisson_over(
                market_lambda,
                float(line),
            )
        )
        for line in lines
    }


def binary_metrics(
    actual,
    probability,
):
    y = np.asarray(
        actual,
        dtype=float,
    )

    p = np.asarray(
        probability,
        dtype=float,
    )

    if len(y) != len(p):
        raise GoalSplitError(
            "Metric length mismatch"
        )

    if not len(y):
        return None

    if (
        not np.all(np.isfinite(y))
        or not np.all(np.isfinite(p))
        or np.any((y < 0.0) | (y > 1.0))
        or np.any((p < 0.0) | (p > 1.0))
    ):
        raise GoalSplitError(
            "Invalid binary metric input"
        )

    eps = 1e-12

    clipped = np.clip(
        p,
        eps,
        1.0 - eps,
    )

    return {
        "n": int(len(y)),
        "actual_rate": float(
            np.mean(y)
        ),
        "mean_probability": float(
            np.mean(p)
        ),
        "calibration_gap": float(
            np.mean(y)
            - np.mean(p)
        ),
        "logloss": float(
            -np.mean(
                y * np.log(clipped)
                + (1.0 - y)
                * np.log(
                    1.0 - clipped
                )
            )
        ),
        "brier": float(
            np.mean(
                (p - y) ** 2
            )
        ),
    }
