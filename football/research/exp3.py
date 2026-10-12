"""One-time authorized evaluation of the frozen BV-002B HISTORICAL_TEST."""
from __future__ import annotations

import csv
from datetime import datetime, timezone
import gzip
import io
import json
from pathlib import Path
import platform

import joblib
import numpy as np
import sklearn

from football.research.exp1 import (
    CLASS_ORDER, CONSENSUS_VERSION, INPUT_SHA256, WINDOWS, canonical_json,
    closing_probabilities, digest, extract_features, feature_schema, file_sha256,
    labels, load_development_rows, metrics, model_definitions,
)
from football.research.exp1r1 import (
    FEATURE_SCHEMA_SHA256, TRAIN_IDS_SHA256, VALIDATION_IDS_SHA256,
    gb_v2_definition, gb_v2_specification, logistic_signature,
)
from football.research.exp2 import sealed_historical_test_manifest
from football.research.exp2r1 import (
    FUTURE_TEST_MODELS, GB_V2_CONFIG_SHA256,
    GB_V2_PARAMETERS_SHA256, SEALED_TEST_IDS_SHA256, calibration_diagnostics,
    candidate_specification, class_diagnostics, future_test_protocol,
    league_diagnostics, verify_frozen_candidate, verify_sealed_manifest,
)


POLICY_VERSION = "bv002b-exp3-v1"
EXPECTED_COUNTS = {"TRAIN": 45861, "VALIDATION": 12118, "REFIT": 57979,
                   "HISTORICAL_TEST": 16896}
EXPECTED_PROTOCOL_SHA256 = "21e04604c1f8fbd22b56947d029f834330f99d5b8d43ee7f53f27b75ae845768"
EXPECTED_CANDIDATE_SHA256 = "02acf26fa03ff188e3561b5cf8ab1d609b918d4ee79c90c2e7103772011a0e05"
BASE_COMMIT = "543edd21e2ce6df7767ee5a2cbe908db1c7a632e"
TEST_SLICES = (
    ("2023_24", "2023-07-01", "2024-07-01"),
    ("2024_25", "2024-07-01", "2025-07-01"),
    ("2025_26", "2025-07-01", "2026-07-01"),
)
VALIDATION_METRICS = {
    "HISTORICAL_CLOSING_MARKET_BASELINE": {
        "log_loss": 1.0033785919840268, "brier_summed_class": 0.6004139424130546,
        "accuracy": 0.4999174781317049, "macro_ece": 0.010747464961474254},
    "FOOTBALL_LOGISTIC_V1": {
        "log_loss": 1.0356776172857884, "brier_summed_class": 0.6224840294563616,
        "accuracy": 0.4734279584089784, "macro_ece": 0.009453790422871462},
    "FOOTBALL_GB_V2": {
        "log_loss": 1.0329406115986706, "brier_summed_class": 0.6203900615461085,
        "accuracy": 0.4733454365406833, "macro_ece": 0.010325943870155297},
}


def _write_json(path, value):
    Path(path).write_text(json.dumps(value, indent=2, sort_keys=True, allow_nan=False) + "\n")


