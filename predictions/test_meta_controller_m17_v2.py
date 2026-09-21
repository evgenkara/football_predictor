import hashlib
import json
from pathlib import Path

import numpy as np
import pytest
from scipy.special import expit

from predictions.services.model_arena.meta_controller_m17 import (
    assign_candidate_identities,
    sha256,
    verify_temporal_splits,
    write_gzip_jsonl,
)
from predictions.services.model_arena.meta_controller_m17_v2 import (
    ABSTENTION_THRESHOLDS,
    FORBIDDEN_MODEL_COLUMNS,
    RESIDUAL_FEATURES,
    abstention_diagnostics,
    disagreement_bucket,
    fit_residual_logit,
    load_phase1_dataset,
    market_logit,
    match_bootstrap,
    replacement_tables,
    run_phase2,
    score_residual,
)


def candidate(match_id, kickoff, split, family, outcome, hit, source, market, odds):
    source_rank = 1 if source >= 0.5 else 2
    market_rank = 1 if market >= 0.5 else 2
    return {
        "match_id": match_id, "kickoff": kickoff, "local_date": kickoff[:10], "split": split,
        "market_family": family, "outcome": outcome, "hit": int(hit),
        "source_model_probability": source, "market_probability": market,
        "probability_minus_market": source - market,
        "abs_probability_minus_market": abs(source - market),
        "bookmaker_odds": odds, "implied_probability": 1.0 / odds,
        "estimated_ev": source * odds - 1.0, "bookmaker_count": 4,
        "league_identity": "England:E0", "source_model_identity": "OOT_TEST",
        "source_timing_class": "HIST_MARKET_CLOSING_CAPTURE_TIME_UNAVAILABLE",
        "source_captured_at": None,
        "source_fit_end_exclusive": f"{int(kickoff[:4])}-01-01T00:00:00+00:00",
        "source_fit_rows": 100, "source_rank": source_rank, "market_rank": market_rank,
        "rank_gap": source_rank - market_rank, "top_outcome_agreement": int(source_rank == market_rank),
        "m17b_logit_probability": 0.7 * market + 0.3 * source,
        "m17c_hgb_probability": 0.8 * market + 0.2 * source,
    }


def dataset():
    rows = []
    match_id = 1
    for split, year, count in (("TRAIN", 2023, 60), ("VALIDATION", 2025, 30), ("ARCHIVE_HOLDOUT", 2026, 30)):
        for index in range(count):
            kickoff = f"{year}-04-{index % 20 + 1:02d}T12:00:00+00:00"
            first_hit = index % 2 == 0
            rows.append(candidate(match_id, kickoff, split, "1X2", "H", first_hit,
                                  0.62 if first_hit else 0.38, 0.57 if first_hit else 0.43, 1.75))
            rows.append(candidate(match_id, kickoff, split, "OU25", "OVER", not first_hit,
                                  0.60 if not first_hit else 0.40, 0.56 if not first_hit else 0.44, 1.85))
            match_id += 1
    assign_candidate_identities(rows)
    return rows


def phase1_root(tmp_path: Path) -> Path:
    root = tmp_path / "v1"
    root.mkdir()
    dataset_path = root / "meta_dataset.jsonl.gz"
    report_path = root / "report.json"
    write_gzip_jsonl(dataset_path, dataset())
    report_path.write_text("{}\n")
    manifest = {"artifacts": {
        dataset_path.name: {"bytes": dataset_path.stat().st_size, "sha256": sha256(dataset_path)},
        report_path.name: {"bytes": report_path.stat().st_size, "sha256": sha256(report_path)},
    }}
    (root / "manifest.json").write_text(json.dumps(manifest, sort_keys=True) + "\n")
    return root


def test_phase1_artifacts_untouched(tmp_path):
    root = phase1_root(tmp_path)
    before = {path.name: sha256(path) for path in root.iterdir()}
    run_phase2(root, tmp_path / "v2")
    after = {path.name: sha256(path) for path in root.iterdir()}
    assert before == after


