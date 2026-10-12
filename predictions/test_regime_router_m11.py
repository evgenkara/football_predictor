"""M11 softmax router, OOF chronology, persistence and hash checks."""

import gzip
import json
import joblib
import numpy as np
import pytest
import shutil
from datetime import datetime, timezone
from pathlib import Path

from django.core.management.base import CommandError
from sklearn.preprocessing import StandardScaler

from predictions.management.commands.run_magicscore_candidate_scorer_m7 import load_close_rows
from predictions.management.commands.run_magicscore_market_residual_m10 import time_split
from predictions.management.commands.run_magicscore_regime_router_m11 import (
    CUTOFF, fold_partition, load_experts_verified,
)
from predictions.services.model_arena.market_residual_m10 import top_one
from predictions.services.model_arena.regime_router_m11 import (
    FEATURE_NAMES, DynamicRouter, StaticMixture, expert_matrix, feature_vector,
    mixture_probability, softmax_weights,
)


SOURCE = Path("artifacts/model_arena/candidate_outcome_v2_backtest/candidate_outcome_v2_backtest.jsonl.gz")
M7_ROOT = Path("artifacts/model_arena/candidate_scorer_m7_v1")
M10_ROOT = Path("artifacts/model_arena/market_residual_m10_v1")
M11_ROOT = Path("artifacts/model_arena/regime_router_m11_v1")


@pytest.fixture(scope="module")
def rich_row():
    return next(row for row in load_close_rows(SOURCE) if row["rich_available"] is True)


def test_softmax_positive_sum_and_zero_gate_equal_weights():
    weights = softmax_weights(np.asarray([0.0, -2.0]), np.asarray([0.0, 3.0]))
    assert np.all(weights >= 0)
    np.testing.assert_allclose(weights.sum(axis=1), 1.0, atol=1e-15)
    np.testing.assert_allclose(weights[0], [1 / 3] * 3)


def test_dynamic_probability_within_expert_envelope():
    experts = np.asarray([[.2, .6, .8], [.8, .3, .4]])
    weights = softmax_weights(np.asarray([.5, -1.0]), np.asarray([-2.0, 1.0]))
    probabilities = mixture_probability(experts, weights)
    assert np.all(probabilities >= np.min(experts, axis=1))
    assert np.all(probabilities <= np.max(experts, axis=1))


def test_fixed_feature_width_and_order(rich_row):
    vector = feature_vector(rich_row, .55, .60)
    assert len(vector) == len(FEATURE_NAMES) == 29
    assert vector[FEATURE_NAMES.index("m10r_m7r_gap")] == pytest.approx(.05)
    assert vector[FEATURE_NAMES.index("hours_to_kickoff")] == rich_row["hours_to_kickoff"]
    np.testing.assert_array_equal(vector, feature_vector(dict(reversed(list(rich_row.items()))), .55, .60))


def test_static_mixture_deterministic():
    weights = softmax_weights(np.asarray([.2]), np.asarray([-.3]))[0]
    model = StaticMixture(np.asarray([.2, -.3]), weights, {"success": True})
    experts = np.asarray([[.2, .4, .6], [.7, .6, .5]])
    np.testing.assert_array_equal(model.predict(experts), model.predict(experts))
    np.testing.assert_allclose(model.predict(experts), experts @ weights)


def test_top_one_tie_break():
    rows = [dict(match_id=1, outcome_key=key, kickoff="2026-09-15T12:00:00+00:00",
                 odds=2.0, dynamic_probability=.5) for key in ("A", "D", "H")]
    assert top_one(rows, "dynamic_probability")[0]["outcome_key"] == "H"
    rows[1]["dynamic_probability"] = .6
    rows[1]["odds"] = 5 / 3
    assert top_one(rows, "dynamic_probability")[0]["outcome_key"] == "D"


