"""ML-004B fixed ablation and paired selection audit; CSV only, no persistence."""
from datetime import datetime, timezone
from time import perf_counter
import json
import sys

import numpy as np
from scipy.stats import binomtest

from predictions.services import core_vs_stats as previous
from predictions.services import global_1x2_baseline as baseline
from predictions.services.feature_registry import COLUMN_REGISTRY, validate_feature_columns
from predictions.services.high_confidence_policy_audit import BOUNDS, THRESHOLD, wilson

LABELS = dict(core="CORE", values="CORE+VALUES", coverage="CORE+COVERAGE", full="CORE+FULL STATS")


def feature_sets():
    registered = previous.profiles()
    full = registered["core_stats_v1"]
    stats = {n for n in full if COLUMN_REGISTRY[n].layer == "statistics"}
    # Authoritative registry construction assigns averages to statistics and counts
    # to coverage. No suffix/substring inference, and no profile changes.
    parts = {key: tuple(n for n in full if n in stats and COLUMN_REGISTRY[n].group == group)
             for key, group in (("values", "statistics"), ("coverage", "coverage"))}
    if (len(parts["values"]) != 192 or len(parts["coverage"]) != 192
            or set(parts["values"]) & set(parts["coverage"])
            or set(parts["values"]) | set(parts["coverage"]) != stats):
        raise ValueError("ML-004B statistics semantic decomposition contract changed")
    return dict(core=registered["core_v1"], **{
        key: validate_feature_columns(n for n in full if COLUMN_REGISTRY[n].layer == "core" or n in part)
        for key, part in parts.items()}, full=full)


def stats_available(frame):
    counts = [n for n in feature_sets()["coverage"] if COLUMN_REGISTRY[n].layer == "statistics"]
    available = np.zeros(len(frame), dtype=bool)
    for name in counts:
        values = frame[name].to_numpy()
        if not np.isfinite(values).all() or (values < 0).any() or (values != np.floor(values)).any():
            raise ValueError(f"Invalid registered statistics coverage count: {name}")
        available |= values > 0
    return available


def metrics(y, p):
    if not len(y):
        return dict(n=0, **{k: None for k in ("accuracy", "balanced_accuracy", "log_loss", "brier", "ece")})
    return dict(n=len(y), **baseline.probability_metrics(y, p),
                ece=baseline.calibration_diagnostics(y, p)["ece"])


def policy(y, p):
    selected = p.max(axis=1) >= THRESHOLD
    predicted = np.asarray(baseline.CLASSES)[p.argmax(axis=1)]
    n = int(selected.sum())
    return dict(n=n, coverage=n/len(y) if len(y) else None,
                accuracy=float(np.mean(predicted[selected] == y[selected])) if n else None,
                wilson_95=wilson(int(np.sum(predicted[selected] == y[selected])), n),
                mean_confidence=float(p[selected].max(axis=1).mean()) if n else None,
                predicted=baseline.distribution(predicted[selected]), actual=baseline.distribution(y[selected]))


def draw_diagnostic(y, p):
    predicted = np.asarray(baseline.CLASSES)[p.argmax(axis=1)]
    draw = predicted == "D"
    confidence = p.max(axis=1)
    hits = int(np.sum(draw & (y == "D")))
    return dict(predicted_D_count=int(draw.sum()), predicted_D_share=float(draw.mean()),
                precision=hits/int(draw.sum()) if draw.any() else None,
                recall=hits/int(np.sum(y == "D")) if (y == "D").any() else None,
                max_confidence=float(confidence[draw].max()) if draw.any() else None,
                count_ge_050=int(np.sum(draw & (confidence >= .50))),
                count_ge_075=int(np.sum(draw & (confidence >= THRESHOLD))))


def paired(y, core, other):
    a = core.argmax(axis=1) == baseline.label_indices(y)
    d = other.argmax(axis=1) == baseline.label_indices(y)
    b, c = int(np.sum(a & ~d)), int(np.sum(~a & d))
    return dict(both_correct=int(np.sum(a & d)), core_correct_stats_wrong=b,
                core_wrong_stats_correct=c, both_wrong=int(np.sum(~a & ~d)),
                b=b, c=c, difference_c_minus_b=c-b,
                exact_two_sided_p_value=float(binomtest(b, b+c, .5).pvalue) if b+c else 1.,
                interpretation="Research diagnostic, not proof of production superiority; matches may be dependent")


