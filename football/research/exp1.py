"""BV-002B-EXP1 deterministic validation-only historical baselines."""
from __future__ import annotations

from collections import Counter
from datetime import datetime, timezone
import csv
import gzip
import hashlib
import io
import json
from pathlib import Path
import platform

import joblib
import numpy as np
import sklearn
from sklearn.ensemble import HistGradientBoostingClassifier
from sklearn.impute import SimpleImputer
from sklearn.linear_model import LogisticRegression
from sklearn.pipeline import Pipeline
from sklearn.preprocessing import StandardScaler


POLICY_VERSION = "bv002b-exp1-v1"
HIST2_POLICY_VERSION = "bv002b-hist2-v1"
CLASS_ORDER = ("HOME", "DRAW", "AWAY")
ALLOWED_SPLITS = ("TRAIN", "VALIDATION")
INPUT_SHA256 = "e1f5e0195c33a349e0c1240edae7781bd3f82db1cd96076b9c9fc74a1bbe9ff4"
CONSENSUS_VERSION = "proportional-devig-component-median-renormalized-v1"
RANDOM_SEED = 20260913
LOG_EPSILON = 1e-15
CALIBRATION_BINS = 10
EXPECTED_COUNTS = {"TRAIN": 45861, "VALIDATION": 12118}
MODEL_NAMES = (
    "GLOBAL_CLASS_FREQUENCY",
    "HISTORICAL_CLOSING_MARKET_BASELINE",
    "FOOTBALL_LOGISTIC_V1",
    "FOOTBALL_GB_V1",
)
WINDOWS = ("last_3", "last_5", "last_10", "season_to_date", "same_venue")
VALUES = ("points_avg", "goals_for_avg", "goals_against_avg", "goal_difference_avg")


class SealedDataError(ValueError):
    """Raised when data outside the EXP1 TRAIN/VALIDATION contract is requested."""


class TrackedSimpleImputer(SimpleImputer):
    """Expose fit row count as auditable evidence without retaining input rows."""

    def fit(self, x, y=None):
        self.fit_sample_count_ = len(x)
        return super().fit(x, y)


class TrackedStandardScaler(StandardScaler):
    """TRAIN-fit audit companion for the standardized logistic pipeline."""

    def fit(self, x, y=None, sample_weight=None):
        self.fit_sample_count_ = len(x)
        return super().fit(x, y, sample_weight=sample_weight)


def canonical_json(value):
    return json.dumps(value, sort_keys=True, separators=(",", ":"), allow_nan=False)


def digest(value):
    payload = value if isinstance(value, bytes) else canonical_json(value).encode()
    return hashlib.sha256(payload).hexdigest()


def file_sha256(path):
    hasher = hashlib.sha256()
    with Path(path).open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            hasher.update(chunk)
    return hasher.hexdigest()


def feature_schema():
    names = []
    for side in ("home", "away"):
        for window in WINDOWS:
            names.append(f"{side}.{window}.matches")
            names.extend(f"{side}.{window}.{value}" for value in VALUES)
    return names


def _window(row, side, name):
    team = row["football_features"][side]
    if name == "same_venue":
        return team["last_5_same_venue"]["HOME" if side == "home" else "AWAY"]
    return team[name]


def extract_features(row):
    values = []
    for side in ("home", "away"):
        for name in WINDOWS:
            window = _window(row, side, name)
            values.append(float(window["matches"]))
            goals_for, goals_against = window["goals_for_avg"], window["goals_against_avg"]
            values.extend([
                window["points_avg"], goals_for, goals_against,
                None if goals_for is None or goals_against is None else goals_for - goals_against,
            ])
    return [np.nan if value is None else float(value) for value in values]


