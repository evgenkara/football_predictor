import os

import pytest

os.environ.setdefault(
    "DJANGO_SETTINGS_MODULE",
    "config.settings",
)

import django

django.setup()

from predictions.services.model_arena.btts_m13 import (
    btts_poisson,
)

from predictions.services.model_arena.goal_split_m16e import (
    EXPERIMENT,
    TRAINING_CUTOFF,
    binary_metrics,
    coherent_totals,
    hybrid_lambdas,
    m16e_btts_yes,
    m2b_home_share,
)


def test_contract():
    assert (
        EXPERIMENT
        == "m16e_goal_split_baseline_v0"
    )

    assert (
        TRAINING_CUTOFF
        == "2026-09-15T00:00:00+00:00"
    )


def test_share_uses_only_relative_m2b_strength():
    assert m2b_home_share(
        1.0,
        1.0,
    ) == pytest.approx(
        0.5
    )

    assert m2b_home_share(
        2.0,
        1.0,
    ) == pytest.approx(
        2.0 / 3.0
    )

    # Absolute scaling must not matter.
    assert m2b_home_share(
        20.0,
        10.0,
    ) == pytest.approx(
        2.0 / 3.0
    )


def test_hybrid_exactly_preserves_market_total():
    lh, la = hybrid_lambdas(
        2.75,
        1.8,
        0.9,
    )

    assert (
        lh + la
        == pytest.approx(
            2.75,
            abs=1e-12,
        )
    )


def test_hybrid_replaces_absolute_m2b_total():
    lh, la = hybrid_lambdas(
        3.0,
        1.0,
        1.0,
    )

    assert lh == pytest.approx(
        1.5
    )

    assert la == pytest.approx(
        1.5
    )


def test_btts_is_derived_from_hybrid_lambdas():
    probability = m16e_btts_yes(
        2.0,
        1.0,
        1.0,
    )

    assert probability == pytest.approx(
        float(
            btts_poisson(
                1.0,
                1.0,
            )
        )
    )


def test_coherent_totals_are_monotonic():
    probabilities = coherent_totals(
        2.5,
        (
            1.5,
            2.5,
            3.5,
        ),
    )

    assert (
        probabilities[1.5]
        >= probabilities[2.5]
        >= probabilities[3.5]
    )


def test_binary_metrics_perfect_forecast():
    metrics = binary_metrics(
        [0, 1],
        [0, 1],
    )

    assert metrics["n"] == 2
    assert metrics["brier"] == 0.0
    assert metrics["logloss"] < 1e-9


def test_invalid_zero_m2b_total_rejected():
    with pytest.raises(
        ValueError,
        match="positive",
    ):
        hybrid_lambdas(
            2.5,
            0.0,
            0.0,
        )