def preflight(matrix_path, candidate_path, protocol_path, sealed_manifest_path):
    """Verify every frozen identity without parsing a HISTORICAL_TEST label."""
    matrix_path, candidate_path, protocol_path, sealed_manifest_path = map(
        Path, (matrix_path, candidate_path, protocol_path, sealed_manifest_path))
    if file_sha256(matrix_path) != INPUT_SHA256:
        raise ValueError("Frozen HIST2 matrix hash changed")
    source_spec = verify_frozen_candidate(
        candidate_path.parent.parent / "exp1r1" / "gb_v2_estimator_spec.json")
    candidate = json.loads(candidate_path.read_text())
    if candidate != candidate_specification(source_spec):
        raise ValueError("Frozen candidate specification changed")
    if candidate.get("candidate_spec_sha256") != EXPECTED_CANDIDATE_SHA256:
        raise ValueError("Frozen candidate hash changed")
    if candidate["model_config_sha256"] != GB_V2_CONFIG_SHA256:
        raise ValueError("GB_V2 model configuration hash changed")
    if candidate["estimator_parameters_sha256"] != GB_V2_PARAMETERS_SHA256:
        raise ValueError("GB_V2 estimator parameters hash changed")
    if candidate["feature_schema_sha256"] != FEATURE_SCHEMA_SHA256:
        raise ValueError("Feature schema hash changed")
    protocol = json.loads(protocol_path.read_text())
    expected_protocol = future_test_protocol()
    if protocol != expected_protocol:
        raise ValueError("Frozen historical-test protocol changed")
    if protocol.get("test_protocol_sha256") != EXPECTED_PROTOCOL_SHA256:
        raise ValueError("Frozen historical-test protocol hash changed")
    if tuple(protocol["models"]) != FUTURE_TEST_MODELS:
        raise ValueError("Authorized model list changed")
    sealed = verify_sealed_manifest(sealed_manifest_path)
    current_identity = sealed_historical_test_manifest(matrix_path)
    if (current_identity["row_count"] != sealed["row_count"]
            or current_identity["ids_sha256"] != sealed["ids_sha256"]):
        raise ValueError("Current sealed test identity differs from frozen manifest")
    development = load_development_rows(matrix_path)
    train_ids = [row["target_match_id"] for row in development["TRAIN"]]
    validation_ids = [row["target_match_id"] for row in development["VALIDATION"]]
    counts = {"TRAIN": len(train_ids), "VALIDATION": len(validation_ids),
              "REFIT": len(train_ids) + len(validation_ids),
              "HISTORICAL_TEST": sealed["row_count"]}
    if counts != EXPECTED_COUNTS:
        raise ValueError(f"Frozen population counts changed: {counts}")
    if digest(train_ids) != TRAIN_IDS_SHA256 or digest(validation_ids) != VALIDATION_IDS_SHA256:
        raise ValueError("TRAIN or VALIDATION identity changed")
    if digest(feature_schema()) != FEATURE_SCHEMA_SHA256:
        raise ValueError("Implemented feature schema changed")
    return {
        "status": "PASS", "labels_loaded": 0, "authorization_required": True,
        "matrix_sha256": INPUT_SHA256, "counts": counts,
        "train_ids_sha256": TRAIN_IDS_SHA256, "validation_ids_sha256": VALIDATION_IDS_SHA256,
        "test_ids_sha256": sealed["ids_sha256"], "test_date_range": sealed["date_range"],
        "candidate_spec_sha256": candidate["candidate_spec_sha256"],
        "model_config_sha256": candidate["model_config_sha256"],
        "estimator_parameters_sha256": candidate["estimator_parameters_sha256"],
        "feature_schema_sha256": candidate["feature_schema_sha256"],
        "test_protocol_sha256": protocol["test_protocol_sha256"],
        "models": protocol["models"], "prospective_b2_referenced": False,
        "alternate_model_specifications": False,
    }, development, protocol


def _fit_refit_models(development):
    refit_rows = development["TRAIN"] + development["VALIDATION"]
    x = np.asarray([extract_features(row) for row in refit_rows], dtype=float)
    y = labels(refit_rows)
    logistic = model_definitions()["FOOTBALL_LOGISTIC_V1"]
    gb = gb_v2_definition()
    logistic.fit(x, y)
    gb.fit(x, y)
    gb_estimator = gb.named_steps["classifier"]
    if (gb_estimator.early_stopping is not False or gb_estimator.validation_fraction is not None
            or gb_estimator.do_early_stopping_ or gb_estimator.n_iter_ != 100
            or len(gb_estimator.validation_score_) != 0):
        raise ValueError("GB_V2 fixed-iteration refit contract failed")
    if (logistic.named_steps["imputer"].fit_sample_count_ != EXPECTED_COUNTS["REFIT"]
            or logistic.named_steps["scaler"].fit_sample_count_ != EXPECTED_COUNTS["REFIT"]
            or gb.named_steps["imputer"].fit_sample_count_ != EXPECTED_COUNTS["REFIT"]):
        raise ValueError("Preprocessing did not fit exactly TRAIN+VALIDATION")
    prior = np.bincount(y, minlength=3).astype(float) / len(y)
    metadata = {
        "fit_scope": ["TRAIN", "VALIDATION"], "fit_rows": len(y),
        "historical_test_fit_rows": 0, "class_order": list(CLASS_ORDER),
        "global_prior": prior.tolist(), "logistic_signature_sha256": digest(logistic_signature()),
        "gb_v2_specification": gb_v2_specification(),
        "gb_v2_effective": {"early_stopping": gb_estimator.early_stopping,
                            "validation_fraction": gb_estimator.validation_fraction,
                            "do_early_stopping_": bool(gb_estimator.do_early_stopping_),
                            "iterations": int(gb_estimator.n_iter_),
                            "validation_score_entries": len(gb_estimator.validation_score_)},
    }
    return {"FOOTBALL_LOGISTIC_V1": logistic, "FOOTBALL_GB_V2": gb}, prior, metadata


