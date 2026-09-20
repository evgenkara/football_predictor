"""M15 Double Chance fixed-market-offset research helpers."""

from __future__ import annotations

from collections import Counter, defaultdict
from dataclasses import dataclass
import math

import numpy as np
from scipy.optimize import minimize
from scipy.stats import skellam
from sklearn.preprocessing import StandardScaler

from predictions.services.model_arena.market_residual_m10 import (
    market_logit,
    sigmoid,
)


CUTOFF = "2026-09-15T00:00:00+00:00"

PRIMARY_MIN = 1.40
PRIMARY_MAX = 2.50
SHADOW_MAX = 3.00

TARGET_OUTCOMES = (
    "1X",
    "12",
    "X2",
)

EPS = 1e-6
L2 = 1.0


M15_FEATURES = (
    "median_odds",
    "bookmaker_count",
    "outcome_1x",
    "outcome_12",
    "outcome_x2",
    "m2b_lambda_home",
    "m2b_lambda_away",
    "m2b_lambda_sum",
    "m2b_lambda_abs_gap",
    "m2b_dc_probability",
    "m2b_market_edge",
)


def _clip_probability(value):
    return float(
        np.clip(
            float(value),
            EPS,
            1.0 - EPS,
        )
    )


def in_universe(
    odds,
    universe="PRIMARY",
):
    odds = float(odds)

    if universe == "PRIMARY":
        return (
            PRIMARY_MIN
            <= odds
            < PRIMARY_MAX
        )

    if universe == "SHADOW":
        return (
            PRIMARY_MIN
            <= odds
            <= SHADOW_MAX
        )

    raise ValueError(
        f"Unknown universe: {universe}"
    )


def no_vig_1x2(
    home_odds,
    draw_odds,
    away_odds,
):
    """Normalize three-way 1X2 prices to fair probabilities."""
    odds = np.asarray(
        [
            home_odds,
            draw_odds,
            away_odds,
        ],
        dtype=float,
    )

    if (
        not np.all(np.isfinite(odds))
        or np.any(odds <= 1.0)
    ):
        raise ValueError(
            "1X2 odds must be finite and > 1"
        )

    inverse = 1.0 / odds

    total = float(
        inverse.sum()
    )

    if total <= 0.0:
        raise ValueError(
            "Invalid 1X2 implied probabilities"
        )

    probabilities = (
        inverse / total
    )

    return tuple(
        float(value)
        for value in probabilities
    )


def dc_probability(
    p_home,
    p_draw,
    p_away,
    outcome,
):
    """Convert H/D/A probabilities to a Double Chance probability."""
    outcome = str(
        outcome
    ).upper()

    if outcome == "1X":
        return float(
            p_home + p_draw
        )

    if outcome == "12":
        return float(
            p_home + p_away
        )

    if outcome == "X2":
        return float(
            p_draw + p_away
        )

    raise ValueError(
        f"Unknown Double Chance outcome: {outcome}"
    )


def poisson_1x2(
    lambda_home,
    lambda_away,
):
    """Independent-Poisson H/D/A probabilities via Skellam goal difference."""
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
    ):
        raise ValueError(
            "Poisson lambdas must be finite and non-negative"
        )

    if lh == 0.0 and la == 0.0:
        return (
            0.0,
            1.0,
            0.0,
        )

    if la == 0.0:
        p_draw = math.exp(
            -lh
        )

        return (
            1.0 - p_draw,
            p_draw,
            0.0,
        )

    if lh == 0.0:
        p_draw = math.exp(
            -la
        )

        return (
            0.0,
            p_draw,
            1.0 - p_draw,
        )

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

    p_home = float(
        1.0
        - skellam.cdf(
            0,
            lh,
            la,
        )
    )

    values = np.asarray(
        [
            p_home,
            p_draw,
            p_away,
        ],
        dtype=float,
    )

    # Numerical safety only.
    values = np.clip(
        values,
        0.0,
        1.0,
    )

    total = float(
        values.sum()
    )

    if total <= 0.0:
        raise ValueError(
            "Invalid Poisson 1X2 probabilities"
        )

    values /= total

    return tuple(
        float(value)
        for value in values
    )


def poisson_dc_probability(
    lambda_home,
    lambda_away,
    outcome,
):
    return dc_probability(
        *poisson_1x2(
            lambda_home,
            lambda_away,
        ),
        outcome,
    )


