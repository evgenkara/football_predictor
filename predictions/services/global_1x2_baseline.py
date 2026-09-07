"""ML-003B: CSV-only, train-fitted CORE evaluation; never persist estimators."""
from datetime import date, datetime, timedelta, timezone
import json
from pathlib import Path
import re
from time import perf_counter
import warnings

import numpy as np
import pandas as pd
import sklearn
from sklearn.exceptions import ConvergenceWarning
from sklearn.impute import SimpleImputer
from sklearn.linear_model import LogisticRegression
from sklearn.metrics import confusion_matrix, log_loss
from sklearn.pipeline import Pipeline
from sklearn.preprocessing import StandardScaler
from threadpoolctl import threadpool_limits

from predictions.services.feature_registry import (
    COLUMN_REGISTRY, REGISTRY_VERSION, SCHEMA_VERSION, get_feature_profile,
    validate_csv_header, validate_feature_columns,
)

PROTOCOL_VERSION = "global_1x2_baseline_protocol_v1"
METHODOLOGY_VERSION = "multinomial_logistic_standardized_median_v1"
PROFILE = "core_v1"
CLASSES = ("H", "D", "A")
FINAL_TEST_FROM = date(2025, 1, 1)
THRESHOLDS = (0.40, 0.45, 0.50, 0.55, 0.60, 0.65, 0.70, 0.75, 0.80, 0.85, 0.90)
CALIBRATION_EDGES = (0.30, 0.40, 0.50, 0.60, 0.70, 0.80, 0.90, 1.00)
LOW_SUPPORT_COUNT = 200
LOGISTIC_PARAMETERS = dict(
    solver="lbfgs", C=1.0, l1_ratio=0.0, max_iter=5000, tol=1e-4,
    class_weight=None, random_state=0, fit_intercept=True, warm_start=False,
)
ARCHIVE_WARNING = (
    "PROVISIONAL RESEARCH RESULT: historical backfill continues backward from "
    "approximately 2019-08 toward 2008; earlier history can change Elo and CORE features."
)


def date_intervals(train_from, train_to, validation_from, validation_to):
    """Inclusive UTC calendar dates, internally [start, next-day(end))."""
    parsed = []
    for value in (train_from, train_to, validation_from, validation_to):
        if not isinstance(value, str) or not re.fullmatch(r"\d{4}-\d{2}-\d{2}", value):
            raise ValueError("Boundaries must be explicit UTC dates YYYY-MM-DD")
        parsed.append(date.fromisoformat(value))
    tf, tt, vf, vt = parsed
    if tf > tt or vf > vt:
        raise ValueError("Period start must not exceed end")
    if tt >= vf:
        raise ValueError("Train/validation overlap or reversed chronology")
    if vt >= FINAL_TEST_FROM:
        raise ValueError("Final test is locked: all periods must end before 2025-01-01")
    return tuple((pd.Timestamp(start, tz="UTC"),
                  pd.Timestamp(end + timedelta(days=1), tz="UTC"))
                 for start, end in ((tf, tt), (vf, vt)))


def feature_sets():
    core = validate_feature_columns(get_feature_profile(PROFILE))
    if len(core) != 130 or any(COLUMN_REGISTRY[n].layer != "core" for n in core):
        raise ValueError("ML-003B requires the unchanged 130-feature core_v1 contract")
    elo = tuple(n for n in core if COLUMN_REGISTRY[n].group == "core_elo")
    if not elo:
        raise ValueError("Registry core_elo group is empty")
    return core, validate_feature_columns(elo)


