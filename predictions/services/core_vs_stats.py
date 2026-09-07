"""ML-004A information-layer comparison, using the exact ML-003B estimator."""
from datetime import datetime, timezone
import hashlib
import json
from time import perf_counter
import sys

import numpy as np
import pandas as pd

from predictions.services import global_1x2_baseline as baseline
from predictions.services.feature_registry import COLUMN_REGISTRY, get_feature_profile, validate_feature_columns
from predictions.services.high_confidence_policy_audit import BAND_EDGES, BOUNDS, THRESHOLD, wilson

PROTOCOL_VERSION = "core_vs_stats_experiment_v1"


def profiles():
    result = {name: validate_feature_columns(get_feature_profile(name))
              for name in ("core_v1", "core_stats_v1")}
    for name, count, layers in (("core_v1", 130, {"core"}),
                                ("core_stats_v1", 514, {"core", "statistics"})):
        specs = [COLUMN_REGISTRY[n] for n in result[name]]
        if len(specs) != count or {s.layer for s in specs} != layers or any(s.role != "feature" for s in specs):
            raise ValueError(f"ML-004A registry contract blocker: {name}")
    if tuple(n for n in result["core_stats_v1"] if COLUMN_REGISTRY[n].layer == "core") != result["core_v1"]:
        raise ValueError("ML-004A CORE membership/order changed")
    return result


def preflight_dates(dataset, intervals):
    """Read timestamp metadata only; reject unbounded CSV before any feature/target read."""
    with pd.read_csv(dataset, usecols=["start_timestamp"], dtype="string", chunksize=10000) as reader:
        for chunk in reader:
            stamps = chunk.start_timestamp
            if stamps.isna().any() or not stamps.str.contains(r"(?:Z|[+-]\d{2}:\d{2})$", regex=True).all():
                raise ValueError("Kickoffs must be valid timezone-aware ISO timestamps")
            stamps = pd.to_datetime(stamps, format="ISO8601", utc=True, errors="raise")
            if stamps.isna().any() or not ((stamps >= intervals[0][0]) & (stamps < intervals[1][1])).all():
                raise ValueError("ML-004A requires a bounded 2020-2024 CSV; 2025 final test is locked")


def stats_quality(frame, stats):
    # One column at a time: avoid a second 384-column matrix and missingness mask.
    any_missing = np.zeros(len(frame), dtype=bool)
    all_missing = np.ones(len(frame), dtype=bool)
    measurements_missing = np.ones(len(frame), dtype=bool)
    missing, constants = {}, []
    for name in stats:
        mask = frame[name].isna().to_numpy()
        any_missing |= mask
        all_missing &= mask
        if COLUMN_REGISTRY[name].group == "statistics":
            measurements_missing &= mask
        missing[name] = float(mask.mean())
        if frame[name].nunique(dropna=True) == 1:
            constants.append(name)
    return dict(rows=len(frame), rows_with_any_missing_stats_feature=int(any_missing.sum()),
                rows_with_all_stats_features_null=int(all_missing.sum()),
                rows_with_all_stats_features_unavailable=int(measurements_missing.sum()),
                unavailable_definition="All registered statistics measurements null; coverage counts may be zero",
                all_null_stats_features=[n for n in stats if missing[n] == 1],
                constant_stats_features=constants,
                top_30_missingness=[dict(feature=n, missing_fraction=missing[n])
                                    for n in sorted(stats, key=lambda n: (-missing[n], n))[:30]])


def identity(ids):
    return dict(count=len(ids), match_ids_sha256=hashlib.sha256(
        "\n".join(map(str, ids)).encode("ascii")).hexdigest())


