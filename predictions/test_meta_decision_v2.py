from copy import deepcopy
from datetime import datetime, timedelta, timezone
import numpy as np
import pytest

from predictions.services.model_arena.meta_decision_v2 import (
    build_examples, experiment, fit_gate, split_examples, candidate_features,
)


def dataset(days=100):
    features, targets = [], []
    for i in range(days):
        kickoff = datetime(2025, 1, 1, tzinfo=timezone.utc) + timedelta(days=i)
        asof = kickoff - timedelta(hours=20)
        actual = ("H", "D", "A")[i % 3]
        ou = "OVER" if i % 2 else "UNDER"
        btts = "YES" if i % 2 else "NO"
        market_1x2 = {"H": .47, "D": .26, "A": .27}
        primary_1x2 = {"H": .49, "D": .26, "A": .25}
        market_ou = {"OVER": .55, "UNDER": .45}
        market_btts = {"YES": .51, "NO": .49}

        def model(p, src, **kw):
            return {"source": src, "probability": p, "state_asof": asof.isoformat(), **kw}

        def market(p):
            return {"available": True, "provider_count": 2,
                    "consensus": {"probability": p},
                    "providers": {"api_football": {
                        "available": True, "captured_at": asof.isoformat()}}}

        features.append({
            "match_id": i + 1, "kickoff": kickoff.isoformat(), "decision_asof": asof.isoformat(),
            "models": {
                "1X2": model(primary_1x2, "V091"),
                "OU25": model({"OVER": .59, "UNDER": .41}, "M16D",
                              joint_probability={"OVER": .57, "UNDER": .43}),
                "BTTS": model({"YES": .54, "NO": .46}, "M13U",
                              m2b_probability={"YES": .48, "NO": .52}),
            },
            "markets": {"1X2": market(market_1x2), "OU25": market(market_ou),
                        "BTTS": market(market_btts)},
            "feature_expansion": {
                "x1": {"m2b": {"H": .46, "D": .28, "A": .26},
                       "m3b": {"H": .42, "D": .29, "A": .29}},
                "ou25": {"m2b_over_25": .6}},
        })
        targets.append({
            "match_id": i + 1, "kickoff": kickoff.isoformat(), "actual_1x2": actual,
            "actual_ou25": ou, "actual_btts": btts,
        })
    return features, targets


def test_full_workflow_and_simplex():
    features, targets = dataset()
    report = experiment(features, targets)
    assert report["eligible_samples"] == 300
    for data in report["families"].values():
        assert data["decision"] in {"GATE", "REFERENCE"}
        for phase in ("validation", "test"):
            for field in ("reference", "gate"):
                assert np.isfinite(data[phase][field]["log_loss"])
        assert data["test"]["selected"]["n"] == data["counts"]["test"]


def test_label_changes_do_not_change_features_or_train_gate():
    f, t = dataset()
    first, _ = build_examples(f, t)
    other_t = deepcopy(t)
    for label in other_t:
        if label["match_id"] > 70:
            label["actual_1x2"] = "D" if label["actual_1x2"] == "H" else "H"
            label["actual_ou25"] = "OVER" if label["actual_ou25"] == "UNDER" else "UNDER"
            label["actual_btts"] = "YES" if label["actual_btts"] == "NO" else "NO"
    other, _ = build_examples(f, other_t)
    x, _ = split_examples(first)
    y, _ = split_examples(other)
    for family in ("1X2", "OU25", "BTTS"):
        a = fit_gate([e for e in x["TRAIN"] if e["family"] == family])
        b = fit_gate([e for e in y["TRAIN"] if e["family"] == family])
        np.testing.assert_array_equal(a.theta, b.theta)
    for a, b in zip(first, other):
        if a["family"] == "1X2":
            np.testing.assert_array_equal(
                candidate_features(a, "V091"), candidate_features(b, "V091"))


def test_future_odds_or_future_expert_rejected():
    f, t = dataset(2)
    future = deepcopy(f)
    future[0]["markets"]["1X2"]["providers"]["api_football"]["captured_at"] = future[0]["kickoff"]
    with pytest.raises(ValueError, match="Future odds"):
        build_examples(future, t)
    future = deepcopy(f)
    future[0]["models"]["OU25"]["state_asof"] = future[0]["kickoff"]
    with pytest.raises(ValueError, match="Future expert"):
        build_examples(future, t)


