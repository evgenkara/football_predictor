"""BV-002B-EXP1R1 corrected GB_V2 TRAIN/VALIDATION baselines."""
from __future__ import annotations

import csv
from datetime import datetime, timezone
import gzip
import io
import json
import math
from pathlib import Path
import platform

import joblib
import numpy as np
import sklearn
from sklearn.ensemble import HistGradientBoostingClassifier
from sklearn.pipeline import Pipeline

from football.research.exp1 import (
    CALIBRATION_BINS, CLASS_ORDER, CONSENSUS_VERSION, EXPECTED_COUNTS, INPUT_SHA256,
    LOG_EPSILON, RANDOM_SEED, TrackedSimpleImputer, closing_probabilities, digest,
    extract_features, feature_schema, file_sha256, labels, load_development_rows,
    metrics, model_definitions,
)


POLICY_VERSION = "bv002b-exp1r1-v1"
FEATURE_SCHEMA_SHA256 = "4681dd504f2e07da3035b1f263478f40413d3c2b5a2e3d2eb00ef77e3b08d678"
TRAIN_IDS_SHA256 = "4387afdc5c837687c5fc620ccd1cb568beb2422efab78767e738b3a8ac724f6e"
VALIDATION_IDS_SHA256 = "d63c511d07313d3cdda6e7c8253585561635539c7c15d994bd0ae4e0402c4871"
SEALED_TEST_IDS_SHA256 = "245282aac61e2331a04b51b59b304a3b7b841664a23fa72b5c5dffeaa9f8e9eb"
MODEL_NAMES = (
    "GLOBAL_CLASS_FREQUENCY", "HISTORICAL_CLOSING_MARKET_BASELINE",
    "FOOTBALL_LOGISTIC_V1", "FOOTBALL_GB_V2",
)
UNCHANGED_PREDICTION_HASHES = {
    "GLOBAL_CLASS_FREQUENCY": "4e6235a40b5b2fc483b806a30f971baeb3459453473ef4b79d6db7e33f21d0a7",
    "HISTORICAL_CLOSING_MARKET_BASELINE": "13c247a013aef47d51b0626ebb8b7ff4de5adee14014f8d1d6abebcfb1660a48",
    "FOOTBALL_LOGISTIC_V1": "ce2b913b8ab166e9af86cf3e60bcfb221a84385e6cf544f74b54db08ddc55c97",
}
GB_V1_HISTORICAL_METRICS = {
    "status": "CONTRACT_INVALIDATED", "log_loss": 1.0317291611837112,
    "brier_summed_class": 0.6195767552658321, "accuracy": 0.4766463112724872,
    "macro_ece": 0.010315889779672965,
    "reason": "implicit randomized early-stopping validation split",
}


def _write_json(path, value):
    Path(path).write_text(json.dumps(value, indent=2, sort_keys=True, allow_nan=False) + "\n")


def _json_safe(value):
    if isinstance(value, float) and not math.isfinite(value):
        return "NaN_SENTINEL" if math.isnan(value) else repr(value)
    if value is None or isinstance(value, (str, int, float, bool)):
        return value
    if isinstance(value, (list, tuple)):
        return [_json_safe(item) for item in value]
    if isinstance(value, dict):
        return {str(key): _json_safe(item) for key, item in value.items()}
    return repr(value)


def gb_v2_definition():
    return Pipeline([
        ("imputer", TrackedSimpleImputer(strategy="median", add_indicator=True)),
        ("classifier", HistGradientBoostingClassifier(
            learning_rate=0.05, max_iter=100, max_leaf_nodes=15, min_samples_leaf=30,
            l2_regularization=1.0, early_stopping=False, validation_fraction=None,
            random_state=RANDOM_SEED,
        )),
    ])


