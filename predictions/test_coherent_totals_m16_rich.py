import numpy as np
import pytest
from sklearn.preprocessing import (
    StandardScaler,
)

from predictions.services.model_arena.coherent_totals_m16 import (
    M16G_FEATURES,
    CoherentTotalsError,
)

from predictions.services.model_arena.coherent_totals_m16_rich import (
    M16G_RICH_FEATURES,
    RICH_FEATURE_NAMES,
    CoherentTotalsRichModel,
    feature_matrix,
    feature_vector,
    fit_coherent_totals_rich,
)


def row(
    match_id,
    *,
    hit,
    market_probability,
    m2b_probability,
    rich=None,
):
    if rich is None:
        rich = [
            float(i + 1)
            for i in range(
                len(
                    RICH_FEATURE_NAMES
                )
            )
        ]

    return {
        "match_id": match_id,
        "line": 2.5,
        "outcome": "OVER",
        "hit": hit,
        "market_probability": (
            market_probability
        ),
        "m2b_total_probability": (
            m2b_probability
        ),
        "m2b_lambda_home": (
            1.0
            + match_id * 0.02
        ),
        "m2b_lambda_away": (
            0.9
            + match_id * 0.015
        ),
        "bookmaker_count": 8,
        "rich_features": rich,
    }


def synthetic():
    rows = []

    for i in range(
        1,
        17,
    ):
        market = (
            0.38
            + i * 0.015
        )

        m2b = (
            market
            + (
                0.025
                if i % 2
                else -0.015
            )
        )

        rich = [
            float(
                j
                + 0.1 * i
                + (
                    0.8
                    if (
                        i >= 8
                        and j % 7 == 0
                    )
                    else 0.0
                )
            )
            for j in range(
                len(
                    RICH_FEATURE_NAMES
                )
            )
        ]

        rows.append(
            row(
                i,
                hit=int(
                    i >= 8
                ),
                market_probability=market,
                m2b_probability=m2b,
                rich=rich,
            )
        )

    return rows


def test_feature_width():
    assert len(
        M16G_RICH_FEATURES
    ) == (
        len(M16G_FEATURES)
        + len(
            RICH_FEATURE_NAMES
        )
    )


def test_feature_vector_width():
    value = feature_vector(
        synthetic()[0]
    )

    assert value.shape == (
        len(
            M16G_RICH_FEATURES
        ),
    )


def test_missing_rich_rejected():
    sample = synthetic()[0]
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
    sample = synthetic()[0]

    sample[
        "rich_features"
    ] = [1.0, 2.0]

    with pytest.raises(
        CoherentTotalsError
    ):
        feature_vector(
            sample
        )


def test_nonfinite_rich_rejected():
    sample = synthetic()[0]

    sample[
        "rich_features"
    ][0] = float("nan")

    with pytest.raises(
        CoherentTotalsError
    ):
        feature_vector(
            sample
        )


def test_fit_rich_model():
    model = (
        fit_coherent_totals_rich(
            synthetic(),
            line=2.5,
        )
    )

    assert (
        model.optimizer_success
    )

    assert len(
        model.coefficients
    ) == len(
        M16G_RICH_FEATURES
    )


def test_probabilities_are_coherent():
    rows = synthetic()

    model = (
        fit_coherent_totals_rich(
            rows,
            line=2.5,
        )
    )

    over = model.predict_over(
        rows
    )

    under = model.predict_under(
        rows
    )

    assert np.allclose(
        over + under,
        1.0,
        atol=1e-15,
        rtol=0.0,
    )


def test_zero_correction_is_market():
    rows = synthetic()

    scaler = StandardScaler()

    scaler.fit(
        feature_matrix(
            rows
        )
    )

    model = (
        CoherentTotalsRichModel(
            scaler=scaler,
            coefficients=np.zeros(
                len(
                    M16G_RICH_FEATURES
                ),
                dtype=float,
            ),
            intercept=0.0,
            line=2.5,
        )
    )

    predicted = (
        model.predict_over(
            rows
        )
    )

    expected = np.asarray(
        [
            r[
                "market_probability"
            ]
            for r in rows
        ],
        dtype=float,
    )

    assert np.allclose(
        predicted,
        expected,
        atol=1e-12,
        rtol=0.0,
    )


def test_input_rows_not_mutated():
    rows = synthetic()

    before = [
        dict(
            r,
            rich_features=list(
                r[
                    "rich_features"
                ]
            ),
        )
        for r in rows
    ]

    fit_coherent_totals_rich(
        rows,
        line=2.5,
    )

    assert rows == before