def test_no_archive_rows_in_fit_and_probabilities_bounded():
    rows = dataset()
    model = fit_residual_logit(rows)
    assert model.fit_splits == ("TRAIN",)
    assert model.archive_holdout_fit_rows == 0
    score_residual(rows, model)
    assert all(0.0 <= row["m17r_logit_probability"] <= 1.0 for row in rows)


def test_same_kickoff_safety():
    checks = verify_temporal_splits(dataset())
    assert checks["same_kickoff_split_isolation"]


@pytest.mark.parametrize("value,expected", [
    (0.0, "0-2pp"), (0.019999, "0-2pp"), (0.02, "2-5pp"),
    (0.05, "5-10pp"), (0.10, "10-15pp"), (0.15, "15pp+"),
])
def test_disagreement_bucket_boundaries(value, expected):
    assert disagreement_bucket(value) == expected


def test_market_logit_reconstructs_market_probability():
    probabilities = np.asarray([0.01, 0.2, 0.5, 0.83, 0.99])
    np.testing.assert_allclose(expit(market_logit(probabilities)), probabilities, atol=1e-12)


def test_abstention_thresholds_are_fixed():
    assert ABSTENTION_THRESHOLDS == (0.55, 0.60, 0.625, 0.65, 0.675, 0.70, 0.725, 0.75)
    rows = dataset(); model = fit_residual_logit(rows); score_residual(rows, model)
    report = abstention_diagnostics(rows)
    assert len(report["VALIDATION"]["M17R_LOGIT"]) == len(ABSTENTION_THRESHOLDS)


def test_one_candidate_per_match_in_topk():
    from predictions.services.model_arena.meta_controller_m17 import daily_top_k
    rows = dataset(); model = fit_residual_logit(rows); score_residual(rows, model)
    picks = daily_top_k([row for row in rows if row["split"] == "VALIDATION"], "m17r_logit_probability", 10)
    assert len({(row["local_date"], row["match_id"]) for row in picks}) == len(picks)


def test_no_result_target_leakage():
    assert not (set(RESIDUAL_FEATURES) & FORBIDDEN_MODEL_COLUMNS)
    assert "hit" not in RESIDUAL_FEATURES


def test_market_replacement_identities_deterministic():
    rows = dataset(); model = fit_residual_logit(rows); score_residual(rows, model)
    first = replacement_tables(rows)
    second = replacement_tables(list(reversed(rows)))
    assert first == second


def test_match_level_bootstrap_deterministic():
    rows = [{"match_id": index, "value": float(index % 2)} for index in range(1, 21)]
    metric = lambda sample: float(np.mean([row["value"] for row in sample]))
    assert match_bootstrap(rows, metric, iterations=50, seed=7) == match_bootstrap(rows, metric, iterations=50, seed=7)


def test_repeated_full_run_identical_hashes(tmp_path):
    root = phase1_root(tmp_path)
    run_phase2(root, tmp_path / "first")
    run_phase2(root, tmp_path / "second")
    first = json.loads((tmp_path / "first" / "manifest.json").read_text())
    second = json.loads((tmp_path / "second" / "manifest.json").read_text())
    assert first["artifacts"] == second["artifacts"]
    assert sha256(tmp_path / "first" / "report.json") == sha256(tmp_path / "second" / "report.json")
    assert sha256(tmp_path / "first" / "m17_v2_scored_dataset.jsonl.gz") == sha256(tmp_path / "second" / "m17_v2_scored_dataset.jsonl.gz")


def test_phase1_loader_rejects_changed_hash(tmp_path):
    root = phase1_root(tmp_path)
    with (root / "report.json").open("a") as stream:
        stream.write("changed")
    with pytest.raises(ValueError, match="reconciliation"):
        load_phase1_dataset(root)