def validate_row(row):
    split = row.get("chronological_split")
    if split not in ALLOWED_SPLITS:
        raise SealedDataError(f"EXP1 refuses split {split!r}")
    if "UNIVERSE_A" not in row.get("research_universe", ()):
        raise ValueError("EXP1 accepts only UNIVERSE_A")
    if row.get("historical_cohort_type") != "HIST_MARKET_CLOSING":
        raise ValueError("EXP1 requires HIST_MARKET_CLOSING")
    if row.get("source_market_timing_class") != "CLOSING":
        raise ValueError("EXP1 market baseline requires closing only")
    if row.get("target_statistics_exposed") or row.get("target_lineups_exposed") or row.get("target_injuries_exposed"):
        raise ValueError("Unsafe target data exposed")
    if row["football_features"].get("feature_time_rule") != "prior_match.kickoff < target.kickoff":
        raise ValueError("Unexpected feature time rule")
    target_kickoff = datetime.fromisoformat(row["target_kickoff"].replace("Z", "+00:00"))
    target_id = row["target_match_id"]
    for side in ("home", "away"):
        for name in WINDOWS:
            window = _window(row, side, name)
            latest = window.get("latest_kickoff")
            if latest and datetime.fromisoformat(latest.replace("Z", "+00:00")) >= target_kickoff:
                raise ValueError("Future or target-time match exposed in football features")
            if target_id in window.get("match_ids", ()):
                raise ValueError("Target match exposed in football features")
    if row.get("label") not in CLASS_ORDER:
        raise ValueError("Invalid 1X2 label")
    market = row.get("market_consensus") or {}
    if market.get("version") != CONSENSUS_VERSION:
        raise ValueError("Closing consensus definition changed")
    probabilities = market.get("probabilities", {})
    if set(probabilities) != set(CLASS_ORDER):
        raise ValueError("Incomplete closing probability vector")


def load_development_rows(path, expected_sha256=INPUT_SHA256, expected_counts=EXPECTED_COUNTS):
    """Read only TRAIN/VALIDATION; stop before parsing the first sealed test row."""
    path = Path(path)
    if expected_sha256 and file_sha256(path) != expected_sha256:
        raise ValueError("HIST2 matrix hash does not match the frozen EXP1 input")
    rows = {split: [] for split in ALLOWED_SPLITS}
    sealed_marker_seen = False
    with gzip.open(path, "rb") as stream:
        for raw_line in stream:
            # JSON keys are deterministically sorted in HIST2. This check occurs
            # before json.loads, so the sealed row's label is never parsed.
            if b'"chronological_split":"HISTORICAL_TEST"' in raw_line:
                sealed_marker_seen = True
                break
            if b'"chronological_split":"PROSPECTIVE_MAGICSCORE"' in raw_line:
                raise SealedDataError("Prospective cohort is inaccessible to EXP1")
            row = json.loads(raw_line)
            validate_row(row)
            rows[row["chronological_split"]].append(row)
    if not sealed_marker_seen:
        raise SealedDataError("Expected sealed HISTORICAL_TEST boundary was not found")
    counts = {key: len(value) for key, value in rows.items()}
    if expected_counts is not None and counts != expected_counts:
        raise ValueError(f"Frozen split counts changed: {counts}")
    return rows


def labels(rows):
    return np.asarray([CLASS_ORDER.index(row["label"]) for row in rows], dtype=np.int64)


def closing_probabilities(rows):
    return np.asarray([[row["market_consensus"]["probabilities"][name] for name in CLASS_ORDER]
                       for row in rows], dtype=np.float64)


def multiclass_brier(y_true, probabilities):
    target = np.eye(len(CLASS_ORDER), dtype=np.float64)[np.asarray(y_true)]
    return float(np.mean(np.sum((np.asarray(probabilities) - target) ** 2, axis=1)))


def multiclass_log_loss(y_true, probabilities, epsilon=LOG_EPSILON):
    probability = np.asarray(probabilities)[np.arange(len(y_true)), np.asarray(y_true)]
    return float(-np.mean(np.log(np.clip(probability, epsilon, 1.0))))


