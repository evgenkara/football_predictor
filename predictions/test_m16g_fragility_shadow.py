import os

os.environ.setdefault(
    "DJANGO_SETTINGS_MODULE",
    "config.settings",
)

import django

django.setup()

from predictions.services.model_arena.m16g_fragility_shadow import (
    auc_binary,
    dc_state,
    metric_summary,
    poisson_btts,
    solve_dc,
)


def test_auc_binary_perfect_ranking():
    assert (
        auc_binary(
            [0.8, 0.9, 1.0],
            [0.1, 0.2, 0.3],
        )
        == 1.0
    )


def test_dc_solver_recovers_structural_state():
    total = 2.75
    share = 0.59
    rho = -0.06

    lambda_home = (
        total * share
    )

    lambda_away = (
        total - lambda_home
    )

    base_btts = poisson_btts(
        lambda_home,
        lambda_away,
    )

    cell = (
        __import__("math").exp(-total)
        * lambda_home
        * lambda_away
    )

    target_btts = (
        base_btts
        - cell * rho
    )

    state = dc_state(
        total,
        share,
        target_btts,
    )

    assert state is not None

    direction = (
        state["p_home"]
        / (
            state["p_home"]
            + state["p_away"]
        )
    )

    solved = solve_dc(
        total,
        target_btts,
        direction,
        1.0 - direction,
    )

    assert solved is not None

    assert abs(
        solved["rho"]
        - rho
    ) < 1e-7

    assert abs(
        solved["p_draw"]
        - state["p_draw"]
    ) < 1e-7


def test_fragility_metrics_detect_orthogonal_risk():
    rows = []

    for confidence_band in range(5):

        confidence = (
            0.40
            + confidence_band
            * 0.07
        )

        for index in range(10):

            rows.append({
                "match_id": (
                    confidence_band
                    * 100
                    + index
                ),
                "confidence": confidence,
                "market_ha_gap": (
                    0.35
                    + index
                    * 0.002
                ),
                "draw_pressure": (
                    -0.03
                    + index
                    * 0.001
                ),
                "correct": True,
                "loss": False,
                "draw_loss": False,
                "opposite_loss": False,
            })

        for index in range(10):

            draw_loss = (
                index % 2 == 0
            )

            rows.append({
                "match_id": (
                    confidence_band
                    * 100
                    + 50
                    + index
                ),
                "confidence": confidence,
                "market_ha_gap": (
                    0.04
                    + index
                    * 0.002
                ),
                "draw_pressure": (
                    0.04
                    + index
                    * 0.001
                ),
                "correct": False,
                "loss": True,
                "draw_loss": draw_loss,
                "opposite_loss": (
                    not draw_loss
                ),
            })

    metrics = metric_summary(
        rows
    )

    assert (
        metrics[
            "primary_market_ha_gap_fragility_auc"
        ]
        > 0.95
    )

    assert (
        metrics[
            "secondary_draw_pressure_fragility_auc"
        ]
        > 0.95
    )

    assert (
        metrics[
            "draw_pressure_confidence_conditional_auc"
        ]
        > 0.95
    )