def selection_audit(validation, core, stats):
    y = validation.target_result.to_numpy()
    cc, sc = core.max(axis=1), stats.max(axis=1)
    cm, sm = cc >= THRESHOLD, sc >= THRESHOLD
    masks = dict(intersection=cm & sm, core_only=cm & ~sm, stats_only=sm & ~cm)
    union = int(np.sum(cm | sm))
    intersection = int(masks["intersection"].sum())
    overlap = dict(core_selected=int(cm.sum()), stats_selected=int(sm.sum()), union=union,
                   intersection=intersection, core_only=int(masks["core_only"].sum()),
                   stats_only=int(masks["stats_only"].sum()), jaccard=intersection/union if union else None,
                   intersection_core_share=intersection/int(cm.sum()) if cm.any() else None,
                   intersection_stats_share=intersection/int(sm.sum()) if sm.any() else None)
    cp, sp = core.argmax(axis=1), stats.argmax(axis=1)
    quality = {name: dict(n=int(mask.sum()),
        identity=previous.identity(validation.loc[mask, "match_id"].tolist()),
        core_accuracy=float(np.mean(cp[mask] == baseline.label_indices(y[mask]))) if mask.any() else None,
        stats_accuracy=float(np.mean(sp[mask] == baseline.label_indices(y[mask]))) if mask.any() else None,
        mean_core_confidence=float(cc[mask].mean()) if mask.any() else None,
        mean_stats_confidence=float(sc[mask].mean()) if mask.any() else None,
        actual=baseline.distribution(y[mask])) for name, mask in masks.items()}
    same = cp == sp
    transitions = {a: {b: int(np.sum((cp == i) & (sp == j))) for j, b in enumerate(baseline.CLASSES) if i != j}
                   for i, a in enumerate(baseline.CLASSES)}
    movement = sc-cc
    confidence = dict(mean=float(movement.mean()), median=float(np.median(movement)),
                      **{f"p{q:02}": float(np.percentile(movement, q)) for q in (5, 25, 75, 95)},
                      upward_crossings=int(np.sum(~cm & sm)), downward_crossings=int(np.sum(cm & ~sm)))
    probability = {name: dict(n=int(mask.sum()), mean_absolute_change={
        c: float(np.abs(stats[mask, i]-core[mask, i]).mean()) if mask.any() else None
        for i, c in enumerate(baseline.CLASSES)}) for name, mask in (("same", same), ("changed", ~same))}
    return dict(selection_overlap=overlap, churn_quality=quality,
                hard_prediction_agreement=dict(same_count=int(same.sum()), same_share=float(same.mean()),
                    different_count=int((~same).sum()), different_share=float((~same).mean()), transitions=transitions),
                confidence_movement=confidence, probability_movement=probability)


def deltas(candidate, reference):
    result = {}
    for key in ("accuracy", "balanced_accuracy", "log_loss", "brier", "ece", "mean_max_probability", "median_max_probability"):
        a, b = candidate.get(key), reference.get(key)
        loss = key in ("log_loss", "brier", "ece")
        result[key + ("_improvement" if loss else "_delta")] = (b-a if loss else a-b) if a is not None and b is not None else None
    result["predicted_count_delta"] = {c: candidate["predicted_class_distribution"][c]-reference["predicted_class_distribution"][c] for c in baseline.CLASSES}
    return result