def calibration(y_true, probabilities, bins=CALIBRATION_BINS):
    y_true, probabilities = np.asarray(y_true), np.asarray(probabilities)
    edges = np.linspace(0.0, 1.0, bins + 1)
    classes, eces = {}, []
    for index, name in enumerate(CLASS_ORDER):
        predicted = probabilities[:, index]
        actual = (y_true == index).astype(float)
        class_bins, ece = [], 0.0
        assignments = np.clip(np.searchsorted(edges, predicted, side="right") - 1, 0, bins - 1)
        for bin_index in range(bins):
            selected = assignments == bin_index
            count = int(selected.sum())
            mean_predicted = float(predicted[selected].mean()) if count else None
            observed = float(actual[selected].mean()) if count else None
            if count:
                ece += count / len(y_true) * abs(mean_predicted - observed)
            class_bins.append({
                "bin": bin_index, "lower": float(edges[bin_index]),
                "upper": float(edges[bin_index + 1]), "count": count,
                "mean_probability": mean_predicted, "observed_frequency": observed,
            })
        classes[name] = {"ece": float(ece), "bins": class_bins}
        eces.append(ece)
    return {"bins": bins, "class_wise": classes, "macro_ece": float(np.mean(eces))}


def metrics(y_true, probabilities):
    y_true, probabilities = np.asarray(y_true), np.asarray(probabilities)
    if probabilities.shape != (len(y_true), len(CLASS_ORDER)):
        raise ValueError("Probability matrix shape mismatch")
    if not np.allclose(probabilities.sum(axis=1), 1.0, rtol=0, atol=1e-12):
        raise ValueError("Probability rows do not sum to one")
    predicted = probabilities.argmax(axis=1)
    confusion = np.zeros((3, 3), dtype=int)
    for actual, guess in zip(y_true, predicted):
        confusion[actual, guess] += 1
    class_metrics = {}
    for index, name in enumerate(CLASS_ORDER):
        tp = int(confusion[index, index])
        predicted_count = int(confusion[:, index].sum())
        actual_count = int(confusion[index, :].sum())
        class_metrics[name] = {
            "precision": tp / predicted_count if predicted_count else 0.0,
            "recall": tp / actual_count if actual_count else 0.0,
        }
    distribution = Counter(CLASS_ORDER[index] for index in predicted)
    return {
        "n": len(y_true), "log_loss": multiclass_log_loss(y_true, probabilities),
        "brier_summed_class": multiclass_brier(y_true, probabilities),
        "accuracy": float(np.mean(predicted == y_true)), "class_metrics": class_metrics,
        "confusion_matrix": {
            "actual_rows": list(CLASS_ORDER), "predicted_columns": list(CLASS_ORDER),
            "values": confusion.tolist(),
        },
        "predicted_class_distribution": {
            name: {"count": distribution[name], "rate": distribution[name] / len(y_true)}
            for name in CLASS_ORDER
        },
        "average_probability_vector": {
            name: float(probabilities[:, index].mean()) for index, name in enumerate(CLASS_ORDER)
        },
        "calibration": calibration(y_true, probabilities),
    }


def model_definitions():
    logistic = Pipeline([
        ("imputer", TrackedSimpleImputer(strategy="median", add_indicator=True)),
        ("scaler", TrackedStandardScaler()),
        ("classifier", LogisticRegression(C=1.0, solver="lbfgs", max_iter=1000,
                                           random_state=RANDOM_SEED)),
    ])
    gradient = Pipeline([
        ("imputer", TrackedSimpleImputer(strategy="median", add_indicator=True)),
        ("classifier", HistGradientBoostingClassifier(
            learning_rate=0.05, max_iter=100, max_leaf_nodes=15, min_samples_leaf=30,
            l2_regularization=1.0, random_state=RANDOM_SEED,
        )),
    ])
    return {"FOOTBALL_LOGISTIC_V1": logistic, "FOOTBALL_GB_V1": gradient}


def _write_json(path, value):
    Path(path).write_text(json.dumps(value, indent=2, sort_keys=True, allow_nan=False) + "\n")


