"""ML-003C: descriptive audit of a validation-discovered, fixed candidate policy."""
from datetime import datetime, timezone
import hashlib
import json
import math

import numpy as np
import pandas as pd

from predictions.services import global_1x2_baseline as baseline

AUDIT_VERSION = "high_confidence_policy_audit_v1"
POLICY_NAME = "core_v1_conf075_candidate_v1"
# Deliberately not an argument: changing this constitutes a different research task.
THRESHOLD = 0.75
BAND_EDGES = (0.75, 0.80, 0.85, 0.90, 1.00)
BOUNDS = dict(train_from="2020-01-01", train_to="2023-12-31",
              validation_from="2024-01-01", validation_to="2024-12-31")
METADATA = ("tournament_id", "tournament_name", "home_team_id", "away_team_id",
            "home_team", "away_team")


def wilson(correct, n):
    """Nominal two-sided 95% binomial Wilson score interval (no continuity correction)."""
    if not 0 <= correct <= n:
        raise ValueError("Expected 0 <= correct <= n")
    if not n:
        return {"lower": None, "upper": None}
    z = 1.959963984540054
    p = correct / n
    denominator = 1 + z * z / n
    center = (p + z * z / (2 * n)) / denominator
    radius = z * math.sqrt(p * (1 - p) / n + z * z / (4 * n * n)) / denominator
    return {"lower": max(0.0, center - radius), "upper": min(1.0, center + radius)}


def attach_metadata(dataset, validation):
    """Align canonical CSV metadata by the validated source-row index, then verify IDs."""
    metadata = pd.read_csv(dataset, usecols=["match_id", *METADATA], dtype="string",
                           keep_default_na=False, encoding="utf-8-sig").loc[validation.index].copy()
    if metadata.match_id.map(int).tolist() != validation.match_id.tolist():
        raise ValueError("CSV metadata alignment changed")
    for column in METADATA:
        if column.endswith("_id"):
            if not metadata[column].str.fullmatch(r"[0-9]+").all():
                raise ValueError(f"Invalid canonical {column}")
            metadata[column] = metadata[column].map(int)
            if (metadata[column] <= 0).any():
                raise ValueError(f"Invalid canonical {column}")
        elif metadata[column].str.strip().eq("").any():
            raise ValueError(f"Missing canonical {column}")
    if metadata.home_team_id.eq(metadata.away_team_id).any():
        raise ValueError("Home and away canonical team IDs must differ")
    return validation.join(metadata[list(METADATA)])


