"""One focused verification suite for historical coherent trust gating."""
import copy
import json

import numpy as np
import pytest

from predictions.services.model_arena.meta_decision_v1 import (
    FAMILIES, benchmark, build_groups, fit_gate, run_experiment,
)


def sample_rows():
    rows = []
    for split, year, count in (("TRAIN", 2023, 180), ("VALIDATION", 2025, 70),
                               ("ARCHIVE_HOLDOUT", 2026, 70)):
        for i in range(count):
            match_id = year * 1000 + i
            for family, labels in FAMILIES.items():
                rng = np.random.default_rng(match_id + (0 if family == "1X2" else 100000))
                actual = i % len(labels)
                market = rng.dirichlet(np.full(len(labels), 3.0))
                # Source is superior on agreement-rich examples, inferior otherwise.
                source = 0.45 * market + 0.55 * (np.eye(len(labels))[actual] if i % 3 else np.eye(len(labels))[(actual + 1) % len(labels)])
                for n, label in enumerate(labels):
                    rows.append({
                        "match_id": match_id, "kickoff": f"{year}-04-05T12:00:00+00:00",
                        "split": split, "market_family": family, "outcome": label,
                        "market_probability": float(market[n]), "source_model_probability": float(source[n]),
                        "hit": int(n == actual), "bookmaker_count": 5,
                        "source_model_identity": "OOT_SYNTHETIC",
                    })
    return rows


def test_prediction_simplex_and_deterministic_train():
    groups = build_groups(sample_rows())
    for family in FAMILIES:
        gate1 = fit_gate(groups, family)
        gate2 = fit_gate(groups, family)
        np.testing.assert_allclose(gate1.weights, gate2.weights, rtol=0, atol=1e-12)
        cohort = [g for g in groups if g["family"] == family]
        predictions = gate1.predict(cohort)
        assert all(np.isclose(p.sum(), 1) and np.all(p > 0) for p in predictions)
        weights = gate1.mixing_weights(cohort)
        assert np.all((0 <= weights) & (weights <= 1))


def test_later_outcomes_cannot_change_fitted_gate():
    rows = sample_rows()
    original = build_groups(rows)
    changed = copy.deepcopy(rows)
    for row in changed:
        if row["split"] != "TRAIN":
            row["hit"] = 1 - row["hit"] if row["market_family"] == "OU25" else row["hit"]
    # For 1X2 swap target labels within each group without changing features.
    for row in changed:
        if row["split"] != "TRAIN" and row["market_family"] == "1X2":
            row["hit"] = {"H": "D", "D": "A", "A": "H"}[row["outcome"]] == "H"
    revised = build_groups(changed)
    for family in FAMILIES:
        np.testing.assert_array_equal(fit_gate(original, family).weights,
                                      fit_gate(revised, family).weights)


def test_label_not_part_of_pre_match_features():
    group = build_groups(sample_rows())
    group2 = copy.deepcopy(group)
    for item in group2:
        item["actual"] = (item["actual"] + 1) % len(FAMILIES[item["family"]])
    for x, y in zip(group, group2):
        np.testing.assert_array_equal(x["features"], y["features"])


def test_reject_incomplete_duplicates_and_noncausal_probabilities():
    rows = sample_rows()
    with pytest.raises(ValueError, match="Duplicate"):
        build_groups(rows + [rows[0]])
    with pytest.raises(ValueError, match="Incomplete"):
        build_groups(rows[1:])
    bad = copy.deepcopy(rows)
    bad[0]["market_probability"] = 1.5
    with pytest.raises(ValueError, match="simplex"):
        build_groups(bad)


def test_validation_only_policy_and_report_json():
    groups = build_groups(sample_rows())
    gates = {family: fit_gate(groups, family) for family in FAMILIES}
    report = benchmark(groups, gates)
    assert set(report["selection_policy"]) == set(FAMILIES)
    assert all(v in {"GATED", "MARKET"} for v in report["selection_policy"].values())
    json.dumps(report, allow_nan=False)
    changed = copy.deepcopy(groups)
    for item in changed:
        if item["split"] == "ARCHIVE_HOLDOUT":
            item["actual"] = (item["actual"] + 1) % len(FAMILIES[item["family"]])
    assert benchmark(changed, gates)["selection_policy"] == report["selection_policy"]


def test_full_replay_is_deterministic():
    rows = sample_rows()
    assert run_experiment(rows) == run_experiment(list(reversed(rows)))