def _write_predictions(path, validation_rows, labels_array, predictions):
    columns = ["target_match_id", "target_kickoff", "actual"]
    columns += [f"{model}_{name}" for model in MODEL_NAMES for name in CLASS_ORDER]
    with Path(path).open("wb") as raw:
        with gzip.GzipFile(fileobj=raw, mode="wb", filename="", mtime=0, compresslevel=6) as zipped:
            with io.TextIOWrapper(zipped, encoding="utf-8", newline="") as text:
                writer = csv.writer(text, lineterminator="\n")
                writer.writerow(columns)
                for row_index, row in enumerate(validation_rows):
                    record = [row["target_match_id"], row["target_kickoff"], CLASS_ORDER[labels_array[row_index]]]
                    for model in MODEL_NAMES:
                        record.extend(format(float(value), ".17g") for value in predictions[model][row_index])
                    writer.writerow(record)


def experiment_config(input_path):
    return {
        "policy_version": POLICY_VERSION, "hist2_policy_version": HIST2_POLICY_VERSION,
        "input": str(input_path), "input_sha256": INPUT_SHA256,
        "allowed_splits": list(ALLOWED_SPLITS), "expected_counts": EXPECTED_COUNTS,
        "class_order": list(CLASS_ORDER), "random_seed": RANDOM_SEED,
        "shuffle": False, "tuning": {"performed": False, "attempted_configurations": []},
        "log_loss_epsilon": LOG_EPSILON,
        "brier_convention": "mean summed squared error across HOME/DRAW/AWAY",
        "calibration_bins": CALIBRATION_BINS,
        "models": {
            "FOOTBALL_LOGISTIC_V1": {"solver": "lbfgs", "penalty": "l2", "C": 1.0, "max_iter": 1000},
            "FOOTBALL_GB_V1": {"learning_rate": 0.05, "max_iter": 100,
                "max_leaf_nodes": 15, "min_samples_leaf": 30, "l2_regularization": 1.0},
        },
        "calibration_method": "none",
        "market_augmentation": "deferred_to_EXP2", "poisson": "deferred",
    }


