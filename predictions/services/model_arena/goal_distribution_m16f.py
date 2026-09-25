"""M16F parameter-free cross-market goal-distribution reconstruction.

Inputs from one pre-match market snapshot:
    - coherent market lambda_total from O/U 1.5 / 2.5 / 3.5
    - BTTS YES no-vig probability
    - 1X2 no-vig HOME / DRAW / AWAY probabilities

BTTS determines the magnitude of the HOME/AWAY lambda imbalance.
1X2 HOME vs AWAY determines its direction.

No fitting.
No learned parameters.
No threshold selection.
No prospective freeze.
No product use.
"""

from __future__ import annotations

import math

import numpy as np
from scipy.optimize import brentq
from scipy.stats import skellam

from predictions.services.model_arena.btts_m13 import (
    btts_poisson,
)


EXPERIMENT = (
    "m16f_cross_market_goal_distribution_v0"
)

CUTOFF = (
    "2026-09-15T00:00:00+00:00"
)

EPS = 1e-12


class GoalDistributionM16FError(
    ValueError
):
    pass


class InfeasibleGoalDistribution(
    GoalDistributionM16FError
):
    pass


def btts_yes(
    lambda_home,
    lambda_away,
):
    return float(
        btts_poisson(
            float(lambda_home),
            float(lambda_away),
        )
    )


def maximum_btts_for_total(
    lambda_total,
):
    """Maximum BTTS occurs at equal HOME/AWAY split."""

    value = float(
        lambda_total
    )

    if (
        not math.isfinite(value)
        or value <= 0.0
    ):
        raise GoalDistributionM16FError(
            "lambda_total must be positive"
        )

    half = value / 2.0

    return btts_yes(
        half,
        half,
    )


def solve_goal_split(
    lambda_total,
    market_btts_yes,
    market_p_home,
    market_p_away,
):
    """Solve λ_home + λ_away = λ_total with exact market BTTS.

    There are normally two symmetric solutions.
    Market 1X2 HOME-vs-AWAY direction chooses the orientation.
    """

    total = float(
        lambda_total
    )

    target = float(
        market_btts_yes
    )

    p_home = float(
        market_p_home
    )

    p_away = float(
        market_p_away
    )

    values = (
        total,
        target,
        p_home,
        p_away,
    )

    if not all(
        math.isfinite(value)
        for value in values
    ):
        raise GoalDistributionM16FError(
            "Nonfinite M16F input"
        )

    if total <= 0.0:
        raise GoalDistributionM16FError(
            "lambda_total must be positive"
        )

    if not (
        0.0 <= target <= 1.0
        and 0.0 <= p_home <= 1.0
        and 0.0 <= p_away <= 1.0
    ):
        raise GoalDistributionM16FError(
            "Invalid probability"
        )

    maximum = (
        maximum_btts_for_total(
            total
        )
    )

    excess = (
        target - maximum
    )

    if excess > 1e-10:
        raise InfeasibleGoalDistribution(
            "BTTS probability exceeds "
            "independent-Poisson maximum "
            f"by {excess:.12f}"
        )

    # Numeric equality around the maximum.
    target = min(
        target,
        maximum,
    )

    half = (
        total / 2.0
    )

    if target <= EPS:
        low = 0.0

    elif abs(
        target - maximum
    ) <= 1e-10:
        low = half

    else:
        def objective(
            lambda_low,
        ):
            return (
                btts_yes(
                    lambda_low,
                    total
                    - lambda_low,
                )
                - target
            )

        low = float(
            brentq(
                objective,
                0.0,
                half,
                xtol=1e-13,
                rtol=1e-13,
                maxiter=200,
            )
        )

    high = (
        total - low
    )

    direction_tie = abs(
        p_home - p_away
    ) <= 1e-15

    if p_home >= p_away:
        lambda_home = high
        lambda_away = low
        direction = (
            "HOME"
            if not direction_tie
            else "TIE_HOME_DETERMINISTIC"
        )
    else:
        lambda_home = low
        lambda_away = high
        direction = "AWAY"

    reconstructed = (
        btts_yes(
            lambda_home,
            lambda_away,
        )
    )

    if abs(
        (
            lambda_home
            + lambda_away
        )
        - total
    ) > 1e-10:
        raise GoalDistributionM16FError(
            "Total lambda invariant failed"
        )

    if abs(
        reconstructed
        - target
    ) > 1e-9:
        raise GoalDistributionM16FError(
            "BTTS reconstruction invariant failed"
        )

    return {
        "lambda_home": float(
            lambda_home
        ),
        "lambda_away": float(
            lambda_away
        ),
        "lambda_total": total,
        "market_btts_yes": float(
            market_btts_yes
        ),
        "reconstructed_btts_yes": (
            reconstructed
        ),
        "maximum_btts_yes": maximum,
        "btts_feasibility_margin": (
            maximum
            - float(
                market_btts_yes
            )
        ),
        "direction": direction,
        "direction_tie": (
            direction_tie
        ),
    }


