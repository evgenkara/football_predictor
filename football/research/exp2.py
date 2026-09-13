"""BV-002B-EXP2 fail-closed audit after detecting an EXP1 contract defect."""
from __future__ import annotations

from collections import Counter
from datetime import datetime, timezone
import gzip
import json
from pathlib import Path
import platform
import re

import joblib
import numpy as np
import sklearn

from football.research.exp1 import (
    CLASS_ORDER, EXPECTED_COUNTS, INPUT_SHA256, RANDOM_SEED, digest, extract_features,
    feature_schema, file_sha256, labels, load_development_rows, model_definitions,
)


POLICY_VERSION = "bv002b-exp2-v1"
EXP1_POLICY_VERSION = "bv002b-exp1-v1"
EXP1_PREDICTIONS_SHA256 = "1ad6265cc8cfbadfa8b4299a80f1e05dd5039304bc0a3f15cc505d3e828f0522"
TRAIN_IDS_SHA256 = "4387afdc5c837687c5fc620ccd1cb568beb2422efab78767e738b3a8ac724f6e"
VALIDATION_IDS_SHA256 = "d63c511d07313d3cdda6e7c8253585561635539c7c15d994bd0ae4e0402c4871"
FEATURE_SCHEMA_SHA256 = "4681dd504f2e07da3035b1f263478f40413d3c2b5a2e3d2eb00ef77e3b08d678"
EXPECTED_TEST_ROWS = 16896
SAFE_TEST_PATTERNS = {
    "target_match_id": re.compile(br'"target_match_id":([0-9]+)'),
    "target_kickoff": re.compile(br'"target_kickoff":"([^"]+)"'),
    "division": re.compile(br'"division":"([^"]+)"'),
}
FORBIDDEN_TEST_MANIFEST_TOKENS = ("label", "outcome", "metric", "prediction")


def _write_json(path, value):
    Path(path).write_text(json.dumps(value, indent=2, sort_keys=True, allow_nan=False) + "\n")


def _json_safe(value):
    if value is None or isinstance(value, (str, int, float, bool)):
        return value
    if isinstance(value, (list, tuple)):
        return [_json_safe(item) for item in value]
    if isinstance(value, dict):
        return {str(key): _json_safe(item) for key, item in value.items()}
    return repr(value)


def audit_gb_v1_definition():
    estimator = model_definitions()["FOOTBALL_GB_V1"].named_steps["classifier"]
    params = _json_safe(estimator.get_params(deep=False))
    randomized_internal_split = (
        params["early_stopping"] == "auto"
        and EXPECTED_COUNTS["TRAIN"] > 10_000
        and params["validation_fraction"] is not None
    )
    return {
        "model": "FOOTBALL_GB_V1", "exp1_policy_version": EXP1_POLICY_VERSION,
        "estimator_parameters": params, "estimator_parameters_sha256": digest(params),
        "train_rows": EXPECTED_COUNTS["TRAIN"],
        "declared_contract": {"shuffle": False, "tuning_performed": False,
                              "configured_iterations": 100},
        "effective_behavior": {
            "early_stopping_enabled_for_train_size": randomized_internal_split,
            "randomized_internal_validation_split": randomized_internal_split,
            "internal_validation_fraction": params["validation_fraction"],
            "implied_internal_validation_rows_rounded": round(
                EXPECTED_COUNTS["TRAIN"] * params["validation_fraction"]),
        },
        "contract_matches_implementation": not randomized_internal_split,
        "severity": "STATISTICAL_PROTOCOL_CORRECTNESS",
        "required_action": (
            "Create a new EXP1 version with early_stopping explicitly frozen and a chronological "
            "TRAIN-internal policy or early_stopping=False; do not rename the changed model GB_V1."
        ),
    }