def compare(dataset, *, progress=None):
    started = perf_counter()
    features = feature_sets()
    intervals = baseline.date_intervals(**BOUNDS)
    load_start = perf_counter()
    baseline.validate_csv_header(dataset, "core_stats_v1", strict=True)
    previous.preflight_dates(dataset, intervals)
    train, validation, ignored = baseline.load_splits(dataset, intervals, features["full"], profile="core_stats_v1", numeric_read=True)
    runtime = dict(csv_load_seconds=perf_counter()-load_start)
    nulls = [n for n in features["full"] if train[n].isna().all()]
    if nulls:
        raise ValueError("All-null train features (no columns dropped): " + ", ".join(nulls))
    stats_available(train)
    available = stats_available(validation)
    y = validation.target_result.to_numpy()
    models, probabilities, policies, segments, draws = {}, {}, {}, {}, {}
    for name, columns in features.items():
        pipeline, p, fit_seconds, evaluation_start = baseline.fit_probabilities(train, validation, columns, name, progress)
        if pipeline.named_steps["scaler"].n_features_in_ != len(columns):
            raise ValueError("Feature dropped during preprocessing")
        models[name] = dict(feature_count=len(columns), features=list(columns),
            parameters=dict(baseline.LOGISTIC_PARAMETERS), methodology_version=baseline.METHODOLOGY_VERSION,
            iterations=pipeline.named_steps["classifier"].n_iter_.tolist(), **metrics(y, p))
        policies[name] = policy(y, p)
        segments[name] = {label: dict(**metrics(y[mask], p[mask]), fixed_075=policy(y[mask], p[mask]))
                          for label, mask in (("stats_history_available", available), ("stats_history_unavailable", ~available))}
        draws[name] = draw_diagnostic(y, p)
        runtime[name] = dict(feature_count=len(columns), fit_seconds=fit_seconds, evaluation_seconds=perf_counter()-evaluation_start)
        probabilities[name] = p
        del pipeline
    diagnostic_start = perf_counter()
    audit = selection_audit(validation, probabilities["core"], probabilities["full"])
    paired_results = {name: paired(y, probabilities["core"], probabilities[name]) for name in ("values", "coverage", "full")}
    incremental = dict(versus_core={name: deltas(model, models["core"]) for name, model in models.items()},
        full_versus_values=deltas(models["full"], models["values"]),
        full_versus_coverage=deltas(models["full"], models["coverage"]))
    # Best component is metric-specific, not an automatic model/policy winner.
    incremental["full_over_best_single_component"] = {k: min(incremental["full_versus_values"][k], incremental["full_versus_coverage"][k])
        if incremental["full_versus_values"][k] is not None and incremental["full_versus_coverage"][k] is not None else None
        for k in ("accuracy_delta", "balanced_accuracy_delta", "log_loss_improvement", "brier_improvement", "ece_improvement")}
    runtime["paired_and_churn_seconds"] = perf_counter()-diagnostic_start
    runtime["total_seconds"] = perf_counter()-started
    import resource
    runtime["process_peak_rss_mib"] = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss / (1024**2 if sys.platform == "darwin" else 1024)
    return dict(protocol_version="ml004b_stats_value_decomposition_v1", status="PROVISIONAL_RESEARCH_RESULT",
        generated_at=datetime.now(timezone.utc).isoformat(), dataset=str(dataset),
        dataset_schema=baseline.SCHEMA_VERSION, registry=baseline.REGISTRY_VERSION,
        class_order=list(baseline.CLASSES), threshold=THRESHOLD,
        semantic_counts=dict(statistics_measurement=192, statistics_coverage=192),
        train=baseline.period_report(train, intervals[0]) | previous.identity(train.match_id.tolist()),
        validation=baseline.period_report(validation, intervals[1]) | previous.identity(validation.match_id.tolist()),
        ignored_rows=ignored, final_test=dict(locked=True, evaluated=False, features_read=False),
        models=models, fixed_075=policies, stats_availability=segments, draw_diagnostics=draws,
        incremental_value=incremental, paired_correctness=paired_results, runtime=runtime, **audit,
        runtime_versions=dict(numpy=np.__version__, pandas=previous.pd.__version__, sklearn=baseline.sklearn.__version__),
        identity_convention="SHA256 of newline-separated match IDs, no trailing newline; UTC kickoff then ID order",
        stats_history_criterion="ML-004A: any registered statistics coverage count >0",
        interpretation=["Positive loss/Brier/ECE improvement is better; other deltas are candidate minus reference.",
            "Best single component is metric-specific; no automatic winner or policy change.",
            "VALUES still encode missingness through train-median imputation; ablation is not causal attribution.",
            "Inspect fixed_075 within availability segments to attribute selected support to actual stats history.",
            "Wilson intervals are nominal; matches may be dependent. Peak RSS is process lifetime high-water mark.",
            baseline.ARCHIVE_WARNING])


def console_report(report):
    def fmt(value):
        return "N/A" if value is None else f"{value:.6f}"
    lines = ["MAGICSCORE STATS VALUE DECOMPOSITION", report["status"], "MODEL              FEATURES  ACC   LOGLOSS   BRIER   ECE"]
    for name, model in report["models"].items():
        lines.append(f"{LABELS[name]:18} {model['feature_count']:4} " + " ".join(fmt(model[k]) for k in ("accuracy", "log_loss", "brier", "ece")))
    lines.extend(["FIXED CONF >= 0.75", "MODEL              N   COVERAGE   ACCURACY   CI"])
    for name, row in report["fixed_075"].items():
        lines.append(f"{LABELS[name]:18} {row['n']} {fmt(row['coverage'])} {fmt(row['accuracy'])} "
                     f"[{fmt(row['wilson_95']['lower'])}, {fmt(row['wilson_95']['upper'])}]")
    for title, key in (("INCREMENTAL VALUE", "incremental_value"), ("SELECTION CHURN", "selection_overlap"),
                       ("CHURN QUALITY", "churn_quality"), ("PAIRED CORRECTNESS", "paired_correctness"),
                       ("DRAW DIAGNOSTIC", "draw_diagnostics"), ("COMPUTE COST", "runtime")):
        lines.append(title)
        lines.extend(f"{name}: {json.dumps(value, allow_nan=False)}" for name, value in report[key].items())
    lines.append("STATS AVAILABLE / UNAVAILABLE")
    for name, segments in report["stats_availability"].items():
        for segment, row in segments.items():
            selected = row["fixed_075"]
            lines.append(f"{LABELS[name]} {segment}: n={row['n']} acc={fmt(row['accuracy'])} "
                         f"selected={selected['n']} coverage={fmt(selected['coverage'])} "
                         f"acc075={fmt(selected['accuracy'])} CI={selected['wilson_95']} confidence={fmt(selected['mean_confidence'])}")
    lines.extend(report["interpretation"])
    return "\n".join(lines)