def selection_metrics(y, p, mask):
    count = int(mask.sum())
    metrics = baseline.probability_metrics(y[mask], p[mask]) if count else {}
    hits = int(np.sum(np.asarray(baseline.CLASSES)[p[mask].argmax(axis=1)] == y[mask]))
    mean = metrics.get("mean_max_probability")
    accuracy = metrics.get("accuracy")
    return dict(n=count, coverage=count / len(y), accuracy=accuracy,
                mean_confidence=mean, wilson_95=wilson(hits, count),
                calibration_gap=accuracy-mean if count else None,
                low_support=count < baseline.LOW_SUPPORT_COUNT, metrics=metrics)


def diagnostics(validation, probabilities):
    y = validation.target_result.to_numpy()
    policies, same, calibration, classes = {}, {}, {}, {}
    for name, p in probabilities.items():
        p = baseline.validate_probabilities(p)
        if len(p) != len(y):
            raise ValueError("Prediction rows must align with validation")
        mask = p.max(axis=1) >= THRESHOLD
        policies[name] = selection_metrics(y, p, mask)
        ids = identity(validation.loc[mask, "match_id"].tolist())
        same[name + "_selected"] = dict(selection_identity=ids, models={
            other: dict(selection_identity=dict(ids), **selection_metrics(y, other_p, mask))
            for other, other_p in probabilities.items()})
        calibration[name] = baseline.calibration_diagnostics(y, p)
        calibration[name]["confidence_bands"] = [dict(lower=lower, upper=upper, upper_inclusive=upper == 1,
            **selection_metrics(y, p, (p.max(axis=1) >= lower) &
                                ((p.max(axis=1) <= upper) if upper == 1 else (p.max(axis=1) < upper))))
            for lower, upper in zip(BAND_EDGES[:-1], BAND_EDGES[1:])]
        predicted = np.asarray(baseline.CLASSES)[p.argmax(axis=1)]
        cm = baseline.classification_metrics(y, predicted)
        cm["per_class_precision"] = {c: float(np.mean(y[predicted == c] == c)) if (predicted == c).any() else None
                                     for c in baseline.CLASSES}
        cm["candidate_predicted_class_distribution"] = baseline.distribution(predicted[mask])
        classes[name] = cm
    core, stats = policies["core_v1"], policies["core_stats_v1"]
    policies["comparison"] = dict(selected_count_delta=stats["n"]-core["n"],
        coverage_delta=stats["coverage"]-core["coverage"],
        accuracy_delta=stats["accuracy"]-core["accuracy"] if stats["n"] and core["n"] else None)
    policies["threshold"] = THRESHOLD
    segments = baseline.history_masks(validation)
    counts = [n for n in profiles()["core_stats_v1"]
              if COLUMN_REGISTRY[n].layer == "statistics" and COLUMN_REGISTRY[n].group == "coverage"]
    available = np.zeros(len(validation), dtype=bool)
    for name in counts:
        values = validation[name].to_numpy()
        if not np.isfinite(values).all() or (values < 0).any() or (values != np.floor(values)).any():
            raise ValueError(f"Invalid registered statistics coverage count: {name}")
        available |= values > 0
    segments.update(stats_history_available=available, stats_history_unavailable=~available)
    history = {segment: dict(rows=int(mask.sum()), models={name:
        selection_metrics(y, p, mask) for name, p in probabilities.items()}) for segment, mask in segments.items()}
    return dict(candidate_policy_075=policies, same_selection=same, calibration=calibration,
                class_diagnostics=classes, history_segments=history,
                confidence_thresholds=baseline.confidence_table(y, probabilities["core_stats_v1"]))


