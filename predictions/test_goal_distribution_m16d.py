import numpy as np
from sklearn.preprocessing import (
    StandardScaler,
)

from predictions.services.model_arena.goal_distribution_m16d import (
    M16D_FEATURES,
    TARGET_LINES,
    GoalDistributionM16D,
    build_distribution_features,
    feature_matrix,
    fit_goal_distribution_m16d,
    joint_market_lambda,
    poisson_over,
)


def make_row(
    i,
):
    market_lambda = (
        2.1
        + 0.03 * i
    )

    probs = {
        line: poisson_over(
            market_lambda,
            line,
        )
        for line in TARGET_LINES
    }

    features = (
        build_distribution_features(
            market_probabilities=probs,
            market_lambda=market_lambda,
            m2b_lambda_home=(
                1.1
                + 0.02 * i
            ),
            m2b_lambda_away=(
                0.9
                + 0.015 * i
            ),
        )
    )

    return {
        "match_id": i,
        "market_lambda": (
            market_lambda
        ),
        "total_goals": (
            i % 6
        ),
        **features,
    }


def rows():
    return [
        make_row(i)
        for i in range(
            1,
            31,
        )
    ]


def test_feature_contract():
    assert len(
        M16D_FEATURES
    ) == 5


def test_joint_lambda_reconstructs_poisson():
    expected = 2.75

    probabilities = {
        line: poisson_over(
            expected,
            line,
        )
        for line in TARGET_LINES
    }

    actual = joint_market_lambda(
        probabilities
    )

    assert abs(
        actual - expected
    ) < 1e-5


def test_feature_width():
    matrix = feature_matrix(
        rows()
    )

    assert matrix.shape == (
        30,
        len(
            M16D_FEATURES
        ),
    )


def test_fit():
    model = (
        fit_goal_distribution_m16d(
            rows()
        )
    )

    assert (
        model.optimizer_success
    )

    assert len(
        model.coefficients
    ) == len(
        M16D_FEATURES
    )


def test_zero_correction_preserves_market_lambda():
    sample = rows()

    scaler = StandardScaler()

    scaler.fit(
        feature_matrix(
            sample
        )
    )

    model = GoalDistributionM16D(
        scaler=scaler,
        coefficients=np.zeros(
            len(
                M16D_FEATURES
            )
        ),
        intercept=0.0,
    )

    actual = (
        model.predict_lambda(
            sample
        )
    )

    expected = np.asarray(
        [
            row[
                "market_lambda"
            ]
            for row in sample
        ],
        dtype=float,
    )

    assert np.allclose(
        actual,
        expected,
        atol=1e-12,
        rtol=0.0,
    )


def test_side_coherence():
    sample = rows()

    model = (
        fit_goal_distribution_m16d(
            sample
        )
    )

    for line in TARGET_LINES:
        over = model.predict_over(
            sample,
            line,
        )

        under = model.predict_under(
            sample,
            line,
        )

        assert np.allclose(
            over + under,
            1.0,
            atol=1e-15,
            rtol=0.0,
        )


def test_cross_line_monotonicity():
    sample = rows()

    model = (
        fit_goal_distribution_m16d(
            sample
        )
    )

    p15 = model.predict_over(
        sample,
        1.5,
    )

    p25 = model.predict_over(
        sample,
        2.5,
    )

    p35 = model.predict_over(
        sample,
        3.5,
    )

    assert np.all(
        p15 >= p25
    )

    assert np.all(
        p25 >= p35
    )
