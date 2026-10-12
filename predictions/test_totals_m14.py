import math

import numpy as np
from sklearn.preprocessing import StandardScaler

from predictions.services.model_arena.totals_m14 import (
    M14_FEATURES,
    OffsetTotalsModel,
    candidate_hit,
    feature_vector,
    in_universe,
    no_vig,
    poisson_total_over,
    poisson_total_probability,
    poisson_total_under,
    total_result,
)


def test_poisson_total_25_known_value():
    expected_under = math.exp(-2.5) * (
        1.0 + 2.5 + (2.5 ** 2) / 2.0
    )

    actual_under = float(poisson_total_under(1.4, 1.1, 2.5))
    actual_over = float(poisson_total_over(1.4, 1.1, 2.5))

    assert abs(actual_under - expected_under) < 1e-12
    assert abs(actual_under + actual_over - 1.0) < 1e-12


def test_all_target_lines_sum_to_one():
    for line in (1.5, 2.5, 3.5):
        over = float(poisson_total_over(1.75, 1.10, line))
        under = float(poisson_total_under(1.75, 1.10, line))

        assert 0.0 <= over <= 1.0
        assert 0.0 <= under <= 1.0
        assert abs(over + under - 1.0) < 1e-12


def test_monotonic_over_probability():
    p15 = float(poisson_total_over(1.4, 1.1, 1.5))
    p25 = float(poisson_total_over(1.4, 1.1, 2.5))
    p35 = float(poisson_total_over(1.4, 1.1, 3.5))

    assert p15 > p25 > p35


def test_zero_lambda_edges():
    for line in (1.5, 2.5, 3.5):
        assert float(poisson_total_under(0.0, 0.0, line)) == 1.0
        assert float(poisson_total_over(0.0, 0.0, line)) == 0.0


def test_total_settlement():
    assert total_result(1, 1, 1.5) == "OVER"
    assert total_result(1, 0, 1.5) == "UNDER"

    assert total_result(2, 1, 2.5) == "OVER"
    assert total_result(1, 1, 2.5) == "UNDER"

    assert total_result(2, 2, 3.5) == "OVER"
    assert total_result(2, 1, 3.5) == "UNDER"

    assert candidate_hit(2, 1, 2.5, "OVER") == 1
    assert candidate_hit(2, 1, 2.5, "UNDER") == 0


def test_no_vig_sums_to_one():
    over, under = no_vig(1.90, 2.00)

    assert 0.0 < over < 1.0
    assert 0.0 < under < 1.0
    assert abs(over + under - 1.0) < 1e-12


def test_primary_shadow_boundaries():
    assert in_universe(1.40, "PRIMARY")
    assert in_universe(2.4999, "PRIMARY")
    assert not in_universe(2.50, "PRIMARY")

    assert in_universe(1.40, "SHADOW")
    assert in_universe(3.00, "SHADOW")
    assert not in_universe(3.0001, "SHADOW")


def _row(market_probability=0.55):
    lh = 1.4
    la = 1.1

    p = poisson_total_probability(
        lh,
        la,
        2.5,
        "OVER",
    )

    return {
        "median_odds": 1.90,
        "bookmaker_count": 5,
        "outcome": "OVER",
        "m2b_lambda_home": lh,
        "m2b_lambda_away": la,
        "m2b_total_probability": p,
        "market_probability": market_probability,
    }


def test_feature_vector_width_and_finite():
    values = feature_vector(_row())

    assert values.shape == (len(M14_FEATURES),)
    assert np.all(np.isfinite(values))


def test_zero_correction_equals_market_probability():
    row = _row(market_probability=0.57)

    scaler = StandardScaler()
    scaler.fit(np.asarray([feature_vector(row)], dtype=float))

    model = OffsetTotalsModel(
        scaler=scaler,
        coefficients=np.zeros(len(M14_FEATURES), dtype=float),
        intercept=0.0,
        line=2.5,
    )

    prediction = float(model.predict_proba([row])[0])

    assert abs(prediction - 0.57) < 1e-12
