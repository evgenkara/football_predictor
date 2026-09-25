import os

import pytest

os.environ.setdefault(
    "DJANGO_SETTINGS_MODULE",
    "config.settings",
)

import django

django.setup()

from predictions.services.model_arena.goal_distribution_m16f import (
    EXPERIMENT,
    CUTOFF,
    InfeasibleGoalDistribution,
    btts_yes,
    maximum_btts_for_total,
    multiclass_metrics,
    poisson_1x2,
    solve_goal_split,
)


def test_contract():
    assert (
        EXPERIMENT
        == "m16f_cross_market_goal_distribution_v0"
    )

    assert (
        CUTOFF
        == "2026-09-15T00:00:00+00:00"
    )


def test_maximum_btts_is_equal_split():
    total = 2.8

    maximum = (
        maximum_btts_for_total(
            total
        )
    )

    assert maximum == pytest.approx(
        btts_yes(
            1.4,
            1.4,
        )
    )


def test_solve_exactly_preserves_total_and_btts():
    total = 2.6

    target = btts_yes(
        1.7,
        0.9,
    )

    result = solve_goal_split(
        total,
        target,
        0.55,
        0.25,
    )

    assert (
        result["lambda_home"]
        + result["lambda_away"]
        == pytest.approx(
            total,
            abs=1e-10,
        )
    )

    assert (
        result[
            "reconstructed_btts_yes"
        ]
        == pytest.approx(
            target,
            abs=1e-10,
        )
    )

    assert (
        result["lambda_home"]
        > result["lambda_away"]
    )


def test_away_direction_reverses_split():
    target = btts_yes(
        1.8,
        0.7,
    )

    result = solve_goal_split(
        2.5,
        target,
        0.20,
        0.55,
    )

    assert (
        result["lambda_away"]
        > result["lambda_home"]
    )


def test_infeasible_btts_rejected_not_clipped():
    total = 2.0

    maximum = (
        maximum_btts_for_total(
            total
        )
    )

    with pytest.raises(
        InfeasibleGoalDistribution,
    ):
        solve_goal_split(
            total,
            maximum + 0.01,
            0.50,
            0.20,
        )


def test_poisson_1x2_is_coherent():
    probabilities = (
        poisson_1x2(
            1.8,
            0.8,
        )
    )

    assert sum(
        probabilities.values()
    ) == pytest.approx(
        1.0
    )

    assert (
        probabilities["HOME"]
        > probabilities["AWAY"]
    )


def test_equal_lambdas_have_symmetric_home_away():
    probabilities = (
        poisson_1x2(
            1.2,
            1.2,
        )
    )

    assert (
        probabilities["HOME"]
        == pytest.approx(
            probabilities["AWAY"]
        )
    )


def test_multiclass_perfect_probabilities():
    metrics = (
        multiclass_metrics(
            [
                "HOME",
                "DRAW",
                "AWAY",
            ],
            [
                [1, 0, 0],
                [0, 1, 0],
                [0, 0, 1],
            ],
        )
    )

    assert (
        metrics[
            "argmax_accuracy"
        ]
        == 1.0
    )

    assert (
        metrics["brier"]
        == 0.0
    )

    assert (
        metrics["logloss"]
        < 1e-9
    )