def poisson_1x2(
    lambda_home,
    lambda_away,
):
    """Independent-Poisson 1X2 probabilities via Skellam goal difference."""

    lh = float(
        lambda_home
    )

    la = float(
        lambda_away
    )

    if (
        not math.isfinite(lh)
        or not math.isfinite(la)
        or lh < 0.0
        or la < 0.0
        or lh + la <= 0.0
    ):
        raise GoalDistributionM16FError(
            "Invalid Poisson lambdas"
        )

    # scipy's Skellam is numerically stable for the ranges
    # encountered in football expected goals.
    p_draw = float(
        skellam.pmf(
            0,
            lh,
            la,
        )
    )

    p_away = float(
        skellam.cdf(
            -1,
            lh,
            la,
        )
    )

    p_home = (
        1.0
        - p_draw
        - p_away
    )

    probabilities = np.asarray(
        [
            p_home,
            p_draw,
            p_away,
        ],
        dtype=float,
    )

    if (
        not np.all(
            np.isfinite(
                probabilities
            )
        )
        or np.any(
            probabilities < -1e-12
        )
    ):
        raise GoalDistributionM16FError(
            "Invalid derived 1X2 probabilities"
        )

    probabilities = np.clip(
        probabilities,
        0.0,
        1.0,
    )

    probabilities /= (
        probabilities.sum()
    )

    return {
        "HOME": float(
            probabilities[0]
        ),
        "DRAW": float(
            probabilities[1]
        ),
        "AWAY": float(
            probabilities[2]
        ),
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

    if (
        len(y) != len(p)
        or not len(y)
    ):
        return None

    clipped = np.clip(
        p,
        EPS,
        1.0 - EPS,
    )

    return {
        "n": int(
            len(y)
        ),
        "actual_rate": float(
            y.mean()
        ),
        "mean_probability": float(
            p.mean()
        ),
        "calibration_gap": float(
            y.mean()
            - p.mean()
        ),
        "logloss": float(
            -np.mean(
                y * np.log(
                    clipped
                )
                + (
                    1.0 - y
                )
                * np.log(
                    1.0
                    - clipped
                )
            )
        ),
        "brier": float(
            np.mean(
                (
                    p - y
                ) ** 2
            )
        ),
    }


def multiclass_metrics(
    labels,
    probabilities,
):
    labels = list(
        labels
    )

    p = np.asarray(
        probabilities,
        dtype=float,
    )

    if (
        not labels
        or p.shape
        != (
            len(labels),
            3,
        )
    ):
        return None

    mapping = {
        "HOME": 0,
        "DRAW": 1,
        "AWAY": 2,
    }

    y_index = np.asarray(
        [
            mapping[label]
            for label in labels
        ],
        dtype=int,
    )

    if (
        not np.all(
            np.isfinite(p)
        )
        or np.any(
            p < 0.0
        )
        or np.any(
            p > 1.0
        )
        or not np.allclose(
            p.sum(axis=1),
            1.0,
            atol=1e-10,
        )
    ):
        raise GoalDistributionM16FError(
            "Invalid multiclass probabilities"
        )

    clipped = np.clip(
        p,
        EPS,
        1.0,
    )

    logloss = float(
        -np.mean(
            np.log(
                clipped[
                    np.arange(
                        len(y_index)
                    ),
                    y_index,
                ]
            )
        )
    )

    one_hot = np.zeros_like(
        p
    )

    one_hot[
        np.arange(
            len(y_index)
        ),
        y_index,
    ] = 1.0

    # Multiclass Brier: sum of squared class errors per match.
    brier = float(
        np.mean(
            np.sum(
                (
                    p - one_hot
                ) ** 2,
                axis=1,
            )
        )
    )

    accuracy = float(
        np.mean(
            np.argmax(
                p,
                axis=1,
            )
            == y_index
        )
    )

    return {
        "n": int(
            len(labels)
        ),
        "logloss": (
            logloss
        ),
        "brier": (
            brier
        ),
        "argmax_accuracy": (
            accuracy
        ),
    }