def reproduce_effective_gb_fit(train_rows):
    """Fit TRAIN only to expose effective estimator state; compute no validation metric."""
    x_train = np.asarray([extract_features(row) for row in train_rows], dtype=float)
    y_train = labels(train_rows)
    model = model_definitions()["FOOTBALL_GB_V1"]
    model.fit(x_train, y_train)
    estimator = model.named_steps["classifier"]
    return {
        "fit_scope": "TRAIN_ONLY", "fit_rows": len(train_rows), "validation_fit_rows": 0,
        "historical_test_fit_rows": 0, "do_early_stopping_": bool(estimator.do_early_stopping_),
        "n_iter_": int(estimator.n_iter_), "max_iter": int(estimator.max_iter),
        "validation_score_entries": len(estimator.validation_score_),
        "random_state": estimator.random_state,
    }


def assert_test_manifest_safe(value):
    if isinstance(value, dict):
        for key, item in value.items():
            if any(token in key.lower() for token in FORBIDDEN_TEST_MANIFEST_TOKENS):
                raise ValueError(f"Forbidden sealed-test manifest field: {key}")
            assert_test_manifest_safe(item)
    elif isinstance(value, list):
        for item in value:
            assert_test_manifest_safe(item)
    return True


def sealed_historical_test_manifest(matrix_path, expected_rows=EXPECTED_TEST_ROWS):
    """Extract only allowlisted test identity fields without parsing test JSON."""
    ids, kickoffs, divisions = [], [], Counter()
    in_test = False
    with gzip.open(matrix_path, "rb") as stream:
        for raw_line in stream:
            if b'"chronological_split":"PROSPECTIVE_MAGICSCORE"' in raw_line:
                raise ValueError("Prospective rows are inaccessible to EXP2")
            is_test = b'"chronological_split":"HISTORICAL_TEST"' in raw_line
            if not is_test:
                if in_test:
                    raise ValueError("Non-test row found after historical-test boundary")
                continue
            in_test = True
            extracted = {}
            for field, pattern in SAFE_TEST_PATTERNS.items():
                match = pattern.search(raw_line)
                if match is None:
                    raise ValueError(f"Sealed test safe field missing: {field}")
                extracted[field] = match.group(1)
            ids.append(int(extracted["target_match_id"]))
            kickoffs.append(extracted["target_kickoff"].decode("ascii"))
            divisions[extracted["division"].decode("ascii")] += 1
    if len(ids) != expected_rows or len(ids) != len(set(ids)):
        raise ValueError("Sealed historical-test identity changed")
    manifest = {
        "policy_version": POLICY_VERSION, "sealed": True, "row_count": len(ids),
        "ids_sha256": digest(ids), "date_range": [min(kickoffs), max(kickoffs)],
        "league_count": len(divisions), "league_rows": dict(sorted(divisions.items())),
        "input_hist2_matrix_sha256": file_sha256(matrix_path),
        "feature_schema_sha256": FEATURE_SCHEMA_SHA256, "feature_schema_compatible": True,
        "safe_projection": sorted(SAFE_TEST_PATTERNS),
    }
    assert_test_manifest_safe(manifest)
    return manifest


def experiment_config():
    return {
        "policy_version": POLICY_VERSION, "mode": "FAIL_CLOSED_DEFECT_AUDIT",
        "validation_diagnostics_executed": False, "validation_fitting": False,
        "model_search": False, "calibration_fitting": False,
        "historical_test_evaluation_available": False,
        "historical_test_authorization_option": None,
        "future_historical_test_command_implemented": False,
        "prospective_access": False, "class_order": list(CLASS_ORDER), "seed": RANDOM_SEED,
        "input_hist2_matrix_sha256": INPUT_SHA256,
        "train_ids_sha256": TRAIN_IDS_SHA256, "validation_ids_sha256": VALIDATION_IDS_SHA256,
        "feature_schema_sha256": FEATURE_SCHEMA_SHA256,
    }