def diagnostics(validation, core_probabilities, elo_probabilities):
    """All masks refer to this single, ordered validation prediction set."""
    p = baseline.validate_probabilities(core_probabilities)
    elo = baseline.validate_probabilities(elo_probabilities)
    if len(validation) != len(p) or len(p) != len(elo):
        raise ValueError("Prediction rows must align with validation")
    actual = validation.target_result.to_numpy()
    predicted = np.asarray(baseline.CLASSES)[p.argmax(axis=1)]
    confidence = p.max(axis=1)
    selected = confidence >= THRESHOLD
    correct = predicted == actual
    n = int(selected.sum())
    all_rows = np.ones(len(validation), dtype=bool)

    def stats(population, selection=None):
        mask = population & (selected if selection is None else selection)
        total, count = int(population.sum()), int(mask.sum())
        hits = int(correct[mask].sum())
        return dict(total_matches=total, selected=count, coverage=count / total if total else None,
                    correct=hits, incorrect=count-hits, accuracy=hits / count if count else None,
                    wilson_95=wilson(hits, count),
                    mean_confidence=float(confidence[mask].mean()) if count else None)

    overall = stats(all_rows)
    for name, operation in (("median", np.median), ("min", np.min), ("max", np.max)):
        overall[f"{name}_confidence"] = float(operation(confidence[selected])) if n else None
    stamps = pd.to_datetime(validation.start_timestamp, utc=True)
    monthly = []
    for month in range(1, 13):
        mask = (stamps.dt.month == month).to_numpy()
        monthly.append(dict(month=f"2024-{month:02d}", **stats(mask),
                            predicted_counts=baseline.distribution(predicted[mask & selected])))
    accuracies = [row["accuracy"] for row in monthly if row["selected"]]
    summary = dict(min_monthly_accuracy=min(accuracies) if accuracies else None,
                   max_monthly_accuracy=max(accuracies) if accuracies else None,
                   mean_monthly_accuracy_unweighted=float(np.mean(accuracies)) if accuracies else None,
                   weighted_annual_accuracy=overall["accuracy"],
                   months_ge_080=sum(a >= .80 for a in accuracies),
                   months_ge_075=sum(a >= .75 for a in accuracies),
                   months_lt_070=sum(a < .70 for a in accuracies),
                   months_selected_lt_200=sum(r["selected"] < 200 for r in monthly),
                   months_with_defined_accuracy=len(accuracies))
    quarterly = [dict(quarter=f"Q{q}", **stats((stamps.dt.quarter == q).to_numpy()))
                 for q in range(1, 5)]
    classes = {}
    for label in baseline.CLASSES:
        row = stats(all_rows, selected & (predicted == label))
        classes[label] = row | {"selected_count": row["selected"],
                                "share_of_selected": row["selected"] / n if n else None}
    matrix = [[int(np.sum(selected & (actual == a) & (predicted == b)))
               for b in baseline.CLASSES] for a in baseline.CLASSES]
    bands = []
    for lower, upper in zip(BAND_EDGES[:-1], BAND_EDGES[1:]):
        mask = selected & (confidence >= lower) & ((confidence <= upper) if upper == 1 else (confidence < upper))
        row = stats(all_rows, mask)
        bands.append(dict(lower=lower, upper=upper, upper_inclusive=upper == 1,
                          n=row["selected"], share=row["selected"] / n if n else None, **row,
                          calibration_gap=(row["accuracy"]-row["mean_confidence"]) if row["selected"] else None))

    def concentration(counts):
        ordered = sorted(counts, reverse=True)
        return {"represented": len(ordered),
                **{key: sum(ordered[:k]) / n if n else None for key, k in
                   (("largest_share", 1), ("top_5_share", 5), ("top_10_share", 10))}}

    competitions = []
    for tournament_id in sorted(validation.loc[selected, "tournament_id"].unique()):
        mask = validation.tournament_id.eq(tournament_id).to_numpy()
        row = stats(mask)
        competitions.append(dict(tournament_id=int(tournament_id),
                                 tournament_name=validation.loc[mask, "tournament_name"].iloc[0],
                                 **row, low_support=row["selected"] < 100))
    competitions.sort(key=lambda r: (-r["selected"], r["tournament_id"]))
    involvement = {}
    for side in ("home", "away"):
        for team_id, name in validation.loc[selected, [f"{side}_team_id", f"{side}_team"]].itertuples(index=False, name=None):
            entry = involvement.setdefault(int(team_id), dict(team_id=int(team_id), team_name=name,
                                                             selected_match_count=0))
            entry["selected_match_count"] += 1
    teams = sorted(involvement.values(), key=lambda r: (-r["selected_match_count"], r["team_id"]))
    for row in teams:
        row["share_of_selected"] = row["selected_match_count"] / n
    errors = []
    incorrect = overall["incorrect"]
    for predicted_label, actual_label in (("H", "D"), ("H", "A"), ("A", "D"), ("A", "H"), ("D", "H"), ("D", "A")):
        count = int(np.sum(selected & (predicted == predicted_label) & (actual == actual_label)))
        errors.append(dict(predicted=predicted_label, actual=actual_label, count=count,
                           share_of_errors=count / incorrect if incorrect else None))
    elo_predicted = np.asarray(baseline.CLASSES)[elo.argmax(axis=1)]
    elo_accuracy = float(np.mean(elo_predicted[selected] == actual[selected])) if n else None
    ids = validation.loc[selected, "match_id"].tolist()
    return dict(overall=overall, monthly=monthly, monthly_summary=summary, quarterly=quarterly,
                predicted_classes=classes, actual_classes=baseline.distribution(actual[selected]),
                selected_confusion_matrix=matrix, selected_support=baseline.distribution(actual[selected]),
                confidence_bands=bands,
                competitions=dict(top_20=competitions[:20], concentration=concentration([r["selected"] for r in competitions])),
                teams=dict(top_20=teams[:20], concentration=concentration([r["selected_match_count"] for r in teams]),
                           total_involvements=sum(r["selected_match_count"] for r in teams)),
                history_segments={name: stats(mask) for name, mask in baseline.history_masks(validation).items()},
                elo_same_selection=dict(selected=n, selection="CORE max probability >= 0.75 only",
                                        selected_match_ids_sha256=hashlib.sha256(
                                            "\n".join(map(str, ids)).encode("ascii")).hexdigest(),
                                        core_accuracy=overall["accuracy"], elo_accuracy=elo_accuracy,
                                        delta_accuracy=overall["accuracy"]-elo_accuracy if n else None),
                calibration=dict(mean_confidence=overall["mean_confidence"], actual_accuracy=overall["accuracy"],
                                 calibration_gap=overall["accuracy"]-overall["mean_confidence"] if n else None,
                                 bands=bands), errors=dict(total_errors=incorrect, types=errors))