def load_splits(dataset, intervals, core, *, profile=PROFILE, numeric_read=False):
    validate_csv_header(dataset, profile, strict=True)
    # Optional bounded string parsing preserves ML-003B pd.to_numeric semantics.
    reader = pd.read_csv(
        dataset, usecols=["match_id", "start_timestamp", "target_result", *core],
        dtype="string", keep_default_na=False, na_values=[""], encoding="utf-8-sig",
        **({"chunksize": 10000} if numeric_read else {}),
    )
    if numeric_read:
        parts = []
        with reader:
            for chunk in reader:
                for column in core:
                    original = chunk[column]
                    values = pd.to_numeric(original, errors="raise").to_numpy(dtype=float, na_value=np.nan)
                    if np.isinf(values).any() or (np.isnan(values) & original.notna().to_numpy()).any():
                        raise ValueError(f"Non-finite feature {column}")
                    chunk[column] = values
                parts.append(chunk)
        if not parts:
            raise ValueError("Dataset is empty")
        frame = pd.concat(parts, ignore_index=True)
        del parts, chunk
    else:
        frame = reader
    stamps = frame["start_timestamp"]
    if stamps.isna().any() or not stamps.str.contains(r"(?:Z|[+-]\d{2}:\d{2})$", regex=True).all():
        raise ValueError("Kickoffs must be valid timezone-aware ISO timestamps")
    try:
        frame["start_timestamp"] = pd.to_datetime(stamps, format="ISO8601", utc=True, errors="raise")
    except ValueError as exc:
        raise ValueError("Invalid kickoff timestamp; expected timezone-aware ISO format") from exc
    if frame["start_timestamp"].isna().any():
        raise ValueError("Invalid kickoff timestamp")
    splits = [frame.loc[(frame.start_timestamp >= start) & (frame.start_timestamp < end)].copy()
              for start, end in intervals]
    ignored = len(frame) - sum(map(len, splits))
    del frame
    for name, part in zip(("train", "validation"), splits):
        if part.empty:
            raise ValueError(f"{name} is empty")
        if not part.target_result.isin(CLASSES).all():
            raise ValueError(f"{name}: target_result must contain only H/D/A")
        if set(part.target_result) != set(CLASSES):
            raise ValueError(f"{name}: missing class; H/D/A all required")
        if part.match_id.isna().any() or not part.match_id.str.fullmatch(r"[0-9]+").all():
            raise ValueError(f"{name}: match_id must be a positive integer")
        part["match_id"] = part.match_id.map(int)
        if (part.match_id <= 0).any():
            raise ValueError(f"{name}: match_id must be a positive integer")
        part.sort_values(["start_timestamp", "match_id"], inplace=True)
        for column in core:
            original = part[column]
            try:
                numeric = pd.to_numeric(original, errors="raise").to_numpy(dtype=float, na_value=np.nan)
            except (ValueError, TypeError) as exc:
                raise ValueError(f"{name}: non-numeric CORE feature {column}") from exc
            if np.isinf(numeric).any() or (np.isnan(numeric) & original.notna().to_numpy()).any():
                raise ValueError(f"{name}: non-finite CORE feature {column}")
            part[column] = numeric
        # ML-002's explicit cold-start definition relies on these counts.
        for column in ("home_prior_matches", "away_prior_matches"):
            values = part[column].to_numpy()
            if not np.isfinite(values).all() or (values < 0).any() or (values != np.floor(values)).any():
                raise ValueError(f"{name}: invalid history count {column}")
    train, validation = splits
    if pd.concat([part.match_id for part in splits]).duplicated().any():
        raise ValueError("Duplicate match_id in used train+validation rows")
    if train.start_timestamp.max() >= validation.start_timestamp.min():
        raise ValueError("Train max kickoff must precede validation min kickoff")
    return train, validation, ignored


def data_quality(frame, core):
    matrix = frame[list(core)]
    missing = matrix.isna().mean()
    ranked = sorted(core, key=lambda n: (-missing[n], n))
    return {
        "all_null_features": [n for n in core if missing[n] == 1],
        "constant_features": [n for n in core if matrix[n].nunique(dropna=True) == 1],
        "top_missingness_features": [{"feature": n, "missing_fraction": float(missing[n])}
                                    for n in ranked[:20]],
        "rows_with_any_missing_core_feature": int(matrix.isna().any(axis=1).sum()),
    }


def make_pipeline():
    return Pipeline([
        ("imputer", SimpleImputer(strategy="median")),
        ("scaler", StandardScaler()),
        ("classifier", LogisticRegression(**LOGISTIC_PARAMETERS)),
    ])


def validate_probabilities(probabilities):
    p = np.asarray(probabilities, dtype=float)
    if p.ndim != 2 or p.shape[1] != 3 or not len(p):
        raise ValueError("Expected non-empty H/D/A probability matrix")
    if not np.isfinite(p).all() or (p < 0).any() or (p > 1).any():
        raise ValueError("Probabilities must be finite and within [0, 1]")
    if not np.allclose(p.sum(axis=1), 1, atol=1e-8, rtol=0):
        raise ValueError("Probabilities must sum to 1")
    return p