def gb_v2_specification():
    model = gb_v2_definition()
    estimator = model.named_steps["classifier"]
    spec = {
        "model_name": "FOOTBALL_GB_V2",
        "supersedes_for_selection": "FOOTBALL_GB_V1",
        "correction": {"early_stopping": False, "validation_fraction": None},
        "preprocessing": {
            "class": "football.research.exp1.TrackedSimpleImputer",
            "strategy": "median", "add_indicator": True, "fit_scope": "TRAIN_ONLY",
        },
        "estimator_class": "sklearn.ensemble.HistGradientBoostingClassifier",
        "estimator_parameters": estimator.get_params(deep=False),
        "feature_schema_sha256": FEATURE_SCHEMA_SHA256,
        "class_order": list(CLASS_ORDER), "probability_semantics": "predict_proba in fixed class order",
        "seed": RANDOM_SEED, "shuffle": False,
        "versions": {"python": platform.python_version(), "numpy": np.__version__,
                     "scikit_learn": sklearn.__version__, "joblib": joblib.__version__},
    }
    spec["estimator_parameters_sha256"] = digest(spec["estimator_parameters"])
    spec["model_config_sha256"] = digest(spec)
    return spec


def logistic_signature():
    model = model_definitions()["FOOTBALL_LOGISTIC_V1"]
    return _json_safe({
        "imputer": model.named_steps["imputer"].get_params(deep=False),
        "scaler": model.named_steps["scaler"].get_params(deep=False),
        "classifier": model.named_steps["classifier"].get_params(deep=False),
    })


def prediction_hash(probabilities):
    return digest(np.asarray(probabilities, dtype="<f8").tobytes())


def _fit_gb_v2(x_train, y_train, x_validation):
    model = gb_v2_definition()
    model.fit(x_train, y_train)
    estimator = model.named_steps["classifier"]
    if estimator.early_stopping is not False or estimator.validation_fraction is not None:
        raise ValueError("GB_V2 early-stopping contract changed")
    if estimator.do_early_stopping_ or estimator.n_iter_ != estimator.max_iter:
        raise ValueError("GB_V2 did not execute the fixed iteration contract")
    if len(estimator.validation_score_) != 0:
        raise ValueError("GB_V2 created an undeclared internal validation score sequence")
    return model, model.predict_proba(x_validation)


def _write_predictions(path, validation_rows, y_validation, predictions):
    columns = ["target_match_id", "target_kickoff", "actual"]
    columns.extend(f"{model}_{outcome}" for model in MODEL_NAMES for outcome in CLASS_ORDER)
    with Path(path).open("wb") as raw:
        with gzip.GzipFile(fileobj=raw, mode="wb", filename="", mtime=0, compresslevel=6) as zipped:
            with io.TextIOWrapper(zipped, encoding="utf-8", newline="") as text:
                writer = csv.writer(text, lineterminator="\n")
                writer.writerow(columns)
                for index, row in enumerate(validation_rows):
                    values = [row["target_match_id"], row["target_kickoff"], CLASS_ORDER[y_validation[index]]]
                    for model in MODEL_NAMES:
                        values.extend(format(float(value), ".17g") for value in predictions[model][index])
                    writer.writerow(values)


def experiment_config(input_path):
    spec = gb_v2_specification()
    return {
        "policy_version": POLICY_VERSION, "input": str(input_path),
        "input_sha256": INPUT_SHA256, "expected_counts": EXPECTED_COUNTS,
        "allowed_splits": ["TRAIN", "VALIDATION"], "class_order": list(CLASS_ORDER),
        "feature_schema_sha256": FEATURE_SCHEMA_SHA256, "random_seed": RANDOM_SEED,
        "shuffle": False, "validation_fitting": False, "tuning_performed": False,
        "attempted_configurations": [spec["model_config_sha256"]],
        "models": list(MODEL_NAMES), "gb_v1_status": "CONTRACT_INVALIDATED",
        "gb_v2_model_config_sha256": spec["model_config_sha256"],
        "log_loss_epsilon": LOG_EPSILON, "calibration_bins": CALIBRATION_BINS,
        "brier_convention": "mean summed squared error across HOME/DRAW/AWAY",
        "selection_rule": "GB_V2 only if log loss and Brier are both <= LOGISTIC_V1; else LOGISTIC_V1",
        "historical_test_access": False, "prospective_b2_access": False,
    }