def _validate_test_row(row):
    if row.get("chronological_split") != "HISTORICAL_TEST":
        raise ValueError("Authorized loader accepts HISTORICAL_TEST only")
    if "UNIVERSE_A" not in row.get("research_universe", ()):
        raise ValueError("Test row is outside UNIVERSE_A")
    if row.get("historical_cohort_type") != "HIST_MARKET_CLOSING":
        raise ValueError("Unexpected historical cohort type")
    if row.get("source_market_timing_class") != "CLOSING":
        raise ValueError("Market baseline is not closing")
    if (row.get("target_statistics_exposed") or row.get("target_lineups_exposed")
            or row.get("target_injuries_exposed")):
        raise ValueError("Unsafe target data exposed")
    if row.get("label") not in CLASS_ORDER:
        raise ValueError("Invalid test label")
    if row["football_features"].get("feature_time_rule") != "prior_match.kickoff < target.kickoff":
        raise ValueError("Feature-time contract changed")
    target_time = datetime.fromisoformat(row["target_kickoff"].replace("Z", "+00:00"))
    for side in ("home", "away"):
        for window_name in WINDOWS:
            if window_name == "same_venue":
                window = row["football_features"][side]["last_5_same_venue"][
                    "HOME" if side == "home" else "AWAY"]
            else:
                window = row["football_features"][side][window_name]
            latest = window.get("latest_kickoff")
            if latest and datetime.fromisoformat(latest.replace("Z", "+00:00")) >= target_time:
                raise ValueError("Target-time or future feature event exposed")
            if row["target_match_id"] in window.get("match_ids", ()):
                raise ValueError("Target match exposed in features")
    market = row.get("market_consensus") or {}
    if market.get("version") != CONSENSUS_VERSION:
        raise ValueError("Closing consensus definition changed")


def open_historical_test_once(matrix_path, opening_timestamp):
    """The sole authorized label-reading function; each row is parsed once."""
    rows = []
    with gzip.open(matrix_path, "rb") as stream:
        for raw_line in stream:
            if b'"chronological_split":"PROSPECTIVE_MAGICSCORE"' in raw_line:
                raise ValueError("BV-002B2 prospective rows are inaccessible")
            if b'"chronological_split":"HISTORICAL_TEST"' not in raw_line:
                continue
            row = json.loads(raw_line)
            _validate_test_row(row)
            rows.append(row)
    ids = [row["target_match_id"] for row in rows]
    if (len(rows) != EXPECTED_COUNTS["HISTORICAL_TEST"] or len(ids) != len(set(ids))
            or digest(ids) != SEALED_TEST_IDS_SHA256):
        raise ValueError("Opened historical-test identity failed")
    return rows, {"opened_at": opening_timestamp, "label_read_passes": 1,
                  "rows": len(rows), "ids_sha256": digest(ids)}


def _write_predictions(path, rows, y, predictions):
    columns = ["target_match_id", "target_kickoff", "division", "actual"]
    columns += [f"{model}_{name}" for model in FUTURE_TEST_MODELS for name in CLASS_ORDER]
    with Path(path).open("wb") as raw:
        with gzip.GzipFile(fileobj=raw, mode="wb", filename="", mtime=0, compresslevel=6) as zipped:
            with io.TextIOWrapper(zipped, encoding="utf-8", newline="") as text:
                writer = csv.writer(text, lineterminator="\n")
                writer.writerow(columns)
                for index, row in enumerate(rows):
                    record = [row["target_match_id"], row["target_kickoff"], row["division"],
                              CLASS_ORDER[y[index]]]
                    for model in FUTURE_TEST_MODELS:
                        record.extend(format(float(value), ".17g") for value in predictions[model][index])
                    writer.writerow(record)