def audit(dataset, *, train_from, train_to, validation_from, validation_to, progress=None):
    bounds = dict(train_from=train_from, train_to=train_to,
                  validation_from=validation_from, validation_to=validation_to)
    intervals = baseline.date_intervals(**bounds)
    if bounds != BOUNDS:
        raise ValueError("ML-003C requires TRAIN 2020-2023 and full VALIDATION 2024")
    core, elo = baseline.feature_sets()
    train, validation, ignored = baseline.load_splits(dataset, intervals, core)
    validation = attach_metadata(dataset, validation)
    quality = {"train": baseline.data_quality(train, core), "validation": baseline.data_quality(validation, core)}
    if quality["train"]["all_null_features"]:
        raise ValueError("All-null train features (no columns dropped): " + ", ".join(quality["train"]["all_null_features"]))
    probabilities = {}
    for name, features in (("elo_logistic", elo), ("core_logistic", core)):
        _, p, _, _ = baseline.fit_probabilities(train, validation, features, name, progress)
        p.setflags(write=False)
        probabilities[name] = p
    return dict(audit_version=AUDIT_VERSION, status="CANDIDATE_POLICY_ROBUSTNESS_AUDIT",
                protocol_version=baseline.PROTOCOL_VERSION, dataset_schema=baseline.SCHEMA_VERSION,
                registry=baseline.REGISTRY_VERSION, profile=baseline.PROFILE, model="logistic_core_v1",
                methodology_version=baseline.METHODOLOGY_VERSION, parameters=dict(baseline.LOGISTIC_PARAMETERS),
                features=list(core), feature_count=len(core), elo_features=list(elo),
                history_criterion="ML-002/003B: cold iff either prior-match count < 5; mature is complement",
                dataset=str(dataset), generated_at=datetime.now(timezone.utc).isoformat(),
                runtime_versions=dict(numpy=np.__version__, pandas=pd.__version__, sklearn=baseline.sklearn.__version__),
                policy=dict(name=POLICY_NAME, threshold=THRESHOLD, condition="max predicted probability >= threshold"),
                train=baseline.period_report(train, intervals[0]), validation=baseline.period_report(validation, intervals[1]),
                ignored_rows=ignored, data_quality=quality, class_order=list(baseline.CLASSES),
                final_test=dict(locked=True, evaluated=False, **{"from": "2025-01-01"}),
                **diagnostics(validation, probabilities["core_logistic"], probabilities["elo_logistic"]),
                warnings=["0.75 was discovered on validation-2024; this is not an independent confirmation of 80% accuracy.",
                          "No threshold tuning, calibration fitting, exclusions, or production-readiness decision.",
                          "Wilson 95% intervals are nominal binomial intervals; football matches are not perfectly independent.",
                          "Competition selected < 100 is low support; do not infer tournament performance from small samples.",
                          "Team concentration sums involvement / selected matches; top-k shares can exceed 100%.",
                          "Empty selections have null accuracy/CI; monthly accuracy summary uses defined months only.",
                          "Calibration gap = actual accuracy - mean confidence; negative means overconfidence.",
                          "2025 remains locked; review then freeze before a single final holdout evaluation.",
                          baseline.ARCHIVE_WARNING])


def console_report(report):
    def fmt(value):
        return "N/A" if value is None else f"{value:.4f}"

    def line(label, row):
        ci = row["wilson_95"]
        return (f"{label:16} {row['selected']:7d} {fmt(row['coverage']):>9} "
                f"{fmt(row['accuracy']):>9} [{fmt(ci['lower'])}, {fmt(ci['upper'])}] "
                f"{fmt(row['mean_confidence'])}")

    lines = ["MAGICSCORE HIGH-CONFIDENCE ROBUSTNESS AUDIT", report["status"],
             "Candidate policy: CORE V1 confidence >= 0.75", "OVERALL",
             "Group                  N  Coverage  Accuracy  95% CI             Mean confidence",
             line("ALL", report["overall"])]
    for title, key, label in (("MONTHLY", "monthly", "month"), ("QUARTERLY", "quarterly", "quarter")):
        lines.append(title)
        lines.extend(line(row[label], row) for row in report[key])
    lines.append("PREDICTED CLASS")
    lines.extend(line(label, report["predicted_classes"][label]) for label in baseline.CLASSES)
    lines.append("CONFIDENCE BANDS")
    lines.extend(line(f"{r['lower']:.2f}-{r['upper']:.2f}", r) for r in report["confidence_bands"])
    for title, key in (("COMPETITION CONCENTRATION", "competitions"), ("TEAM CONCENTRATION", "teams")):
        lines.extend([title, json.dumps(report[key]["concentration"], allow_nan=False)])
    lines.append("HISTORY SEGMENTS")
    lines.extend(line(name, row) for name, row in report["history_segments"].items())
    lines.extend(["CORE vs ELO ON SAME SELECTED MATCHES", json.dumps(report["elo_same_selection"]), "ERROR TYPES"])
    lines.extend(f"{r['predicted']} -> {r['actual']}: {r['count']} ({fmt(r['share_of_errors'])})"
                 for r in report["errors"]["types"])
    lines.extend(report["warnings"])
    return "\n".join(lines)