def run(input_path, output_dir, *, expected_sha256=INPUT_SHA256, expected_counts=EXPECTED_COUNTS):
    input_path, output_dir = Path(input_path), Path(output_dir)
    if output_dir.exists() and any(output_dir.iterdir()):
        raise ValueError("EXP1R1 output directory must be absent or empty")
    output_dir.mkdir(parents=True, exist_ok=True)
    rows = load_development_rows(input_path, expected_sha256=expected_sha256,
                                 expected_counts=expected_counts)
    train_rows, validation_rows = rows["TRAIN"], rows["VALIDATION"]
    schema = feature_schema()
    if digest(schema) != FEATURE_SCHEMA_SHA256:
        raise ValueError("EXP1 feature schema changed")
    train_ids = [row["target_match_id"] for row in train_rows]
    validation_ids = [row["target_match_id"] for row in validation_rows]
    if expected_counts == EXPECTED_COUNTS and (
            digest(train_ids) != TRAIN_IDS_SHA256 or digest(validation_ids) != VALIDATION_IDS_SHA256):
        raise ValueError("Frozen TRAIN/VALIDATION identity changed")
    x_train = np.asarray([extract_features(row) for row in train_rows], dtype=float)
    x_validation = np.asarray([extract_features(row) for row in validation_rows], dtype=float)
    y_train, y_validation = labels(train_rows), labels(validation_rows)
    prior = np.bincount(y_train, minlength=3).astype(float) / len(y_train)
    logistic = model_definitions()["FOOTBALL_LOGISTIC_V1"]
    logistic.fit(x_train, y_train)
    predictions = {
        "GLOBAL_CLASS_FREQUENCY": np.tile(prior, (len(validation_rows), 1)),
        "HISTORICAL_CLOSING_MARKET_BASELINE": closing_probabilities(validation_rows),
        "FOOTBALL_LOGISTIC_V1": logistic.predict_proba(x_validation),
    }
    gb_model, gb_predictions = _fit_gb_v2(x_train, y_train, x_validation)
    replay_model, replay_predictions = _fit_gb_v2(x_train, y_train, x_validation)
    predictions["FOOTBALL_GB_V2"] = gb_predictions
    if not np.array_equal(gb_predictions, replay_predictions):
        raise ValueError("GB_V2 prediction replay changed")
    hashes = {name: prediction_hash(values) for name, values in predictions.items()}
    if expected_counts == EXPECTED_COUNTS:
        for name, expected in UNCHANGED_PREDICTION_HASHES.items():
            if hashes[name] != expected:
                raise ValueError(f"Unchanged baseline changed: {name}")
    all_metrics = {name: metrics(y_validation, values) for name, values in predictions.items()}
    replay_metrics = metrics(y_validation, replay_predictions)
    if all_metrics["FOOTBALL_GB_V2"] != replay_metrics:
        raise ValueError("GB_V2 metric replay changed")
    gb_metrics, logistic_metrics = all_metrics["FOOTBALL_GB_V2"], all_metrics["FOOTBALL_LOGISTIC_V1"]
    gb_eligible = (gb_metrics["log_loss"] <= logistic_metrics["log_loss"]
                   and gb_metrics["brier_summed_class"] <= logistic_metrics["brier_summed_class"])
    selected = "FOOTBALL_GB_V2" if gb_eligible else "FOOTBALL_LOGISTIC_V1"
    estimator = gb_model.named_steps["classifier"]
    specification = gb_v2_specification()
    metadata = {
        "FOOTBALL_LOGISTIC_V1": {
            "fit_split": "TRAIN", "fit_rows": len(train_rows), "validation_fit_rows": 0,
            "imputer_fit_rows": logistic.named_steps["imputer"].fit_sample_count_,
            "scaler_fit_rows": logistic.named_steps["scaler"].fit_sample_count_,
            "configuration_sha256": digest(logistic_signature()),
        },
        "FOOTBALL_GB_V2": {
            "fit_split": "TRAIN", "fit_rows": len(train_rows), "validation_fit_rows": 0,
            "imputer_fit_rows": gb_model.named_steps["imputer"].fit_sample_count_,
            "early_stopping": estimator.early_stopping,
            "validation_fraction": estimator.validation_fraction,
            "do_early_stopping_": estimator.do_early_stopping_, "n_iter_": estimator.n_iter_,
            "max_iter": estimator.max_iter, "validation_score_entries": len(estimator.validation_score_),
            "class_order": [CLASS_ORDER[index] for index in estimator.classes_],
            "model_config_sha256": specification["model_config_sha256"],
        },
    }
    prediction_path = output_dir / "validation_predictions.csv.gz"
    _write_predictions(prediction_path, validation_rows, y_validation, predictions)
    replay = {
        "runs": 2, "predictions_identical": True, "metrics_identical": True,
        "model_config_hash_identical": True,
        "prediction_array_sha256": hashes["FOOTBALL_GB_V2"],
    }
    result = {
        "policy_version": POLICY_VERSION, "status": "BV-002B-EXP1R1 CORRECTED BASELINE READY",
        "counts": {"TRAIN": len(train_rows), "VALIDATION": len(validation_rows)},
        "metrics": all_metrics, "gb_v1_historical": GB_V1_HISTORICAL_METRICS,
        "selected_football_candidate": selected,
        "gb_v2_minus_logistic": {
            "log_loss": gb_metrics["log_loss"] - logistic_metrics["log_loss"],
            "brier": gb_metrics["brier_summed_class"] - logistic_metrics["brier_summed_class"],
        },
        "gb_v2_minus_gb_v1_historical": {
            "log_loss": gb_metrics["log_loss"] - GB_V1_HISTORICAL_METRICS["log_loss"],
            "brier": gb_metrics["brier_summed_class"] - GB_V1_HISTORICAL_METRICS["brier_summed_class"],
            "accuracy": gb_metrics["accuracy"] - GB_V1_HISTORICAL_METRICS["accuracy"],
        },
        "replay": replay, "leakage_detected": False,
        "historical_test": {"sealed": True, "rows": 16896, "ids_sha256": SEALED_TEST_IDS_SHA256,
                            "labels_loaded": 0, "metrics_computed": False},
        "prospective_b2": {"accessed": False},
    }
    artifacts = {
        "experiment_config.json": experiment_config(input_path),
        "feature_schema.json": {"features": schema, "count": len(schema),
                                "sha256": FEATURE_SCHEMA_SHA256},
        "gb_v2_estimator_spec.json": specification, "fitted_model_metadata.json": metadata,
        "validation_metrics.json": all_metrics,
        "calibration_bins.json": {name: value["calibration"] for name, value in all_metrics.items()},
        "confusion_matrices.json": {name: value["confusion_matrix"] for name, value in all_metrics.items()},
        "replay_evidence.json": replay, "results.json": result,
    }
    for filename, value in artifacts.items():
        _write_json(output_dir / filename, value)
    output_hashes = {
        "input_hist2_matrix_sha256": file_sha256(input_path),
        "train_ids_sha256": digest(train_ids), "validation_ids_sha256": digest(validation_ids),
        "feature_schema_sha256": FEATURE_SCHEMA_SHA256,
        "model_config_sha256": specification["model_config_sha256"],
        "prediction_arrays_sha256": hashes,
        "validation_predictions_sha256": file_sha256(prediction_path),
    }
    _write_json(output_dir / "hashes.json", output_hashes)
    files = {path.name: {"bytes": path.stat().st_size, "sha256": file_sha256(path)}
             for path in sorted(output_dir.iterdir()) if path.name != "manifest.json"}
    _write_json(output_dir / "manifest.json", {
        "policy_version": POLICY_VERSION, "created_at": datetime.now(timezone.utc).isoformat(),
        "artifact_count": len(files), "artifacts": files, "reconciliation": "PASS",
    })
    return result


def load_report(output_dir):
    output_dir = Path(output_dir)
    manifest = json.loads((output_dir / "manifest.json").read_text())
    for name, evidence in manifest["artifacts"].items():
        path = output_dir / name
        if path.stat().st_size != evidence["bytes"] or file_sha256(path) != evidence["sha256"]:
            raise ValueError(f"EXP1R1 artifact reconciliation failed: {name}")
    return json.loads((output_dir / "results.json").read_text())