def ordered_probabilities(probabilities, classes):
    classes = list(classes)
    if len(classes) != 3 or set(classes) != set(CLASSES):
        raise ValueError("Classifier must expose exactly H/D/A")
    return validate_probabilities(np.asarray(probabilities)[:, [classes.index(c) for c in CLASSES]])


def label_indices(y):
    return np.array([CLASSES.index(value) for value in y], dtype=int)


def multiclass_brier(y, probabilities):
    p = validate_probabilities(probabilities)
    return float(np.mean(np.sum((p - np.eye(3)[label_indices(y)]) ** 2, axis=1)))


def distribution(y):
    return {c: int(np.sum(np.asarray(y) == c)) for c in CLASSES}


def classification_metrics(y, predicted):
    y, predicted = np.asarray(y), np.asarray(predicted)
    matrix = confusion_matrix(y, predicted, labels=list(CLASSES))
    supports = matrix.sum(axis=1)
    # For partial-class segments/thresholds, don't imply 3-class balanced accuracy.
    balanced = float(np.mean(np.diag(matrix) / supports)) if (supports > 0).all() else None
    return {"accuracy": float(np.mean(y == predicted)), "balanced_accuracy": balanced,
            "confusion_matrix": matrix.tolist(), "support": distribution(y),
            "predicted_class_distribution": distribution(predicted)}


def probability_metrics(y, probabilities):
    p = validate_probabilities(probabilities)
    result = classification_metrics(y, np.asarray(CLASSES)[p.argmax(axis=1)])
    result.update(
        log_loss=float(log_loss(label_indices(y), p, labels=[0, 1, 2])),
        brier=multiclass_brier(y, p),
        mean_max_probability=float(p.max(axis=1).mean()),
        median_max_probability=float(np.median(p.max(axis=1))),
        max_probability_sum_error=float(np.max(np.abs(p.sum(axis=1) - 1))),
    )
    return result


def calibration_diagnostics(y, probabilities):
    p = validate_probabilities(probabilities)
    confidence = p.max(axis=1)
    correct = p.argmax(axis=1) == label_indices(y)
    bins, ece = [], 0.0
    for lower, upper in zip(CALIBRATION_EDGES[:-1], CALIBRATION_EDGES[1:]):
        selected = (confidence >= lower) & ((confidence <= upper) if upper == 1 else (confidence < upper))
        count = int(selected.sum())
        mean = float(confidence[selected].mean()) if count else None
        accuracy = float(correct[selected].mean()) if count else None
        gap = accuracy - mean if count else None
        coverage = count / len(p)
        ece += coverage * abs(gap) if count else 0
        bins.append(dict(lower=lower, upper=upper, count=count, coverage=coverage,
                         mean_confidence=mean, accuracy=accuracy, calibration_gap=gap))
    return {"bins": bins, "ece": float(ece)}


def confidence_table(y, probabilities):
    p = validate_probabilities(probabilities)
    y = np.asarray(y)
    confidence, predicted = p.max(axis=1), np.asarray(CLASSES)[p.argmax(axis=1)]
    rows = []
    for threshold in THRESHOLDS:
        selected = confidence >= threshold
        count = int(selected.sum())
        metrics = classification_metrics(y[selected], predicted[selected]) if count else {}
        rows.append({
            "threshold": threshold, "predictions_count": count,
            "coverage_percent": 100 * count / len(y),
            "accuracy": metrics.get("accuracy"), "balanced_accuracy": metrics.get("balanced_accuracy"),
            "predicted_class_distribution": distribution(predicted[selected]),
            "support": distribution(y[selected]),
            "mean_confidence": float(confidence[selected].mean()) if count else None,
            "low_support": count < LOW_SUPPORT_COUNT,
        })
    return rows


def core_value_delta(core, elo):
    return {
        "accuracy_delta": core["accuracy"] - elo["accuracy"],
        "balanced_accuracy_delta": core["balanced_accuracy"] - elo["balanced_accuracy"],
        "log_loss_improvement": elo["log_loss"] - core["log_loss"],
        "brier_improvement": elo["brier"] - core["brier"],
    }


