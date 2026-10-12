import numpy as np
import pytest
from sklearn.preprocessing import StandardScaler

from predictions.services.model_arena.coherent_totals_m16 import (
    M16G_FEATURES,
    CoherentTotalsError,
    CoherentTotalsModel,
    coherent_market_pair,
    feature_matrix,
    fit_coherent_totals,
    predict_pair,
    select_over_rows,
)


def row(
    *,
    match_id,
    outcome,
    hit,
    market_probability,
    m2b_probability,
    lh,
    la,
    bookmaker_count=8,
    line=2.5,
):
    return {
        "match_id": match_id,
        "line": line,
        "outcome": outcome,
        "hit": hit,
        "market_probability": market_probability,
        "m2b_total_probability": m2b_probability,
        "m2b_lambda_home": lh,
        "m2b_lambda_away": la,
        "bookmaker_count": bookmaker_count,
    }


def synthetic_rows():
    data = []

    specs = [
        (1, 0.40, 0.44, 1.00, 0.90, 0),
        (2, 0.43, 0.46, 1.10, 0.95, 0),
        (3, 0.46, 0.48, 1.20, 1.00, 0),
        (4, 0.49, 0.51, 1.25, 1.10, 1),
        (5, 0.52, 0.54, 1.35, 1.15, 1),
        (6, 0.55, 0.58, 1.40, 1.20, 1),
        (7, 0.58, 0.61, 1.50, 1.25, 1),
        (8, 0.61, 0.64, 1.60, 1.30, 1),
    ]

    for (
        match_id,
        market_p,
        m2b_p,
        lh,
        la,
        over_hit,
    ) in specs:
        data.append(
            row(
                match_id=match_id,
                outcome="OVER",
                hit=over_hit,
                market_probability=market_p,
                m2b_probability=m2b_p,
                lh=lh,
                la=la,
            )
        )

        data.append(
            row(
                match_id=match_id,
                outcome="UNDER",
                hit=1 - over_hit,
                market_probability=1.0 - market_p,
                m2b_probability=1.0 - m2b_p,
                lh=lh,
                la=la,
            )
        )

    return data


def zero_correction_model(over_rows):
    scaler = StandardScaler()
    scaler.fit(
        feature_matrix(over_rows)
    )

    return CoherentTotalsModel(
        scaler=scaler,
        coefficients=np.zeros(
            len(M16G_FEATURES),
            dtype=float,
        ),
        intercept=0.0,
        line=2.5,
    )


def test_features_are_side_neutral():
    assert "outcome_over" not in M16G_FEATURES
    assert "outcome_under" not in M16G_FEATURES


def test_select_over_rows_discards_under():
    rows = synthetic_rows()

    selected = select_over_rows(
        rows,
        line=2.5,
    )

    assert len(selected) == 8
    assert {
        r["outcome"]
        for r in selected
    } == {"OVER"}


def test_market_pair_is_exactly_coherent():
    p_over, p_under = coherent_market_pair(
        2.10,
        1.80,
    )

    assert (
        p_over + p_under
    ) == pytest.approx(
        1.0,
        abs=1e-15,
    )


def test_zero_correction_reproduces_market_over():
    over_rows = select_over_rows(
        synthetic_rows(),
        line=2.5,
    )

    model = zero_correction_model(
        over_rows
    )

    sample = over_rows[0]

    p = model.predict_over(
        [sample]
    )[0]

    assert p == pytest.approx(
        sample["market_probability"],
        abs=1e-12,
    )


def test_under_is_exact_complement():
    over_rows = select_over_rows(
        synthetic_rows(),
        line=2.5,
    )

    model = zero_correction_model(
        over_rows
    )

    p_over = model.predict_over(
        over_rows
    )

    p_under = model.predict_under(
        over_rows
    )

    assert np.allclose(
        p_over + p_under,
        1.0,
        atol=1e-15,
        rtol=0.0,
    )


def test_fit_coherent_model():
    model = fit_coherent_totals(
        synthetic_rows(),
        line=2.5,
    )

    assert model.optimizer_success
    assert model.line == 2.5
    assert len(
        model.coefficients
    ) == len(M16G_FEATURES)


def test_fitted_predictions_remain_coherent():
    rows = select_over_rows(
        synthetic_rows(),
        line=2.5,
    )

    model = fit_coherent_totals(
        synthetic_rows(),
        line=2.5,
    )

    p_over = model.predict_over(rows)
    p_under = model.predict_under(rows)

    assert np.allclose(
        p_over + p_under,
        1.0,
        atol=1e-15,
        rtol=0.0,
    )


def test_predict_pair_is_coherent():
    over_rows = select_over_rows(
        synthetic_rows(),
        line=2.5,
    )

    sample = dict(
        over_rows[0]
    )

    over_odds = 2.10
    under_odds = 1.80

    market_over, _ = coherent_market_pair(
        over_odds,
        under_odds,
    )

    sample["market_probability"] = (
        market_over
    )

    model = zero_correction_model(
        over_rows
    )

    result = predict_pair(
        model,
        sample,
        over_odds=over_odds,
        under_odds=under_odds,
    )

    assert (
        result["over"]["probability"]
        + result["under"]["probability"]
    ) == pytest.approx(
        1.0,
        abs=1e-15,
    )

    assert (
        result["over"]["market_probability"]
        + result["under"]["market_probability"]
    ) == pytest.approx(
        1.0,
        abs=1e-15,
    )


def test_predict_pair_ev_identity():
    over_rows = select_over_rows(
        synthetic_rows(),
        line=2.5,
    )

    sample = dict(
        over_rows[0]
    )

    over_odds = 2.10
    under_odds = 1.80

    market_over, _ = coherent_market_pair(
        over_odds,
        under_odds,
    )

    sample["market_probability"] = (
        market_over
    )

    model = zero_correction_model(
        over_rows
    )

    result = predict_pair(
        model,
        sample,
        over_odds=over_odds,
        under_odds=under_odds,
    )

    for side in ("over", "under"):
        item = result[side]

        assert item["predicted_ev"] == pytest.approx(
            item["probability"]
            * item["odds"]
            - 1.0
        )


def test_market_probability_mismatch_rejected():
    over_rows = select_over_rows(
        synthetic_rows(),
        line=2.5,
    )

    model = zero_correction_model(
        over_rows
    )

    sample = dict(
        over_rows[0]
    )

    sample["market_probability"] = 0.75

    with pytest.raises(
        CoherentTotalsError
    ):
        predict_pair(
            model,
            sample,
            over_odds=2.10,
            under_odds=1.80,
        )


def test_invalid_line_rejected():
    with pytest.raises(
        CoherentTotalsError
    ):
        select_over_rows(
            synthetic_rows(),
            line=2.25,
        )


def test_training_requires_both_classes():
    rows = [
        row(
            match_id=i,
            outcome="OVER",
            hit=1,
            market_probability=0.50,
            m2b_probability=0.55,
            lh=1.3,
            la=1.2,
        )
        for i in range(1, 5)
    ]

    with pytest.raises(
        CoherentTotalsError
    ):
        fit_coherent_totals(
            rows,
            line=2.5,
        )
