"""Probability validation and core Arena metrics."""

import math


PROBABILITY_TOLERANCE = 1e-8
PROBABILITY_FLOOR = 1e-15


def validate_probability_vector(probabilities):
    values = tuple(float(value) for value in probabilities)

    if len(values) != 3:
        raise ValueError(
            "1X2 probability vector must contain exactly 3 values"
        )

    if not all(math.isfinite(value) for value in values):
        raise ValueError("Probability vector contains non-finite value")

    if not all(0.0 <= value <= 1.0 for value in values):
        raise ValueError("Probability outside [0, 1]")

    if abs(sum(values) - 1.0) > PROBABILITY_TOLERANCE:
        raise ValueError(
            f"Probability vector does not sum to 1: {values}"
        )

    return values


def multiclass_logloss(probabilities, outcome):
    probabilities = validate_probability_vector(probabilities)
    probability = max(
        probabilities[int(outcome)],
        PROBABILITY_FLOOR,
    )
    return -math.log(probability)


def multiclass_brier(probabilities, outcome):
    probabilities = validate_probability_vector(probabilities)

    return sum(
        (
            probability
            - (1.0 if index == int(outcome) else 0.0)
        )
        ** 2
        for index, probability in enumerate(probabilities)
    )


def _safe_auc(labels, scores):
    from sklearn.metrics import roc_auc_score

    if len(set(labels)) < 2:
        return None

    return float(
        roc_auc_score(
            labels,
            scores,
        )
    )


def _safe_average_precision(labels, scores):
    from sklearn.metrics import average_precision_score

    if not labels or not any(labels):
        return None

    return float(
        average_precision_score(
            labels,
            scores,
        )
    )


def summarize_predictions(rows):
    """
    Summarize paired 1X2 prediction rows.

    Each row is:
        {
            "outcome": 0/1/2,
            "probabilities": (p_home, p_draw, p_away)
        }
    """
    if not rows:
        raise ValueError(
            "No predictions to summarize"
        )

    total_logloss = 0.0
    total_brier = 0.0

    correct = 0
    confidences = []

    predicted_counts = {
        0: 0,
        1: 0,
        2: 0,
    }

    draw_labels = []
    draw_scores = []

    ha_labels = []
    ha_scores = []
    ha_correct = 0
    ha_logloss = 0.0
    ha_brier = 0.0

    for row in rows:
        outcome = int(row["outcome"])

        probabilities = (
            validate_probability_vector(
                row["probabilities"]
            )
        )

        total_logloss += multiclass_logloss(
            probabilities,
            outcome,
        )
        total_brier += multiclass_brier(
            probabilities,
            outcome,
        )

        prediction = max(
            range(3),
            key=probabilities.__getitem__,
        )

        predicted_counts[prediction] += 1

        confidence = max(probabilities)
        confidences.append(confidence)

        if prediction == outcome:
            correct += 1

        is_draw = 1 if outcome == 1 else 0

        draw_labels.append(is_draw)
        draw_scores.append(
            probabilities[1]
        )

        if outcome != 1:
            denominator = (
                probabilities[0]
                + probabilities[2]
            )

            if denominator <= 0:
                side_home_probability = 0.5
            else:
                side_home_probability = (
                    probabilities[0]
                    / denominator
                )

            label = (
                1
                if outcome == 0
                else 0
            )

            prediction_home = (
                side_home_probability >= 0.5
            )

            if prediction_home == bool(label):
                ha_correct += 1

            p_true = (
                side_home_probability
                if label
                else (
                    1.0
                    - side_home_probability
                )
            )

            p_true = max(
                min(p_true, 1.0 - 1e-15),
                1e-15,
            )

            ha_logloss += -math.log(p_true)
            ha_brier += (
                side_home_probability
                - label
            ) ** 2

            ha_labels.append(label)
            ha_scores.append(
                side_home_probability
            )

    n = len(rows)

    accuracy = correct / n
    mean_confidence = (
        sum(confidences) / n
    )

    draw_true = [
        score
        for label, score
        in zip(draw_labels, draw_scores)
        if label == 1
    ]

    draw_false = [
        score
        for label, score
        in zip(draw_labels, draw_scores)
        if label == 0
    ]

    ha_n = len(ha_labels)

    return {
        "n": n,
        "accuracy": accuracy,
        "multiclass_logloss": (
            total_logloss / n
        ),
        "multiclass_brier": (
            total_brier / n
        ),
        "mean_confidence": (
            mean_confidence
        ),
        "calibration_gap": (
            accuracy
            - mean_confidence
        ),
        "predicted_counts": {
            "H": predicted_counts[0],
            "D": predicted_counts[1],
            "A": predicted_counts[2],
        },
        "draw": {
            "prevalence": (
                sum(draw_labels) / n
            ),
            "roc_auc": _safe_auc(
                draw_labels,
                draw_scores,
            ),
            "average_precision": (
                _safe_average_precision(
                    draw_labels,
                    draw_scores,
                )
            ),
            "mean_p_draw_actual_draw": (
                sum(draw_true)
                / len(draw_true)
                if draw_true
                else None
            ),
            "mean_p_draw_non_draw": (
                sum(draw_false)
                / len(draw_false)
                if draw_false
                else None
            ),
        },
        "home_away": {
            "n": ha_n,
            "accuracy": (
                ha_correct / ha_n
                if ha_n
                else None
            ),
            "roc_auc": (
                _safe_auc(
                    ha_labels,
                    ha_scores,
                )
                if ha_n
                else None
            ),
            "logloss": (
                ha_logloss / ha_n
                if ha_n
                else None
            ),
            "brier": (
                ha_brier / ha_n
                if ha_n
                else None
            ),
        },
    }