def run(input_path, output_dir, *, expected_sha256=INPUT_SHA256, expected_counts=EXPECTED_COUNTS):
    input_path, output_dir = Path(input_path), Path(output_dir)
    if output_dir.exists() and any(output_dir.iterdir()):
        raise ValueError("EXP1 output directory must be absent or empty")
    output_dir.mkdir(parents=True, exist_ok=True)
    rows = load_development_rows(input_path, expected_sha256=expected_sha256,
                                 expected_counts=expected_counts)
    train_rows, validation_rows = rows["TRAIN"], rows["VALIDATION"]
    schema = feature_schema()
    x_train = np.asarray([extract_features(row) for row in train_rows], dtype=np.float64)
    x_validation = np.asarray([extract_features(row) for row in validation_rows], dtype=np.float64)
    y_train, y_validation = labels(train_rows), labels(validation_rows)
    prior = np.bincount(y_train, minlength=3).astype(float) / len(y_train)
    predictions = {
        "GLOBAL_CLASS_FREQUENCY": np.tile(prior, (len(validation_rows), 1)),
        "HISTORICAL_CLOSING_MARKET_BASELINE": closing_probabilities(validation_rows),
    }
    fitted_metadata = {}
    for name, model in model_definitions().items():
        model.fit(x_train, y_train)
        if tuple(model.named_steps["classifier"].classes_) != (0, 1, 2):
            raise ValueError("Classifier class order changed")
        predictions[name] = model.predict_proba(x_validation)
        imputer = model.named_steps["imputer"]
        fitted_metadata[name] = {
            "fit_rows": len(y_train), "fit_split": "TRAIN", "validation_fit_rows": 0,
            "imputer_fit_rows": int(imputer.fit_sample_count_),
            "scaler_fit_rows": int(model.named_steps["scaler"].fit_sample_count_)
                if "scaler" in model.named_steps else None,
            "classifier_classes": [CLASS_ORDER[index] for index in model.named_steps["classifier"].classes_],
        }
    all_metrics = {name: metrics(y_validation, probabilities) for name, probabilities in predictions.items()}
    football_names = ("FOOTBALL_LOGISTIC_V1", "FOOTBALL_GB_V1")
    selected = min(football_names, key=lambda name: (
        all_metrics[name]["log_loss"], all_metrics[name]["brier_summed_class"],
        all_metrics[name]["calibration"]["macro_ece"], name,
    ))
    config = experiment_config(input_path)
    schema_document = {
        "features": schema, "count": len(schema), "sha256": digest(schema),
        "football_only": True, "market_features": [], "target_features": [],
        "missingness": "TRAIN median imputation plus indicators",
    }
    train_ids = [row["target_match_id"] for row in train_rows]
    validation_ids = [row["target_match_id"] for row in validation_rows]
    _write_json(output_dir / "experiment_config.json", config)
    _write_json(output_dir / "feature_schema.json", schema_document)
    _write_json(output_dir / "fitted_model_metadata.json", fitted_metadata)
    _write_json(output_dir / "validation_metrics.json", all_metrics)
    _write_json(output_dir / "calibration_bins.json", {
        name: value["calibration"] for name, value in all_metrics.items()})
    _write_json(output_dir / "confusion_matrices.json", {
        name: value["confusion_matrix"] for name, value in all_metrics.items()})
    prediction_path = output_dir / "validation_predictions.csv.gz"
    _write_predictions(prediction_path, validation_rows, y_validation, predictions)
    hashes = {
        "input_hist2_matrix_sha256": file_sha256(input_path),
        "train_ids_sha256": digest(train_ids), "validation_ids_sha256": digest(validation_ids),
        "feature_schema_sha256": schema_document["sha256"],
        "validation_predictions_sha256": file_sha256(prediction_path),
        "prediction_arrays_sha256": {
            name: digest(np.asarray(values, dtype="<f8").tobytes()) for name, values in predictions.items()},
    }
    _write_json(output_dir / "hashes.json", hashes)
    result = {
        "policy_version": POLICY_VERSION, "status": "BV-002B-EXP1 BASELINE READY",
        "counts": {"TRAIN": len(train_rows), "VALIDATION": len(validation_rows)},
        "metrics": all_metrics, "selected_football_baseline": selected,
        "historical_test": {"sealed": True, "labels_loaded": 0, "metrics_computed": False},
        "prospective_b2": {"accessed": False}, "leakage_detected": False,
        "hashes": hashes,
    }
    _write_json(output_dir / "results.json", result)
    versions = {
        "python": platform.python_version(), "numpy": np.__version__, "scikit_learn": sklearn.__version__,
        "joblib": joblib.__version__,
    }
    _write_json(output_dir / "versions.json", versions)
    artifacts = {}
    for path in sorted(output_dir.iterdir()):
        if path.name == "manifest.json":
            continue
        artifacts[path.name] = {"bytes": path.stat().st_size, "sha256": file_sha256(path)}
    manifest = {
        "policy_version": POLICY_VERSION, "created_at": datetime.now(timezone.utc).isoformat(),
        "artifacts": artifacts, "artifact_count": len(artifacts), "hashes": hashes,
        "reconciliation": "PASS",
    }
    _write_json(output_dir / "manifest.json", manifest)
    return result


def load_report(output_dir):
    output_dir = Path(output_dir)
    result = json.loads((output_dir / "results.json").read_text())
    manifest = json.loads((output_dir / "manifest.json").read_text())
    for name, evidence in manifest["artifacts"].items():
        path = output_dir / name
        if path.stat().st_size != evidence["bytes"] or file_sha256(path) != evidence["sha256"]:
            raise ValueError(f"EXP1 artifact reconciliation failed: {name}")
    return result