def _slice_diagnostics(rows, y, predictions):
    dates = np.asarray([row["target_kickoff"][:10] for row in rows])
    output, assigned = [], np.zeros(len(rows), dtype=bool)
    for name, start, end in TEST_SLICES:
        selected = (dates >= start) & (dates < end)
        assigned |= selected
        item = {"season": name, "start_inclusive": start, "end_exclusive": end,
                "n": int(selected.sum()),
                "outcome_distribution": {class_name: {
                    "count": int(np.sum(y[selected] == class_index)),
                    "rate": float(np.mean(y[selected] == class_index))}
                    for class_index, class_name in enumerate(CLASS_ORDER)}, "models": {}}
        for model in ("FOOTBALL_GB_V2", "FOOTBALL_LOGISTIC_V1",
                      "HISTORICAL_CLOSING_MARKET_BASELINE"):
            score = metrics(y[selected], predictions[model][selected])
            item["models"][model] = {
                "log_loss": score["log_loss"], "brier": score["brier_summed_class"],
                "accuracy": score["accuracy"], "macro_ece": score["calibration"]["macro_ece"]}
        output.append(item)
    if not assigned.all() or sum(item["n"] for item in output) != len(rows):
        raise ValueError("Historical-test season slices do not reconcile")
    return output


def _success_gates(all_metrics, preflight_evidence):
    gb, prior = all_metrics["FOOTBALL_GB_V2"], all_metrics["GLOBAL_CLASS_FREQUENCY"]
    logistic = all_metrics["FOOTBALL_LOGISTIC_V1"]
    gates = {
        "A_GB_BEATS_PRIOR_LOG_LOSS": gb["log_loss"] < prior["log_loss"],
        "B_GB_BEATS_PRIOR_BRIER": gb["brier_summed_class"] < prior["brier_summed_class"],
        "C_GB_NOT_MATERIALLY_WORSE_LOGISTIC_LOG_LOSS": gb["log_loss"] - logistic["log_loss"] <= .010,
        "D_GB_NOT_MATERIALLY_WORSE_LOGISTIC_BRIER": gb["brier_summed_class"] - logistic["brier_summed_class"] <= .010,
        "E_GB_LOG_LOSS_WITHIN_GENERALIZATION_LIMIT": gb["log_loss"] <= 1.062940611599,
        "F_GB_BRIER_WITHIN_GENERALIZATION_LIMIT": gb["brier_summed_class"] <= .650390061546,
        "G_GB_MACRO_ECE_WITHIN_LIMIT": gb["calibration"]["macro_ece"] <= .05,
        "H_INTEGRITY_AND_SEALING": preflight_evidence["status"] == "PASS",
    }
    return {name: "PASS" if passed else "FAIL" for name, passed in gates.items()}


def _validation_to_test(all_metrics):
    output = {}
    for model, validation in VALIDATION_METRICS.items():
        test = all_metrics[model]
        output[model] = {
            "validation": validation,
            "test": {"log_loss": test["log_loss"], "brier_summed_class": test["brier_summed_class"],
                     "accuracy": test["accuracy"], "macro_ece": test["calibration"]["macro_ece"]},
            "test_minus_validation": {
                "log_loss": test["log_loss"] - validation["log_loss"],
                "brier": test["brier_summed_class"] - validation["brier_summed_class"],
                "accuracy": test["accuracy"] - validation["accuracy"],
                "macro_ece": test["calibration"]["macro_ece"] - validation["macro_ece"],
            },
        }
    return output


def _rankings(all_metrics):
    return {
        "log_loss": sorted(FUTURE_TEST_MODELS,
                           key=lambda model: all_metrics[model]["log_loss"]),
        "brier": sorted(FUTURE_TEST_MODELS,
                        key=lambda model: all_metrics[model]["brier_summed_class"]),
        "accuracy": sorted(FUTURE_TEST_MODELS,
                           key=lambda model: all_metrics[model]["accuracy"], reverse=True),
    }


