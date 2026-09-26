from predictions.services.model_arena.m16l_temporal_movement_shadow import (
    auc_binary,
    evaluate_rows,
    movement_features,
)


def test_movement_primary_direction():
    p24 = {
        "HOME": 0.60,
        "DRAW": 0.24,
        "AWAY": 0.16,
    }

    p6 = {
        "HOME": 0.52,
        "DRAW": 0.27,
        "AWAY": 0.21,
    }

    result = movement_features(
        p24,
        p6,
        "HOME",
    )

    assert abs(
        result[
            "adverse_move_t24_t6"
        ]
        - 0.08
    ) < 1e-12

    assert (
        result[
            "draw_rise_t24_t6"
        ]
        > 0
    )

    assert (
        result[
            "opposite_rise_t24_t6"
        ]
        > 0
    )


def test_auc_binary_direction():
    auc = auc_binary(
        [0.20, 0.30, 0.40],
        [-0.20, -0.10, 0.00],
    )

    assert auc > 0.99


def test_evaluate_rows_fragility_direction():
    rows = []

    for index in range(100):
        loss = index >= 50

        rows.append({
            "match_id": index,
            "correct": not loss,
            "loss": loss,
            "confidence": (
                0.50
                + (index % 5) * 0.01
            ),
            "market_ha_gap_t24": (
                0.20
                + (index % 7) * 0.01
            ),
            "adverse_move_t24_t6": (
                0.10
                if loss
                else -0.10
            ),
        })

    result = evaluate_rows(
        rows
    )

    assert result["n"] == 100
    assert result["primary_auc"] > 0.99
    assert result["low20_accuracy"] > result["high20_accuracy"]