def compare(dataset, *, train_from=BOUNDS["train_from"], train_to=BOUNDS["train_to"],
            validation_from=BOUNDS["validation_from"], validation_to=BOUNDS["validation_to"], progress=None):
    started = perf_counter()
    bounds = dict(train_from=train_from, train_to=train_to, validation_from=validation_from, validation_to=validation_to)
    intervals = baseline.date_intervals(**bounds)
    if bounds != BOUNDS:
        raise ValueError("ML-004A requires TRAIN 2020-2023 and full VALIDATION 2024")
    features = profiles()
    stats = tuple(n for n in features["core_stats_v1"] if COLUMN_REGISTRY[n].layer == "statistics")
    load_start = perf_counter()
    baseline.validate_csv_header(dataset, "core_stats_v1", strict=True)
    preflight_dates(dataset, intervals)
    train, validation, ignored = baseline.load_splits(dataset, intervals, features["core_stats_v1"],
                                                     profile="core_stats_v1", numeric_read=True)
    load_seconds = perf_counter()-load_start
    missingness = {name: stats_quality(frame, stats) for name, frame in (("train", train), ("validation", validation))}
    if progress:
        progress("STATISTICS MISSINGNESS\n" + json.dumps(missingness, allow_nan=False))
    nulls = [n for n in features["core_stats_v1"] if train[n].isna().all()]
    if nulls:
        raise ValueError("All-null train features (no columns dropped): " + ", ".join(nulls))
    for frame in (train, validation):
        for name in stats:
            if COLUMN_REGISTRY[name].group == "coverage":
                values = frame[name].to_numpy()
                if not np.isfinite(values).all() or (values < 0).any() or (values != np.floor(values)).any():
                    raise ValueError(f"Invalid registered statistics coverage count: {name}")
    models, probabilities, runtime = {}, {}, dict(csv_load_seconds=load_seconds, feature_dtype="float64")
    for name, columns in features.items():
        pipeline, p, fit_seconds, evaluation_start = baseline.fit_probabilities(train, validation, columns, name, progress)
        if pipeline.named_steps["scaler"].n_features_in_ != len(columns):
            raise ValueError("Feature dropped during preprocessing")
        models[name] = dict(feature_count=len(columns), features=list(columns),
            methodology_version=baseline.METHODOLOGY_VERSION, parameters=dict(baseline.LOGISTIC_PARAMETERS),
            iterations=pipeline.named_steps["classifier"].n_iter_.tolist(),
            **baseline.probability_metrics(validation.target_result.to_numpy(), p),
            ece=baseline.calibration_diagnostics(validation.target_result.to_numpy(), p)["ece"])
        runtime[name] = dict(preprocessing_fit_seconds=fit_seconds, evaluation_seconds=perf_counter()-evaluation_start)
        p.setflags(write=False)
        probabilities[name] = p
        del pipeline
    evaluation_start = perf_counter()
    results = diagnostics(validation, probabilities)
    runtime["diagnostics_seconds"] = perf_counter()-evaluation_start
    runtime["evaluation_seconds"] = runtime["diagnostics_seconds"] + sum(runtime[n]["evaluation_seconds"] for n in features)
    runtime["total_seconds"] = perf_counter()-started
    try:
        import resource
        runtime["process_peak_rss_mib"] = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss / (1024**2 if sys.platform == "darwin" else 1024)
    except ImportError:
        runtime["process_peak_rss_mib"] = None
    delta = baseline.core_value_delta(models["core_stats_v1"], models["core_v1"])
    delta.update(ece_delta=models["core_stats_v1"]["ece"]-models["core_v1"]["ece"],
                 direction="STATS minus CORE for accuracy/balanced accuracy/ECE; negative ECE delta is better. Loss/Brier: CORE minus STATS; positive improvement is better.")
    return dict(protocol_version=PROTOCOL_VERSION, dataset_schema=baseline.SCHEMA_VERSION,
        registry=baseline.REGISTRY_VERSION, dataset=str(dataset), status="PROVISIONAL_RESEARCH_RESULT",
        generated_at=datetime.now(timezone.utc).isoformat(), class_order=list(baseline.CLASSES),
        registry_validation=dict(statistics_count=len(stats), xg_count=0, metadata_count=0, target_count=0),
        runtime_versions=dict(numpy=np.__version__, pandas=pd.__version__, sklearn=baseline.sklearn.__version__),
        train=baseline.period_report(train, intervals[0]) | identity(train.match_id.tolist()),
        validation=baseline.period_report(validation, intervals[1]) | identity(validation.match_id.tolist()),
        ignored_rows=ignored, final_test=dict(locked=True, evaluated=False, features_read=False),
        models=models, global_comparison=delta, missingness=missingness, runtime=runtime, **results,
        identity_convention="SHA256 of newline-separated match IDs, no trailing newline; UTC kickoff then ID order",
        history_criterion="ML-003B: cold iff either prior-match count <5; mature is complement",
        stats_history_criterion="Any registered statistics coverage count >0; unavailable iff all counts zero",
        warnings=[baseline.ARCHIVE_WARNING, "0.75 fixed before ML-004A; no threshold/model selection or calibration fitting.",
                  "Wilson intervals are nominal binomial intervals; matches are not independent.",
                  "Calibration gap = accuracy - confidence; negative means overconfidence. ECE lower is better.",
                  "Coverage is a fraction except confidence_thresholds.coverage_percent. Low support means n < 200.",
                  "Peak RSS is process lifetime high-water mark. Float64 preserves ML-003B numerical methodology.",
                  "2025 remains locked. Preserve dataset and export sidecar; archive backfill makes results provisional."])


