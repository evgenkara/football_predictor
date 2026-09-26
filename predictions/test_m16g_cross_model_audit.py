import os

os.environ.setdefault(
    "DJANGO_SETTINGS_MODULE",
    "config.settings",
)

import django

django.setup()

from predictions.services.model_arena.m16g_cross_model_audit import (
    auc_fragility,
    evaluate,
    extreme_metrics,
)


def synthetic_rows():
    rows = []

    # Robust + correct.
    for index in range(50):
        rows.append({
            "match_id": index,
            "confidence": (
                0.55
                + (
                    index % 5
                )
                * 0.01
            ),
            "market_ha_gap": (
                0.30
                + index
                * 0.001
            ),
            "draw_pressure": -0.02,
            "correct": True,
            "loss": False,
            "draw_loss": False,
            "opposite_loss": False,
        })

    # Fragile + loss.
    for index in range(50):
        rows.append({
            "match_id": (
                100 + index
            ),
            "confidence": (
                0.55
                + (
                    index % 5
                )
                * 0.01
            ),
            "market_ha_gap": (
                0.03
                + index
                * 0.001
            ),
            "draw_pressure": 0.04,
            "correct": False,
            "loss": True,
            "draw_loss": (
                index % 2 == 0
            ),
            "opposite_loss": (
                index % 2 == 1
            ),
        })

    return rows


def test_primary_fragility_auc_direction():
    rows = synthetic_rows()

    assert (
        auc_fragility(
            rows
        )
        > 0.99
    )


def test_extreme_fragility_direction():
    metrics = extreme_metrics(
        synthetic_rows()
    )

    assert (
        metrics[
            "fragile20_accuracy"
        ]
        <
        metrics[
            "robust20_accuracy"
        ]
    )

    assert (
        metrics[
            "fragile_minus_robust"
        ]
        < 0.0
    )


def test_evaluate_full_triplet():
    result = evaluate(
        "TEST",
        "SYNTHETIC",
        synthetic_rows(),
    )

    assert result["n"] == 100

    assert (
        result[
            "primary_fragility_auc"
        ]
        > 0.99
    )

    assert (
        result[
            "primary_confidence_conditional_auc"
        ]
        > 0.99
    )

    assert (
        result[
            "secondary_draw_pressure_auc"
        ]
        > 0.99
    )