def period_report(frame, interval):
    return {"from_inclusive": interval[0].isoformat(), "to_exclusive": interval[1].isoformat(),
            "min_kickoff": frame.start_timestamp.min().isoformat(),
            "max_kickoff": frame.start_timestamp.max().isoformat(),
            "rows": len(frame), "support": distribution(frame.target_result)}


def fit_probabilities(train, validation, features, name, progress=None):
    """Shared exact ML-003B TRAIN-only pipeline; one fit and validation prediction."""
    y_train = train.target_result.to_numpy()
    pipeline = make_pipeline()
    if progress:
        progress(f"Fitting {name}: {len(features)} features, TRAIN only")
    with threadpool_limits(limits=1), warnings.catch_warnings():
        warnings.simplefilter("error", ConvergenceWarning)
        fit_start = perf_counter()
        try:
            pipeline.fit(train[list(features)], y_train)
        except ConvergenceWarning as exc:
            raise ValueError(f"{name} did not converge under fixed protocol; no tuning performed") from exc
        fit_seconds = perf_counter() - fit_start
        evaluation_start = perf_counter()
        p = ordered_probabilities(pipeline.predict_proba(validation[list(features)]),
                                  pipeline.named_steps["classifier"].classes_)
    return pipeline, p, fit_seconds, evaluation_start


def history_masks(validation):
    """Exact ML-002/003B history definition; no audit-specific criterion."""
    cold = ((validation.home_prior_matches < 5) | (validation.away_prior_matches < 5)).to_numpy()
    return {"all_rows": np.ones(len(validation), dtype=bool),
            "mature_history": ~cold, "cold_limited_history": cold}


def evaluate(dataset, *, train_from, train_to, validation_from, validation_to, progress=None):
    started = perf_counter()
    intervals = date_intervals(train_from, train_to, validation_from, validation_to)
    core, elo = feature_sets()
    train, validation, ignored = load_splits(dataset, intervals, core)
    quality = {"train": data_quality(train, core), "validation": data_quality(validation, core)}
    if progress:
        progress("DATA QUALITY\n" + json.dumps(quality, indent=2, allow_nan=False))
    if quality["train"]["all_null_features"]:
        raise ValueError("All-null train features (no columns dropped): " +
                         ", ".join(quality["train"]["all_null_features"]))
    y_train, y_valid = train.target_result.to_numpy(), validation.target_result.to_numpy()
    counts = distribution(y_train)
    frequency = np.array([counts[c] / len(train) for c in CLASSES])
    majority = CLASSES[int(frequency.argmax())]
    models = {
        "majority": {"train_majority_class": majority,
                     **classification_metrics(y_valid, np.full(len(validation), majority))},
        "frequency": {"train_probabilities": dict(zip(CLASSES, frequency.tolist())),
                      **probability_metrics(y_valid, np.tile(frequency, (len(validation), 1)))},
    }
    calibration, probabilities = {}, {}
    for name, features in (("elo_logistic", elo), ("core_logistic", core)):
        pipeline, p, fit_seconds, evaluation_start = fit_probabilities(
            train, validation, features, name, progress)
        models[name] = {
            "name": "logistic_core_v1" if name == "core_logistic" else "logistic_elo_v1",
            "methodology_version": METHODOLOGY_VERSION,
            "features": list(features), "feature_count": len(features),
            "parameters": dict(LOGISTIC_PARAMETERS),
            "iterations": pipeline.named_steps["classifier"].n_iter_.tolist(),
            **probability_metrics(y_valid, p),
            "fit_seconds": fit_seconds,
        }
        calibration[name] = calibration_diagnostics(y_valid, p)
        models[name]["evaluation_seconds"] = perf_counter() - evaluation_start
        probabilities[name] = p
    segments = {}
    for name, mask in history_masks(validation).items():
        segments[name] = {"rows": int(mask.sum()), "models": {
            model: probability_metrics(y_valid[mask], p[mask]) if mask.any() else None
            for model, p in probabilities.items()
        }}
    return {
        "protocol_version": PROTOCOL_VERSION, "dataset_schema": SCHEMA_VERSION,
        "dataset": str(Path(dataset)), "registry": REGISTRY_VERSION, "profile": PROFILE,
        "feature_count": len(core), "class_order": list(CLASSES),
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "runtime_versions": {"numpy": np.__version__, "pandas": pd.__version__, "sklearn": sklearn.__version__},
        "status": "PROVISIONAL RESEARCH RESULT", "ignored_rows": ignored,
        "final_test": {"locked": True, "from": FINAL_TEST_FROM.isoformat(), "evaluated": False},
        "train": period_report(train, intervals[0]), "validation": period_report(validation, intervals[1]),
        "data_quality": quality, "models": models, "calibration": calibration,
        "confidence_thresholds": confidence_table(y_valid, probabilities["core_logistic"]),
        "low_support_count": LOW_SUPPORT_COUNT,
        "core_vs_elo": core_value_delta(models["core_logistic"], models["elo_logistic"]),
        "delta_semantics": "All positive values favor CORE; accuracy CORE-Elo, losses Elo-CORE",
        "brier_convention": "mean(sum((p - one_hot(y))**2 across H/D/A)); range [0, 2]",
        "segment_criterion": "ML-002: cold/limited iff either home_prior_matches or away_prior_matches < 5; mature is complement",
        "segments": segments,
        "warnings": [ARCHIVE_WARNING, "Validation develops protocol; final test remains locked until protocol freeze.",
                     "low_support means n < 200; thresholds are diagnostics, never selected or optimized."],
        "elapsed_seconds": perf_counter() - started,
    }


