import numpy as np
import pytest
from sklearn.preprocessing import StandardScaler

from predictions.services.model_arena.coherent_totals_m16 import (
    M16G_FEATURES,
    CoherentTotalsError,
)

from predictions.services.model_arena.coherent_totals_m16_compact import (
    COMPACT_RICH_FEATURES,
    M16G_COMPACT_FEATURES,
    CoherentTotalsCompactModel,
    feature_matrix,
    feature_vector,
    fit_coherent_totals_compact,
)

from predictions.services.model_arena.coherent_totals_m16_rich import (
    RICH_FEATURE_NAMES,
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
        "rich_features": [
            float(
                j
                + 0.1 * i
            )
            for j in range(
                len(
                    RICH_FEATURE_NAMES
                )
            )
        ],
    }


def rows():
    return [
        make_row(i)
        for i in range(
            1,
            17,
        )
    ]


def test_predeclared_compact_schema():
    assert len(
        COMPACT_RICH_FEATURES
    ) == 16

    assert len(
        M16G_COMPACT_FEATURES
    ) == (
        len(M16G_FEATURES)
        + 16
    )


def test_every_compact_feature_is_canonical():
    assert set(
        COMPACT_RICH_FEATURES
    ).issubset(
        set(
            RICH_FEATURE_NAMES
        )
    )


def test_feature_width():
    vector = feature_vector(
        rows()[0]
    )

    assert vector.shape == (
        len(
            M16G_COMPACT_FEATURES
        ),
    )


def test_missing_rich_rejected():
    sample = rows()[0]
    sample.pop(
        "rich_features"
    )

    with pytest.raises(
        CoherentTotalsError
    ):
        feature_vector(
            sample
        )


def test_bad_rich_width_rejected():
    sample = rows()[0]
    sample[
        "rich_features"
    ] = [1.0]

    with pytest.raises(
        CoherentTotalsError
    ):
        feature_vector(
            sample
        )


def test_fit():
    model = (
        fit_coherent_totals_compact(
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
        M16G_COMPACT_FEATURES
    )


def test_exact_coherence():
    sample = rows()

    model = (
        fit_coherent_totals_compact(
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
        CoherentTotalsCompactModel(
            scaler=scaler,
            coefficients=np.zeros(
                len(
                    M16G_COMPACT_FEATURES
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
        ]
    )

    assert np.allclose(
        actual,
        expected,
        atol=1e-12,
        rtol=0.0,
    )
