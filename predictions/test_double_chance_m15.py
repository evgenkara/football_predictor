import numpy as np
from sklearn.preprocessing import StandardScaler

from predictions.services.model_arena.double_chance_m15 import (
    M15_FEATURES,
    OffsetDoubleChanceModel,
    build_market_pairs,
    dc_hit,
    dc_probability,
    feature_vector,
    in_universe,
    no_vig_1x2,
    poisson_1x2,
    poisson_dc_probability,
)


def test_minimum_odds_is_hard_140():
    assert not in_universe(
        1.3999,
        "PRIMARY",
    )

    assert in_universe(
        1.40,
        "PRIMARY",
    )

    assert in_universe(
        2.4999,
        "PRIMARY",
    )

    assert not in_universe(
        2.50,
        "PRIMARY",
    )


def test_shadow_boundaries():
    assert in_universe(
        1.40,
        "SHADOW",
    )

    assert in_universe(
        3.00,
        "SHADOW",
    )

    assert not in_universe(
        3.0001,
        "SHADOW",
    )


def test_no_vig_1x2_sums_one():
    p_h, p_d, p_a = no_vig_1x2(
        2.00,
        3.50,
        4.00,
    )

    assert abs(
        p_h
        + p_d
        + p_a
        - 1.0
    ) < 1e-12


def test_dc_probability_identity():
    p_h = 0.45
    p_d = 0.30
    p_a = 0.25

    assert (
        dc_probability(
            p_h,
            p_d,
            p_a,
            "1X",
        )
        == 0.75
    )

    assert (
        dc_probability(
            p_h,
            p_d,
            p_a,
            "12",
        )
        == 0.70
    )

    assert (
        dc_probability(
            p_h,
            p_d,
            p_a,
            "X2",
        )
        == 0.55
    )


def test_poisson_1x2_sums_one():
    p_h, p_d, p_a = poisson_1x2(
        1.7,
        1.1,
    )

    assert all(
        0.0
        <= value
        <= 1.0
        for value in (
            p_h,
            p_d,
            p_a,
        )
    )

    assert abs(
        p_h
        + p_d
        + p_a
        - 1.0
    ) < 1e-10


def test_poisson_dc_consistent():
    p_h, p_d, p_a = poisson_1x2(
        1.5,
        1.0,
    )

    expected = (
        p_h
        + p_d
    )

    actual = poisson_dc_probability(
        1.5,
        1.0,
        "1X",
    )

    assert abs(
        actual
        - expected
    ) < 1e-12


def test_dc_settlement():
    # Home win.
    assert dc_hit(
        2,
        0,
        "1X",
    ) == 1

    assert dc_hit(
        2,
        0,
        "12",
    ) == 1

    assert dc_hit(
        2,
        0,
        "X2",
    ) == 0

    # Draw.
    assert dc_hit(
        1,
        1,
        "1X",
    ) == 1

    assert dc_hit(
        1,
        1,
        "12",
    ) == 0

    assert dc_hit(
        1,
        1,
        "X2",
    ) == 1

    # Away.
    assert dc_hit(
        0,
        2,
        "1X",
    ) == 0

    assert dc_hit(
        0,
        2,
        "12",
    ) == 1

    assert dc_hit(
        0,
        2,
        "X2",
    ) == 1


def _inventory():
    kickoff = (
        "2026-09-10T18:00:00+00:00"
    )

    return [
        {
            "match_id": 1,
            "kickoff": kickoff,
            "market_family": "1X2",
            "outcome": "H",
            "median_odds": 2.0,
            "bookmaker_count": 5,
            "pre_match_valid": True,
        },
        {
            "match_id": 1,
            "kickoff": kickoff,
            "market_family": "1X2",
            "outcome": "D",
            "median_odds": 3.5,
            "bookmaker_count": 5,
            "pre_match_valid": True,
        },
        {
            "match_id": 1,
            "kickoff": kickoff,
            "market_family": "1X2",
            "outcome": "A",
            "median_odds": 4.0,
            "bookmaker_count": 5,
            "pre_match_valid": True,
        },
        {
            "match_id": 1,
            "kickoff": kickoff,
            "market_family": "DOUBLE_CHANCE",
            "outcome": "1X",
            "median_odds": 1.40,
            "best_odds": 1.45,
            "bookmaker_count": 5,
            "pre_match_valid": True,
        },
        {
            "match_id": 1,
            "kickoff": kickoff,
            "market_family": "DOUBLE_CHANCE",
            "outcome": "X2",
            "median_odds": 1.80,
            "best_odds": 1.90,
            "bookmaker_count": 5,
            "pre_match_valid": True,
        },
    ]


def test_market_pair_uses_complete_1x2():
    pairs, quality = build_market_pairs(
        _inventory()
    )

    assert 1 in pairs

    assert set(
        pairs[1][
            "1x2"
        ]
    ) == {
        "H",
        "D",
        "A",
    }

    assert set(
        pairs[1][
            "dc"
        ]
    ) == {
        "1X",
        "X2",
    }

    assert (
        quality[
            "complete_market_matches"
        ]
        == 1
    )


def test_feature_vector():
    row = {
        "median_odds": 1.60,
        "bookmaker_count": 5,
        "outcome": "X2",
        "market_probability": 0.62,
        "m2b_lambda_home": 1.2,
        "m2b_lambda_away": 1.4,
        "m2b_dc_probability": 0.65,
    }

    vector = feature_vector(
        row
    )

    assert vector.shape == (
        len(
            M15_FEATURES
        ),
    )

    assert np.all(
        np.isfinite(
            vector
        )
    )


def test_zero_correction_equals_market():
    row = {
        "median_odds": 1.60,
        "bookmaker_count": 5,
        "outcome": "X2",
        "market_probability": 0.62,
        "m2b_lambda_home": 1.2,
        "m2b_lambda_away": 1.4,
        "m2b_dc_probability": 0.65,
    }

    vector = feature_vector(
        row
    )

    scaler = StandardScaler()

    scaler.fit(
        np.asarray(
            [
                vector,
            ],
            dtype=float,
        )
    )

    model = OffsetDoubleChanceModel(
        scaler=scaler,
        coefficients=np.zeros(
            len(
                M15_FEATURES
            ),
            dtype=float,
        ),
        intercept=0.0,
        feature_names=tuple(
            M15_FEATURES
        ),
        optimizer={},
    )

    probability = float(
        model.predict_proba(
            [
                row,
            ]
        )[0]
    )

    assert abs(
        probability
        - 0.62
    ) < 1e-12