def match_result(
    home_goals,
    away_goals,
):
    home = int(
        home_goals
    )
    away = int(
        away_goals
    )

    if home > away:
        return "H"

    if home < away:
        return "A"

    return "D"


def dc_hit(
    home_goals,
    away_goals,
    outcome,
):
    result = match_result(
        home_goals,
        away_goals,
    )

    outcome = str(
        outcome
    ).upper()

    if outcome == "1X":
        return int(
            result in (
                "H",
                "D",
            )
        )

    if outcome == "12":
        return int(
            result in (
                "H",
                "A",
            )
        )

    if outcome == "X2":
        return int(
            result in (
                "D",
                "A",
            )
        )

    raise ValueError(
        f"Unknown Double Chance outcome: {outcome}"
    )


def _row_priority(row):
    return (
        int(
            row.get(
                "bookmaker_count",
                0,
            )
            or 0
        ),
        float(
            row.get(
                "median_odds",
                0.0,
            )
            or 0.0
        ),
    )


def build_market_pairs(
    inventory,
):
    """
    Build match-level:
      - complete H/D/A 1X2 market
      - available Double Chance outcomes

    Fair DC probability is derived from normalized 1X2 median prices.
    DC price itself remains the real Double Chance median price.
    """
    grouped = defaultdict(
        lambda: {
            "1x2": {},
            "dc": {},
        }
    )

    quality = Counter()

    for row in inventory:
        if row.get(
            "pre_match_valid"
        ) is not True:
            continue

        family = str(
            row.get(
                "market_family",
                "",
            )
        ).upper()

        outcome = str(
            row.get(
                "outcome",
                "",
            )
        ).upper()

        if family == "1X2":
            if outcome not in (
                "H",
                "D",
                "A",
            ):
                quality[
                    "unknown_1x2_outcome"
                ] += 1
                continue

            bucket = grouped[
                int(
                    row[
                        "match_id"
                    ]
                )
            ][
                "1x2"
            ]

            previous = bucket.get(
                outcome
            )

            if (
                previous is None
                or _row_priority(
                    row
                )
                > _row_priority(
                    previous
                )
            ):
                bucket[
                    outcome
                ] = row

        elif family == "DOUBLE_CHANCE":
            if outcome not in TARGET_OUTCOMES:
                quality[
                    "unknown_dc_outcome"
                ] += 1
                continue

            bucket = grouped[
                int(
                    row[
                        "match_id"
                    ]
                )
            ][
                "dc"
            ]

            previous = bucket.get(
                outcome
            )

            if (
                previous is None
                or _row_priority(
                    row
                )
                > _row_priority(
                    previous
                )
            ):
                bucket[
                    outcome
                ] = row

    result = {}

    for match_id, markets in grouped.items():
        x12 = markets[
            "1x2"
        ]

        dc = markets[
            "dc"
        ]

        if not dc:
            continue

        if set(
            x12
        ) != {
            "H",
            "D",
            "A",
        }:
            quality[
                "missing_complete_1x2"
            ] += 1
            continue

        kickoffs = {
            x12[
                outcome
            ][
                "kickoff"
            ]
            for outcome in (
                "H",
                "D",
                "A",
            )
        }

        kickoffs.update(
            row[
                "kickoff"
            ]
            for row in dc.values()
        )

        if len(
            kickoffs
        ) != 1:
            quality[
                "kickoff_mismatch"
            ] += 1
            continue

        try:
            p_home, p_draw, p_away = (
                no_vig_1x2(
                    x12[
                        "H"
                    ][
                        "median_odds"
                    ],
                    x12[
                        "D"
                    ][
                        "median_odds"
                    ],
                    x12[
                        "A"
                    ][
                        "median_odds"
                    ],
                )
            )
        except ValueError:
            quality[
                "invalid_1x2_odds"
            ] += 1
            continue

        result[
            match_id
        ] = {
            "match_id": (
                match_id
            ),
            "kickoff": next(
                iter(
                    kickoffs
                )
            ),
            "1x2": x12,
            "dc": dc,
            "p_home": p_home,
            "p_draw": p_draw,
            "p_away": p_away,
        }

    quality[
        "complete_market_matches"
    ] = len(
        result
    )

    return (
        result,
        dict(
            quality
        ),
    )


