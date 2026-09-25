import numpy as np
import pytest
from sklearn.preprocessing import (
    StandardScaler,
)

from predictions.services.model_arena.coherent_totals_m16 import (
    M16G_FEATURES,
    CoherentTotalsError,
)

from predictions.services.model_arena.coherent_totals_m16_xg import (
    MIN_XG_HISTORY,
    M16X_FEATURES,
    XG_FEATURES,
    CoherentTotalsXgModel,
    feature_matrix,
    feature_vector,
    fit_coherent_totals_xg,
)


def make_row(
    i,
    *,
    hit=None,
):
    if hit is None:
        hit = int(
            i >= 8
        )

    return {
        "match_id": i,
        "line": 2.5,
        "outcome": "OVER",
        "hit": hit,

        "market_probability": (
            0.39
            + 0.015 * i
        ),

        "m2b_total_probability": (
            0.41
            + 0.014 * i
        ),

        "m2b_lambda_home": (
            0.9
            + 0.03 * i
        ),

        "m2b_lambda_away": (
            0.8
            + 0.02 * i
        ),

        "bookmaker_count": 8,

        "xg_home_for3": (
            1.0
            + 0.05 * i
        ),

        "xg_home_against3": (
            1.3
            - 0.01 * i
        ),

        "xg_home_for5": (
            1.1
            + 0.04 * i
        ),

        "xg_home_against5": (
            1.25
            - 0.008 * i
        ),

        "xg_away_for3": (
            0.8
            + 0.035 * i
        ),

        "xg_away_against3": (
            1.4
            - 0.012 * i
        ),

        "xg_away_for5": (
            0.9
            + 0.03 * i
        ),

        "xg_away_against5": (
            1.35
            - 0.009 * i
        ),

        "xg_home_recency_log1p": (
            np.log1p(
                3.0 + i % 4
            )
        ),

        "xg_away_recency_log1p": (
            np.log1p(
                2.0 + i % 5
            )
        ),
    }


def rows():
    return [
        make_row(i)
        for i in range(
            1,
            17,
        )
    ]


def test_contract():
    assert MIN_XG_HISTORY == 5

    assert len(
        XG_FEATURES
    ) == 10

    assert len(
        M16X_FEATURES
    ) == (
        len(M16G_FEATURES)
        + 10
    )


def test_feature_vector_width():
    result = feature_vector(
        rows()[0]
    )

    assert result.shape == (
        len(
            M16X_FEATURES
        ),
    )


def test_missing_xg_rejected():
    sample = rows()[0]

    sample.pop(
        "xg_home_for5"
    )

    with pytest.raises(
        CoherentTotalsError
    ):
        feature_vector(
            sample
        )


def test_nonfinite_xg_rejected():
    sample = rows()[0]

    sample[
        "xg_away_for3"
    ] = float("nan")

    with pytest.raises(
        CoherentTotalsError
    ):
        feature_vector(
            sample
        )


def test_fit():
    model = (
        fit_coherent_totals_xg(
            rows(),
            line=2.5,
        )
    )

    assert (
        model.optimizer_success
    )

    assert len(
        model.coefficients
    ) == len(
        M16X_FEATURES
    )


def test_exact_coherence():
    sample = rows()

    model = (
        fit_coherent_totals_xg(
            sample,
            line=2.5,
        )
    )

    over = model.predict_over(
        sample
    )

    under = model.predict_under(
        sample
    )

    assert np.allclose(
        over + under,
        1.0,
        atol=1e-15,
        rtol=0.0,
    )


def test_zero_correction_equals_market():
    sample = rows()

    scaler = StandardScaler()

    scaler.fit(
        feature_matrix(
            sample
        )
    )

    model = (
        CoherentTotalsXgModel(
            scaler=scaler,
            coefficients=np.zeros(
                len(
                    M16X_FEATURES
                )
            ),
            intercept=0.0,
            line=2.5,
        )
    )

    actual = model.predict_over(
        sample
    )

    expected = np.asarray(
        [
            row[
                "market_probability"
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


def test_input_not_mutated():
    sample = rows()

    before = [
        dict(row)
        for row in sample
    ]

    fit_coherent_totals_xg(
        sample,
        line=2.5,
    )

    assert sample == before