def run_authorized(matrix_path, candidate_path, protocol_path, sealed_manifest_path, output_dir):
    output_dir = Path(output_dir)
    if output_dir.exists() and any(output_dir.iterdir()):
        raise ValueError("EXP3 official output already exists; refusing a second opening")
    preflight_evidence, development, protocol = preflight(
        matrix_path, candidate_path, protocol_path, sealed_manifest_path)
    output_dir.mkdir(parents=True, exist_ok=True)
    _write_json(output_dir / "authorization_preflight.json", preflight_evidence)
    models, prior, refit = _fit_refit_models(development)
    _write_json(output_dir / "refit_configuration.json", refit)
    opening_timestamp = datetime.now(timezone.utc).isoformat()
    test_rows, opening = open_historical_test_once(matrix_path, opening_timestamp)
    x_test = np.asarray([extract_features(row) for row in test_rows], dtype=float)
    y_test = labels(test_rows)
    predictions = {
        "GLOBAL_CLASS_FREQUENCY": np.tile(prior, (len(test_rows), 1)),
        "HISTORICAL_CLOSING_MARKET_BASELINE": closing_probabilities(test_rows),
        "FOOTBALL_LOGISTIC_V1": models["FOOTBALL_LOGISTIC_V1"].predict_proba(x_test),
        "FOOTBALL_GB_V2": models["FOOTBALL_GB_V2"].predict_proba(x_test),
    }
    for model, probability in predictions.items():
        if probability.shape != (EXPECTED_COUNTS["HISTORICAL_TEST"], 3):
            raise ValueError(f"Missing test prediction: {model}")
        if not np.allclose(probability.sum(axis=1), 1.0, rtol=0, atol=1e-12):
            raise ValueError(f"Probability rows do not sum to one: {model}")
    prediction_path = output_dir / "historical_test_predictions.csv.gz"
    _write_predictions(prediction_path, test_rows, y_test, predictions)
    opening["predictions_completed_before_metric_inspection"] = True
    opening["prediction_file_sha256"] = file_sha256(prediction_path)
    opening["input_matrix_sha256"] = INPUT_SHA256
    opening["implementation_base_commit"] = BASE_COMMIT
    opening["test_protocol_sha256"] = protocol["test_protocol_sha256"]
    _write_json(output_dir / "opening_record.json", opening)
    all_metrics = {model: metrics(y_test, probability) for model, probability in predictions.items()}
    gates = _success_gates(all_metrics, preflight_evidence)
    status = ("BV-002B-EXP3 HISTORICAL GENERALIZATION PASSED"
              if all(value == "PASS" for value in gates.values())
              else "BV-002B-EXP3 HISTORICAL GENERALIZATION FAILED")
    diagnostic_predictions = {name: predictions[name] for name in (
        "HISTORICAL_CLOSING_MARKET_BASELINE", "FOOTBALL_LOGISTIC_V1", "FOOTBALL_GB_V2")}
    seasons = _slice_diagnostics(test_rows, y_test, predictions)
    leagues = league_diagnostics(test_rows, y_test, diagnostic_predictions)
    classes = class_diagnostics(y_test, diagnostic_predictions)
    calibration = calibration_diagnostics(y_test, diagnostic_predictions)
    comparisons = {
        "validation_to_test": _validation_to_test(all_metrics),
        "gb_v2_minus_global_prior": {
            "log_loss": all_metrics["FOOTBALL_GB_V2"]["log_loss"] - all_metrics["GLOBAL_CLASS_FREQUENCY"]["log_loss"],
            "brier": all_metrics["FOOTBALL_GB_V2"]["brier_summed_class"] - all_metrics["GLOBAL_CLASS_FREQUENCY"]["brier_summed_class"]},
        "gb_v2_minus_logistic": {
            "log_loss": all_metrics["FOOTBALL_GB_V2"]["log_loss"] - all_metrics["FOOTBALL_LOGISTIC_V1"]["log_loss"],
            "brier": all_metrics["FOOTBALL_GB_V2"]["brier_summed_class"] - all_metrics["FOOTBALL_LOGISTIC_V1"]["brier_summed_class"]},
        "gb_v2_minus_market": {
            "log_loss": all_metrics["FOOTBALL_GB_V2"]["log_loss"] - all_metrics["HISTORICAL_CLOSING_MARKET_BASELINE"]["log_loss"],
            "brier": all_metrics["FOOTBALL_GB_V2"]["brier_summed_class"] - all_metrics["HISTORICAL_CLOSING_MARKET_BASELINE"]["brier_summed_class"]},
    }
    result = {
        "policy_version": POLICY_VERSION, "status": status,
        "opening_timestamp": opening_timestamp, "metrics": all_metrics,
        "rankings": _rankings(all_metrics), "success_gates": gates,
        "comparisons": comparisons,
        "historical_test": {"rows": len(test_rows), "ids_sha256": SEALED_TEST_IDS_SHA256,
                            "opened_once": True, "spent_for_model_selection": True},
        "prospective_b2": {"accessed": False},
        "post_result_model_changes": False,
    }
    for filename, value in (
        ("aggregate_metrics.json", all_metrics), ("season_diagnostics.json", seasons),
        ("league_diagnostics.json", leagues), ("class_diagnostics.json", classes),
        ("calibration_diagnostics.json", calibration), ("success_gates.json", gates),
        ("validation_to_test.json", comparisons), ("results.json", result),
    ):
        _write_json(output_dir / filename, value)
    hashes = {
        "input_matrix_sha256": INPUT_SHA256,
        "test_ids_sha256": SEALED_TEST_IDS_SHA256,
        "candidate_spec_sha256": EXPECTED_CANDIDATE_SHA256,
        "model_config_sha256": GB_V2_CONFIG_SHA256,
        "estimator_parameters_sha256": GB_V2_PARAMETERS_SHA256,
        "feature_schema_sha256": FEATURE_SCHEMA_SHA256,
        "test_protocol_sha256": EXPECTED_PROTOCOL_SHA256,
        "prediction_arrays_sha256": {
            model: digest(np.asarray(probability, dtype="<f8").tobytes())
            for model, probability in predictions.items()},
        "historical_test_predictions_sha256": file_sha256(prediction_path),
    }
    _write_json(output_dir / "hashes.json", hashes)
    files = {path.name: {"bytes": path.stat().st_size, "sha256": file_sha256(path)}
             for path in sorted(output_dir.iterdir())}
    _write_json(output_dir / "manifest.json", {
        "policy_version": POLICY_VERSION, "opening_timestamp": opening_timestamp,
        "artifact_count": len(files), "artifacts": files, "reconciliation": "PASS",
        "historical_test_opened_once": True, "spent_for_model_selection": True,
        "prospective_b2_accessed": False,
        "versions": {"python": platform.python_version(), "numpy": np.__version__,
                     "scikit_learn": sklearn.__version__, "joblib": joblib.__version__},
    })
    return result