def feature_vector(
    row,
):
    outcome = str(
        row[
            "outcome"
        ]
    ).upper()

    market_probability = float(
        row[
            "market_probability"
        ]
    )

    m2b_probability = float(
        row[
            "m2b_dc_probability"
        ]
    )

    lh = float(
        row[
            "m2b_lambda_home"
        ]
    )

    la = float(
        row[
            "m2b_lambda_away"
        ]
    )

    return np.asarray(
        [
            float(
                row[
                    "median_odds"
                ]
            ),
            float(
                row[
                    "bookmaker_count"
                ]
            ),
            float(
                outcome == "1X"
            ),
            float(
                outcome == "12"
            ),
            float(
                outcome == "X2"
            ),
            lh,
            la,
            lh + la,
            abs(
                lh - la
            ),
            m2b_probability,
            (
                m2b_probability
                - market_probability
            ),
        ],
        dtype=float,
    )


def feature_matrix(
    rows,
):
    return np.asarray(
        [
            feature_vector(
                row
            )
            for row in rows
        ],
        dtype=float,
    )


@dataclass
class OffsetDoubleChanceModel:
    scaler: StandardScaler
    coefficients: np.ndarray
    intercept: float
    feature_names: tuple
    optimizer: dict

    def correction(
        self,
        rows,
    ):
        x = feature_matrix(
            rows
        )

        scaled = self.scaler.transform(
            x
        )

        return (
            float(
                self.intercept
            )
            + scaled
            @ np.asarray(
                self.coefficients,
                dtype=float,
            )
        )

    def predict_proba(
        self,
        rows,
    ):
        market = np.asarray(
            [
                _clip_probability(
                    row[
                        "market_probability"
                    ]
                )
                for row in rows
            ],
            dtype=float,
        )

        offset = np.asarray(
            [
                market_logit(
                    value
                )
                for value in market
            ],
            dtype=float,
        )

        logits = (
            offset
            + self.correction(
                rows
            )
        )

        return np.asarray(
            [
                sigmoid(
                    value
                )
                for value in logits
            ],
            dtype=float,
        )


def fit_offset(
    rows,
):
    if not rows:
        raise ValueError(
            "M15 training rows are empty"
        )

    x = feature_matrix(
        rows
    )

    y = np.asarray(
        [
            int(
                row[
                    "hit"
                ]
            )
            for row in rows
        ],
        dtype=float,
    )

    market = np.asarray(
        [
            _clip_probability(
                row[
                    "market_probability"
                ]
            )
            for row in rows
        ],
        dtype=float,
    )

    offset = np.asarray(
        [
            market_logit(
                value
            )
            for value in market
        ],
        dtype=float,
    )

    scaler = StandardScaler()

    z = scaler.fit_transform(
        x
    )

    n_features = z.shape[
        1
    ]

    def objective(
        parameters,
    ):
        intercept = parameters[
            0
        ]

        beta = parameters[
            1:
        ]

        logits = (
            offset
            + intercept
            + z @ beta
        )

        probabilities = (
            1.0
            / (
                1.0
                + np.exp(
                    -np.clip(
                        logits,
                        -40.0,
                        40.0,
                    )
                )
            )
        )

        probabilities = np.clip(
            probabilities,
            EPS,
            1.0 - EPS,
        )

        loss = -np.sum(
            y
            * np.log(
                probabilities
            )
            + (
                1.0 - y
            )
            * np.log(
                1.0
                - probabilities
            )
        )

        penalty = (
            0.5
            * L2
            * float(
                beta @ beta
            )
        )

        return float(
            loss
            + penalty
        )

    initial = np.zeros(
        n_features + 1,
        dtype=float,
    )

    result = minimize(
        objective,
        initial,
        method="L-BFGS-B",
        options={
            "maxiter": 5000,
        },
    )

    if not result.success:
        raise RuntimeError(
            "M15 optimizer failed: "
            f"{result.message}"
        )

    return OffsetDoubleChanceModel(
        scaler=scaler,
        intercept=float(
            result.x[
                0
            ]
        ),
        coefficients=np.asarray(
            result.x[
                1:
            ],
            dtype=float,
        ),
        feature_names=tuple(
            M15_FEATURES
        ),
        optimizer={
            "success": bool(
                result.success
            ),
            "message": str(
                result.message
            ),
            "iterations": int(
                result.nit
            ),
            "objective": float(
                result.fun
            ),
        },
    )