def test_fold_partition_no_prediction_in_expert_fit():
    start, end = (datetime(2026, 9, day, tzinfo=timezone.utc) for day in (7, 9))
    rows = [dict(match_id=1, kickoff="2026-09-06T23:59:59+00:00"),
            dict(match_id=2, kickoff="2026-09-07T00:00:00+00:00"),
            dict(match_id=3, kickoff="2026-09-09T00:00:00+00:00")]
    fit, predict = fold_partition(rows, start, end)
    assert [row["match_id"] for row in fit] == [1]
    assert [row["match_id"] for row in predict] == [2]
    with pytest.raises(CommandError, match="overlap"):
        fold_partition([rows[0], {**rows[1], "match_id": 1}], start, end)


def test_train_validation_match_split_no_overlap():
    rows = [dict(match_id=1, kickoff="2026-09-14T23:59:59+00:00"),
            dict(match_id=2, kickoff="2026-09-15T00:00:00+00:00")]
    train, valid = time_split(rows, CUTOFF)
    assert {row["match_id"] for row in train}.isdisjoint(row["match_id"] for row in valid)


def test_dynamic_serialization_reproduces_weights_and_probabilities(tmp_path, rich_row):
    vector = feature_vector(rich_row, .55, .60)
    scaler = StandardScaler().fit(np.stack((vector, vector + .01)))
    weights = softmax_weights(np.asarray([.2]), np.asarray([-.3]))[0]
    model = DynamicRouter(scaler, FEATURE_NAMES, .2, -.3,
                          np.full(len(FEATURE_NAMES), .01), np.full(len(FEATURE_NAMES), -.02),
                          np.asarray([.2, -.3]), weights, {"success": True})
    experts = expert_matrix([rich_row], [.55], [.60])
    expected_p, expected_w = model.predict([rich_row], experts)
    path = tmp_path / "router.joblib"
    joblib.dump(model, path)
    actual_p, actual_w = joblib.load(path).predict([rich_row], experts)
    np.testing.assert_array_equal(actual_p, expected_p)
    np.testing.assert_array_equal(actual_w, expected_w)


def test_source_and_model_hash_guards(tmp_path):
    load_experts_verified(SOURCE, M7_ROOT, M10_ROOT)
    wrong_source = tmp_path / "source.gz"
    wrong_source.write_bytes(b"wrong")
    with pytest.raises(CommandError, match="source hash"):
        load_experts_verified(wrong_source, M7_ROOT, M10_ROOT)
    bad_model_root = tmp_path / "m10"
    bad_model_root.mkdir()
    shutil.copy(M10_ROOT / "manifest.json", bad_model_root)
    shutil.copy(M10_ROOT / "m10r_model.joblib", bad_model_root)
    with (bad_model_root / "m10r_model.joblib").open("ab") as stream:
        stream.write(b"changed")
    with pytest.raises(CommandError, match="model hash"):
        load_experts_verified(SOURCE, M7_ROOT, bad_model_root)


def test_oof_ledger_never_uses_its_expert_training_window():
    manifest = json.loads((M11_ROOT / "manifest.json").read_text())
    with gzip.open(M11_ROOT / "m11_oof_training_predictions.jsonl.gz", "rt") as stream:
        oof = [json.loads(line) for line in stream]
    source = [row for row in load_close_rows(SOURCE) if row["rich_available"] is True]
    assert len(oof) == 846
    assert len({(row["match_id"], row["outcome"]) for row in oof}) == len(oof)
    validation_ids = {row["match_id"] for row in source if row["kickoff"] >= CUTOFF.isoformat()}
    assert not validation_ids & {row["match_id"] for row in oof}
    for fold in manifest["oof_folds"]:
        rows = [row for row in oof if row["fold"] == fold["fold"]]
        fit_ids = {row["match_id"] for row in source
                   if row["kickoff"] < fold["expert_train_until_exclusive"]}
        assert not fit_ids & {row["match_id"] for row in rows}
        assert all(fold["predict_from"] <= row["kickoff"] < fold["predict_until_exclusive"]
                   for row in rows)
        assert len(rows) == fold["predict_n"]
