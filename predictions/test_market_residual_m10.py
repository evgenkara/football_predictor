"""M10R offset, schema, split, selection and persistence checks."""

import joblib
import numpy as np
import pytest
from sklearn.preprocessing import StandardScaler

from predictions.management.commands.run_magicscore_market_residual_m10 import time_split
from predictions.services.model_arena.market_residual_m10 import (
    FEATURE_NAMES, MARKET_EPS, MarketResidualModel, feature_vector, fit_model,
    market_logit, sigmoid, top_one,
)


def candidate(match_id=1, outcome=0, odds=2.0, kickoff="2026-09-14T12:00:00+00:00"):
    return dict(match_id=match_id, outcome=outcome, outcome_key="HDA"[outcome],
                kickoff=kickoff, odds=odds, hit=outcome == 0,
                market_probability=.4, market_rank=1, is_market_favorite=True,
                m2b_probability=.39, m3b_probability=.42, m4_probability=.41,
                m5_probability=.44, m6_probability=.36, fp3_avg_probability=.406,
                rich_avg_probability=.4, all5_avg_probability=.404)


def zero_model(row):
    scaler = StandardScaler().fit(np.stack((feature_vector(row), feature_vector(row))))
    return MarketResidualModel(scaler, np.zeros(len(FEATURE_NAMES)), 0.0,
                               FEATURE_NAMES, MARKET_EPS, 1.0, {"success": True})


def test_sigmoid_market_logit_roundtrip():
    probabilities = np.asarray([.01, .2, .5, .87, .99])
    np.testing.assert_allclose(sigmoid(market_logit(probabilities)), probabilities, atol=1e-15)


def test_zero_correction_is_exact_market_offset():
    rows = [candidate(), candidate(2, 1)]
    rows[1]["market_probability"] = .72
    model = zero_model(rows[0])
    np.testing.assert_allclose(model.predict_proba(rows), [.4, .72], atol=1e-15)


def test_feature_vector_order_and_width():
    row = candidate()
    vector = feature_vector(row)
    assert len(vector) == len(FEATURE_NAMES) == 28
    assert vector[FEATURE_NAMES.index("odds")] == 2.0
    assert vector[FEATURE_NAMES.index("m2b_market_edge")] == pytest.approx(-.01)
    assert vector[FEATURE_NAMES.index("m5_m6_abs_gap")] == pytest.approx(.08)
    np.testing.assert_array_equal(vector, feature_vector(dict(reversed(list(row.items())))))


def test_top_one_stable_ev_probability_outcome_order():
    rows = [candidate(outcome=2), candidate(outcome=1), candidate(outcome=0)]
    for row in rows:
        row["m10r_probability"] = .5
    assert top_one(rows, "m10r_probability")[0]["outcome_key"] == "H"
    rows[1]["m10r_probability"] = .6
    rows[1]["odds"] = 5 / 3  # Same EV as .5 at odds 2; higher probability wins.
    assert top_one(rows, "m10r_probability")[0]["outcome_key"] == "D"


def test_time_split_no_match_overlap():
    train, valid = time_split([candidate(1), candidate(2, kickoff="2026-09-15T00:00:00+00:00")])
    assert {row["match_id"] for row in train} == {1}
    assert {row["match_id"] for row in valid} == {2}
    with pytest.raises(ValueError, match="both sides"):
        time_split([candidate(1), candidate(1, kickoff="2026-09-15T00:00:00+00:00")])


def test_model_serialization_reproduces_predictions(tmp_path):
    rows = [candidate(i + 1, i % 3, odds=1.5 + (i % 10) * .1)
            for i in range(60)]
    for i, row in enumerate(rows):
        row["market_probability"] = .3 + (i % 7) * .05
        row["m2b_probability"] += (i % 5) * .01
    model = fit_model(rows)
    assert model.optimizer["success"]
    expected = model.predict_proba(rows)
    path = tmp_path / "m10r.joblib"
    joblib.dump(model, path)
    actual = joblib.load(path).predict_proba(rows)
    np.testing.assert_array_equal(actual, expected)
