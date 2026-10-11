"""Market-first, train-fitted OU25 controller. No betting actions."""

from dataclasses import dataclass
from math import isfinite


def probabilities(row):
    m = float(row["market_over"])
    p = float(row["model_over"])

    if not all(isfinite(v) and 0 <= v <= 1 for v in (m, p)):
        raise ValueError("Invalid probabilities")

    return m, p


def regime(row):
    market, model = probabilities(row)

    confidence = abs(2 * market - 1)
    disagreement = abs(model - market)

    return (
        f"C{int(confidence >= 0.20)}"
        f"_D{int(disagreement >= 0.03)}"
    )


@dataclass(frozen=True)
class Controller:
    weights: dict
    counts: dict

    def predict(self, row):
        market, model = probabilities(row)
        weight = self.weights.get(regime(row), 0.0)

        over = market + weight * (model - market)

        return {
            "over": over,
            "under": 1 - over,
            "model_weight": weight,
            "source": "BLEND" if weight > 0 else "MARKET",
            "official_pick": "NO_PICK",
        }


def fit_controller(
    rows,
    *,
    min_samples=150,
    prior_strength=250,
):
    """
    Train-only Brier-optimal convex mixing.

    Regimes and shrinkage are fixed before fitting.
    No outcome-dependent selection during inference.
    """

    groups = {}

    for row in rows:
        if row.get("split") != "TRAIN":
            raise ValueError("Only TRAIN rows allowed")

        actual = row.get("actual_over")

        if type(actual) is not int or actual not in (0, 1):
            raise ValueError("Invalid training label")

        market, model = probabilities(row)
        groups.setdefault(regime(row), []).append(
            (market, model, actual)
        )

    weights = {}
    counts = {}

    for name, group in sorted(groups.items()):
        n = len(group)
        counts[name] = n

        if n < min_samples:
            weights[name] = 0.0
            continue

        numerator = sum(
            (y - market) * (model - market)
            for market, model, y in group
        )

        denominator = sum(
            (model - market) ** 2
            for market, model, _ in group
        )

        if denominator <= 1e-12:
            weights[name] = 0.0
            continue

        fitted = max(
            0.0,
            min(1.0, numerator / denominator),
        )

        weights[name] = (
            fitted * n / (n + prior_strength)
        )

    return Controller(weights=weights, counts=counts)