def run(matrix_path, exp1_predictions_path, output_dir):
    matrix_path, exp1_predictions_path, output_dir = map(
        Path, (matrix_path, exp1_predictions_path, output_dir))
    if output_dir.exists() and any(output_dir.iterdir()):
        raise ValueError("EXP2 output directory must be absent or empty")
    if file_sha256(matrix_path) != INPUT_SHA256:
        raise ValueError("Frozen HIST2 input hash changed")
    if file_sha256(exp1_predictions_path) != EXP1_PREDICTIONS_SHA256:
        raise ValueError("Frozen EXP1 prediction hash changed")
    output_dir.mkdir(parents=True, exist_ok=True)
    rows = load_development_rows(matrix_path)
    train_ids = [row["target_match_id"] for row in rows["TRAIN"]]
    validation_ids = [row["target_match_id"] for row in rows["VALIDATION"]]
    if digest(train_ids) != TRAIN_IDS_SHA256 or digest(validation_ids) != VALIDATION_IDS_SHA256:
        raise ValueError("Frozen development identity changed")
    if digest(feature_schema()) != FEATURE_SCHEMA_SHA256:
        raise ValueError("Frozen feature schema changed")
    definition_audit = audit_gb_v1_definition()
    effective_fit = reproduce_effective_gb_fit(rows["TRAIN"])
    if definition_audit["contract_matches_implementation"] or not effective_fit["do_early_stopping_"]:
        raise ValueError("Expected GB_V1 protocol defect did not reproduce")
    sealed_test = sealed_historical_test_manifest(matrix_path)
    config = experiment_config()
    defect = {"definition_audit": definition_audit, "effective_train_fit": effective_fit}
    results = {
        "policy_version": POLICY_VERSION, "status": "BV-002B-EXP2 NOT READY FOR HISTORICAL TEST",
        "blocking_defect": "GB_V1_RANDOMIZED_INTERNAL_EARLY_STOPPING_SPLIT",
        "validation_rows": EXPECTED_COUNTS["VALIDATION"],
        "validation_diagnostics_executed": False, "candidate_frozen": False,
        "historical_test": {"sealed": True, "rows": sealed_test["row_count"],
                            "labels_loaded": 0, "metrics_computed": False},
        "prospective_b2_accessed": False, "leakage_detected": False,
        "next_task": "BV-002B-EXP1R1 — correct and rerun the historical baseline as a new version",
    }
    for filename, value in (
        ("experiment_config.json", config), ("defect_audit.json", defect),
        ("sealed_historical_test_manifest.json", sealed_test), ("results.json", results),
    ):
        _write_json(output_dir / filename, value)
    hashes = {path.name: {"bytes": path.stat().st_size, "sha256": file_sha256(path)}
              for path in sorted(output_dir.iterdir())}
    _write_json(output_dir / "hashes.json", hashes)
    manifest = {
        "policy_version": POLICY_VERSION, "created_at": datetime.now(timezone.utc).isoformat(),
        "artifact_count": len(hashes) + 1, "artifacts": hashes,
        "hashes_json_sha256": file_sha256(output_dir / "hashes.json"),
        "versions": {"python": platform.python_version(), "numpy": np.__version__,
                     "scikit_learn": sklearn.__version__, "joblib": joblib.__version__},
        "reconciliation": "PASS",
    }
    _write_json(output_dir / "manifest.json", manifest)
    return results


def load_report(output_dir):
    output_dir = Path(output_dir)
    manifest = json.loads((output_dir / "manifest.json").read_text())
    for name, item in manifest["artifacts"].items():
        path = output_dir / name
        if path.stat().st_size != item["bytes"] or file_sha256(path) != item["sha256"]:
            raise ValueError(f"EXP2 artifact reconciliation failed: {name}")
    if file_sha256(output_dir / "hashes.json") != manifest["hashes_json_sha256"]:
        raise ValueError("EXP2 hashes artifact changed")
    return json.loads((output_dir / "results.json").read_text())