def console_report(report):
    def fmt(value):
        return "N/A" if value is None else f"{value:.4f}"
    labels = {"core_v1": "CORE", "core_stats_v1": "CORE+STATS"}
    lines = ["MAGICSCORE CORE vs STATS", report["status"]]
    for name in ("train", "validation"):
        row = report[name]
        lines.append(f"{name.upper()} [{row['from_inclusive']}, {row['to_exclusive']}) n={row['rows']}")
    lines.append("PROFILE                 FEATURES")
    lines.extend(f"{labels[n]:23} {m['feature_count']}" for n, m in report["models"].items())
    lines.append("MODEL             ACC   BAL ACC   LOGLOSS   BRIER   ECE")
    lines.extend(f"{labels[n]:16} " + "  ".join(fmt(m[k]) for k in ("accuracy", "balanced_accuracy", "log_loss", "brier", "ece"))
                 for n, m in report["models"].items())
    lines.extend(["STATS VALUE", json.dumps(report["global_comparison"]), "CONF >= 0.75",
                  "MODEL          N      COVERAGE    ACCURACY    CI"])
    for name in labels:
        row = report["candidate_policy_075"][name]
        lines.append(f"{labels[name]:12} {row['n']:7} {fmt(row['coverage'])} {fmt(row['accuracy'])} "
                     f"[{fmt(row['wilson_95']['lower'])}, {fmt(row['wilson_95']['upper'])}]")
    lines.extend(["CORE+STATS FIXED CONFIDENCE TABLE", "THRESHOLD       N   COVERAGE%   ACC   BAL ACC   MEAN CONF   LOW SUPPORT"])
    for row in report["confidence_thresholds"]:
        lines.append(f"{row['threshold']:.2f} {row['predictions_count']:12} {row['coverage_percent']:10.3f} "
                     f"{fmt(row['accuracy'])} {fmt(row['balanced_accuracy'])} "
                     f"{fmt(row['mean_confidence'])} {row['low_support']}")
    lines.append("SAME-SELECTION")
    for name, row in report["same_selection"].items():
        lines.append(f"{name}: {row['selection_identity']}")
        lines.extend(f"  {labels[n]} accuracy={fmt(m['accuracy'])}" for n, m in row["models"].items())
    lines.append("CALIBRATION (gap = accuracy - confidence)")
    for name, row in report["calibration"].items():
        lines.append(f"{labels[name]} ECE={fmt(row['ece'])}")
        lines.extend(f"  {b['lower']:.2f}-{b['upper']:.2f} n={b['n']} acc={fmt(b['accuracy'])} "
                     f"confidence={fmt(b['mean_confidence'])} gap={fmt(b['calibration_gap'])}" for b in row["confidence_bands"])
    lines.extend(["RUNTIME", json.dumps(report["runtime"]), *report["warnings"]])
    return "\n".join(lines)