def test_absent_expert_or_missing_market_is_not_fabricated():
    f, t = dataset(3)
    f[0]["feature_expansion"]["x1"] = {}
    f[0]["markets"]["OU25"]["available"] = False
    rows, counters = build_examples(f, t)
    assert counters["single_expert_1X2"] == 1
    assert counters["no_market_OU25"] == 1
    assert len(rows) == 7


def test_incomplete_model_and_outcome_leakage_rejected():
    f, t = dataset(2)
    changed = deepcopy(f)
    changed[0]["models"]["1X2"]["probability"] = {"H": .5, "D": .5}
    rows, counts = build_examples(changed, t)
    assert counts["invalid_primary_1X2"] == 1
    assert len(rows) == 5
    no_kick = deepcopy(t)
    no_kick[0]["kickoff"] = (
        datetime.fromisoformat(no_kick[0]["kickoff"]) + timedelta(days=1)).isoformat()
    with pytest.raises(ValueError, match="Kickoff mismatch"):
        build_examples(f, no_kick)


def test_train_purges_and_determinism():
    f, t = dataset(100)
    examples, _ = build_examples(f, t)
    groups, boundary = split_examples(examples)
    val = datetime.fromisoformat(boundary["validation_start"])
    assert all(x["kickoff"] < val - timedelta(hours=48) for x in groups["TRAIN"])
    assert experiment(f, t) == experiment(list(reversed(f)), list(reversed(t)))


def test_insufficient_is_not_false_success():
    f, t = dataset(15)
    report = experiment(f, t)
    assert all(data["decision"] == "INSUFFICIENT_CAUSAL_DATA"
               for data in report["families"].values())

def test_no_odds_1x2_explicitly_uses_v091_not_fictitious_market():
    features, targets = dataset(100)
    for feature in features:
        feature["markets"]["1X2"] = {"available": False, "providers": {}}
    examples, _ = build_examples(features, targets)
    x1 = [example for example in examples if example["family"] == "1X2"]
    assert len(x1) == 100
    assert all(example["reference_kind"] == "V091_REFERENCE_NO_ODDS" for example in x1)
    assert all("V091" not in example["experts"] for example in x1)
    report = experiment(features, targets)
    assert report["families"]["1X2"]["decision"] == "INSUFFICIENT_CAUSAL_DATA"
    assert report["families"]["1X2_V091_NO_ODDS"]["counts"]["train"] > 0
    assert report["families"]["1X2_V091_NO_ODDS"]["reference_kind"] == "V091_REFERENCE_NO_ODDS"


def test_known_vector_shapes_are_accepted_without_inventing_sides():
    from predictions.services.model_arena.meta_decision_v2 import vector
    np.testing.assert_allclose(vector([.50, .25, .25], ("H", "D", "A")), [.50, .25, .25])
    np.testing.assert_allclose(
        vector({"probabilities": {"HOME": .50, "DRAW": .25, "AWAY": .25}}, ("H", "D", "A")),
        [.50, .25, .25],
    )
    assert vector({"H": .50, "D": .50}, ("H", "D", "A")) is None


def test_sparse_calendar_preserves_label_embargo_and_drops_test_claim():
    features, targets = dataset(100)
    origin = datetime(2025, 1, 1, tzinfo=timezone.utc)
    for index, feature in enumerate(features):
        kickoff = origin + timedelta(hours=index % 3 if index < 65 else 200 + index % 3)
        feature["kickoff"] = kickoff.isoformat()
        feature["decision_asof"] = (kickoff - timedelta(hours=20)).isoformat()
        for model in feature["models"].values():
            model["state_asof"] = feature["decision_asof"]
        for market in feature["markets"].values():
            market["providers"]["api_football"]["captured_at"] = feature["decision_asof"]
        targets[index]["kickoff"] = feature["kickoff"]
    result = experiment(features, targets)
    for entry in result["families"].values():
        assert entry["decision"] == "DEVELOPMENT_ONLY_NO_TEST"
        assert "test" not in entry
        assert entry["counts"]["train"] >= 40
        assert entry["counts"]["validation"] >= 15