def load_predictions(path):
    ids, y, predictions = [], [], {model: [] for model in FUTURE_TEST_MODELS}
    with gzip.open(path, "rt", encoding="utf-8", newline="") as stream:
        for row in csv.DictReader(stream):
            ids.append(int(row["target_match_id"]))
            y.append(CLASS_ORDER.index(row["actual"]))
            for model in FUTURE_TEST_MODELS:
                predictions[model].append([float(row[f"{model}_{name}"]) for name in CLASS_ORDER])
    return ids, np.asarray(y), {name: np.asarray(value) for name, value in predictions.items()}


def load_report(output_dir):
    output_dir = Path(output_dir)
    manifest = json.loads((output_dir / "manifest.json").read_text())
    for name, evidence in manifest["artifacts"].items():
        path = output_dir / name
        if path.stat().st_size != evidence["bytes"] or file_sha256(path) != evidence["sha256"]:
            raise ValueError(f"EXP3 artifact reconciliation failed: {name}")
    ids, y, predictions = load_predictions(output_dir / "historical_test_predictions.csv.gz")
    if len(ids) != 16896 or len(ids) != len(set(ids)) or digest(ids) != SEALED_TEST_IDS_SHA256:
        raise ValueError("Frozen prediction identity does not reconcile")
    stored = json.loads((output_dir / "aggregate_metrics.json").read_text())
    recomputed = {model: metrics(y, probability) for model, probability in predictions.items()}
    if canonical_json(stored) != canonical_json(recomputed):
        raise ValueError("Metrics do not reconcile from frozen predictions")
    return json.loads((output_dir / "results.json").read_text())