def write_report(report, output):
    output = Path(output)
    if output.suffix != ".json":
        raise ValueError("Report output must have .json extension")
    payload = json.dumps(report, indent=2, sort_keys=True, allow_nan=False) + "\n"
    output.parent.mkdir(parents=True, exist_ok=True)
    with output.open("x", encoding="utf-8") as stream:
        stream.write(payload)


def console_report(report):
    def fmt(value):
        return "N/A" if value is None else f"{value:.4f}"

    lines = ["=" * 72, "MAGICSCORE GLOBAL 1X2 BASELINE", "=" * 72,
             report["status"], f"Protocol: {report['protocol_version']}",
             f"Dataset schema: {report['dataset_schema']}", f"Dataset: {report['dataset']}",
             f"Registry: {report['registry']}", f"Profile: {report['profile']}",
             f"Features: {report['feature_count']}"]
    for name in ("train", "validation"):
        part = report[name]
        lines.extend([name.upper(), f"Period: [{part['from_inclusive']}, {part['to_exclusive']})",
                      f"Observed: {part['min_kickoff']} .. {part['max_kickoff']}",
                      f"Rows: {part['rows']} | H/D/A: {part['support']}"])
    lines.extend(["MODEL COMPARISON", "MODEL                  ACC       BAL ACC   LOGLOSS   BRIER"])
    for name, metrics in report["models"].items():
        lines.append(f"{name:22s} " + "  ".join(f"{fmt(metrics.get(m)):>8s}" for m in
                                               ("accuracy", "balanced_accuracy", "log_loss", "brier")))
    lines.append("CORE vs ELO (positive = CORE better)")
    lines.extend(f"{key}: {value:+.6f}" for key, value in report["core_vs_elo"].items())
    lines.extend(["CONFIDENCE / COVERAGE", "threshold     n      coverage%   accuracy    mean_conf   low_support"])
    for row in report["confidence_thresholds"]:
        lines.append(f"{row['threshold']:.2f}      {row['predictions_count']:7d}    "
                     f"{row['coverage_percent']:8.3f}   {fmt(row['accuracy']):>8s}   "
                     f"{fmt(row['mean_confidence']):>8s}   {row['low_support']}")
    for model, diagnostics in report["calibration"].items():
        lines.extend([f"CALIBRATION {model} | ECE: {diagnostics['ece']:.6f}",
                      "bin          n      coverage    mean_conf   accuracy   gap"])
        for row in diagnostics["bins"]:
            lines.append(f"{row['lower']:.2f}-{row['upper']:.2f}  {row['count']:7d}   "
                         f"{row['coverage']:.4f}      {fmt(row['mean_confidence'])}     "
                         f"{fmt(row['accuracy'])}    {fmt(row['calibration_gap'])}")
    lines.extend(report["warnings"])
    return "\n".join(lines)
