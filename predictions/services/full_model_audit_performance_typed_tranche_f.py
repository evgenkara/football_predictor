from __future__ import annotations

import gzip
import hashlib
import json
import math

from collections import Counter, defaultdict
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

from django.conf import settings

from predictions.services.full_model_audit_performance_typed import (
    NEEDS_TYPED_ADAPTER,
    NON_PREDICTIVE_READY,
    TYPED_READY,
    ZERO_SETTLED,
)


SCHEMA_VERSION = "magicscore_full_model_audit_pass_b2_typed_v6"
AUDIT_VERSION = "FULL_MODEL_AUDIT_PASS_B2"
PASS_NAME = "TYPED_PERFORMANCE_ADAPTERS_TRANCHE_F"
EVIDENCE_MANIFEST_SCHEMA = "magicscore_tranche_f_evidence_manifest_v1"
IMMUTABLE_BASE_COMMIT = "66e0aa7c204deec446862aef2bffd59cfe2e7b2c"
PREDECESSOR_SHA256 = "5829835a02e711914f64c0db4fa81e4f668d84ac5c03a8615753c8ade356675f"
EXPECTED_EVIDENCE_COUNT = 8
EXPECTED_EVIDENCE_BYTES = 141854
METRIC_TOLERANCE = 1e-12
IDENTITY_FIELDS = ("match_id", "kickoff", "outcome", "outcome_key")
THRESHOLDS = (0.00, 0.02, 0.05, 0.10)
OUTCOME_ORDER = {"H": 0, "D": 1, "A": 2}

OUTPUT_ROOT = Path("artifacts/audits/full_model_audit_v1/pass_b2_typed_tranche_f")
EVIDENCE_ROOT = OUTPUT_ROOT / "evidence"
EVIDENCE_MANIFEST_PATH = OUTPUT_ROOT / "evidence_manifest.json"
TRANCHE_E_PATH = Path(
    "artifacts/audits/full_model_audit_v1/"
    "pass_b2_typed_tranche_e/typed_performance.json"
)
TARGET_SELECTION_PATH = Path(
    "artifacts/audits/full_model_audit_v1/tranche_e_target_selection.json"
)

M7 = "CANDIDATE_SCORER_M7_V1"
M10 = "MARKET_RESIDUAL_M10_V1"
TRANCHE_F_IDS = frozenset({M7, M10})

SOURCES = {
    M7: {
        "manifest": "artifacts/model_arena/candidate_scorer_m7_v1/manifest.json",
        "report": "artifacts/model_arena/candidate_scorer_m7_v1/m7_time_validation.json",
        "rows": "artifacts/model_arena/candidate_scorer_m7_v1/m7_time_validation_predictions.jsonl.gz",
        "freeze": "artifacts/model_arena/candidate_scorer_m7_v1/prospective_freeze.json",
    },
    M10: {
        "manifest": "artifacts/model_arena/market_residual_m10_v1/manifest.json",
        "report": "artifacts/model_arena/market_residual_m10_v1/m10_time_validation.json",
        "rows": "artifacts/model_arena/market_residual_m10_v1/m10_time_validation_predictions.jsonl.gz",
        "freeze": "artifacts/model_arena/market_residual_m10_v1/prospective_freeze.json",
    },
}


def repo_root() -> Path:
    return Path(settings.BASE_DIR).resolve()


def canonical_bytes(value) -> bytes:
    return json.dumps(
        value, ensure_ascii=False, sort_keys=True, separators=(",", ":")
    ).encode("utf-8")


def sha256_payload(value) -> str:
    return hashlib.sha256(canonical_bytes(value)).hexdigest()


def sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for block in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(block)
    return digest.hexdigest()


def _load_json(path: Path, label: str):
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise RuntimeError(f"{label} is unreadable: {path}") from exc


def _selection_inventory():
    payload = _load_json(repo_root() / TARGET_SELECTION_PATH, "target selection")
    records = payload.get("evidence_feasibility")
    if not isinstance(records, list):
        raise RuntimeError("Target selection evidence inventory is missing")
    selected = {
        item.get("analysis_unit_id"): item
        for item in records
        if isinstance(item, dict) and item.get("analysis_unit_id") in TRANCHE_F_IDS
    }
    if set(selected) != TRANCHE_F_IDS:
        raise RuntimeError("Tranche F target selection unit set mismatch")
    paths = []
    for identifier in sorted(TRANCHE_F_IDS):
        item = selected[identifier]
        if item.get("classification") != "STRONG_HISTORICAL":
            raise RuntimeError("Tranche F source classification mismatch")
        evidence = item.get("artifact_paths")
        if not isinstance(evidence, list) or len(evidence) != 4:
            raise RuntimeError("Tranche F target evidence inventory is invalid")
        paths.extend(evidence)
    if len(paths) != EXPECTED_EVIDENCE_COUNT or len(set(paths)) != len(paths):
        raise RuntimeError("Tranche F target evidence inventory is not exact")
    expected = {path for config in SOURCES.values() for path in config.values()}
    if set(paths) != expected:
        raise RuntimeError("Tranche F configured evidence differs from selection audit")
    return payload, expected


def verify_evidence_bundle():
    """Validate predecessor and every bundled byte before any adapter runs."""
    predecessor = repo_root() / TRANCHE_E_PATH
    if not predecessor.is_file():
        raise RuntimeError("Frozen Tranche E predecessor is missing")
    if sha256_file(predecessor) != PREDECESSOR_SHA256:
        raise RuntimeError("Frozen Tranche E predecessor SHA-256 mismatch")

    selection, selected_paths = _selection_inventory()
    manifest = _load_json(
        repo_root() / EVIDENCE_MANIFEST_PATH, "Tranche F evidence manifest"
    )
    required = {
        "schema_version": EVIDENCE_MANIFEST_SCHEMA,
        "pass_name": PASS_NAME,
        "immutable_base_commit": IMMUTABLE_BASE_COMMIT,
        "predecessor_tranche": "PASS_B2_TYPED_TRANCHE_E",
        "predecessor_sha256": PREDECESSOR_SHA256,
        "evidence_count": EXPECTED_EVIDENCE_COUNT,
        "total_bytes": EXPECTED_EVIDENCE_BYTES,
    }
    for key, expected in required.items():
        if manifest.get(key) != expected:
            raise RuntimeError(f"Tranche F evidence manifest {key} mismatch")
    if not isinstance(manifest.get("canonical_generated_at"), str):
        raise RuntimeError("Tranche F canonical generated_at is missing")

    entries = manifest.get("files")
    if not isinstance(entries, list) or len(entries) != EXPECTED_EVIDENCE_COUNT:
        raise RuntimeError("Tranche F evidence count mismatch")
    canonical_paths = [
        item.get("canonical_bundle_path") for item in entries if isinstance(item, dict)
    ]
    if len(canonical_paths) != len(entries) or canonical_paths != sorted(canonical_paths):
        raise RuntimeError("Tranche F evidence manifest paths are not canonical")

    evidence_root = (repo_root() / EVIDENCE_ROOT).resolve()
    actual_files = {
        str(path.resolve().relative_to(repo_root()))
        for path in evidence_root.rglob("*")
        if path.is_file()
    }
    if actual_files != set(canonical_paths):
        raise RuntimeError("Unexpected or missing Tranche F evidence file")

    index = {}
    total = 0
    for entry in entries:
        provenance = entry.get("original_provenance_path")
        canonical = entry.get("canonical_bundle_path")
        expected_size = entry.get("size_bytes")
        expected_sha = entry.get("sha256")
        used_by = entry.get("used_by")
        if (
            not isinstance(provenance, str)
            or provenance in index
            or provenance not in selected_paths
            or not isinstance(canonical, str)
            or not isinstance(expected_size, int)
            or expected_size < 0
            or not isinstance(expected_sha, str)
            or len(expected_sha) != 64
            or not isinstance(used_by, list)
            or len(used_by) != 1
            or used_by[0] not in TRANCHE_F_IDS
            or not entry.get("purpose")
            or not entry.get("evidence_class")
        ):
            raise RuntimeError("Invalid Tranche F evidence manifest entry")
        path = (repo_root() / canonical).resolve()
        try:
            path.relative_to(evidence_root)
        except ValueError as exc:
            raise RuntimeError("Tranche F evidence path escapes bundle") from exc
        if not path.is_file():
            raise RuntimeError(f"Tranche F evidence file is missing: {canonical}")
        if path.stat().st_size != expected_size:
            raise RuntimeError(f"Tranche F evidence size mismatch: {canonical}")
        if sha256_file(path) != expected_sha:
            raise RuntimeError(f"Tranche F evidence SHA-256 mismatch: {canonical}")
        total += expected_size
        index[provenance] = {**entry, "physical_path": path}
    if set(index) != selected_paths or total != EXPECTED_EVIDENCE_BYTES:
        raise RuntimeError("Tranche F evidence inventory or byte total mismatch")
    for identifier, config in SOURCES.items():
        for provenance in config.values():
            if index[provenance]["used_by"] != [identifier]:
                raise RuntimeError("Tranche F evidence used_by mismatch")
    return manifest, index, selection


def evidence_path(provenance_path, evidence_index):
    try:
        return evidence_index[str(provenance_path)]["physical_path"]
    except KeyError as exc:
        raise RuntimeError(
            f"Unregistered Tranche F evidence provenance: {provenance_path}"
        ) from exc


def load_evidence_json(provenance_path, evidence_index):
    return _load_json(
        evidence_path(provenance_path, evidence_index), "Tranche F bundled evidence"
    )


def load_evidence_rows(provenance_path, evidence_index):
    rows = []
    try:
        with gzip.open(
            evidence_path(provenance_path, evidence_index), "rt", encoding="utf-8"
        ) as handle:
            for line_number, line in enumerate(handle, start=1):
                if not line.strip():
                    continue
                row = json.loads(line)
                if not isinstance(row, dict):
                    raise RuntimeError(
                        f"Tranche F evidence row {line_number} is not an object"
                    )
                rows.append(row)
    except (OSError, json.JSONDecodeError) as exc:
        raise RuntimeError("Tranche F row evidence is unreadable") from exc
    return rows


def _finite(value, field):
    if isinstance(value, bool):
        raise RuntimeError(f"Invalid finite value {field}")
    try:
        value = float(value)
    except (TypeError, ValueError) as exc:
        raise RuntimeError(f"Invalid finite value {field}") from exc
    if not math.isfinite(value):
        raise RuntimeError(f"Invalid finite value {field}")
    return value


def _probability(value, field):
    value = _finite(value, field)
    if not 0.0 <= value <= 1.0:
        raise RuntimeError(f"Invalid probability {field}")
    return value


def _binary(value, field):
    if isinstance(value, bool):
        return int(value)
    if value in (0, 1, 0.0, 1.0):
        return int(value)
    raise RuntimeError(f"Invalid binary outcome {field}")


def _timestamp(value, field):
    try:
        parsed = datetime.fromisoformat(str(value))
    except ValueError as exc:
        raise RuntimeError(f"Invalid timestamp {field}") from exc
    if parsed.tzinfo is None:
        raise RuntimeError(f"Naive timestamp {field}")
    return parsed


def _roc_auc(targets, probabilities):
    positives = sum(targets)
    negatives = len(targets) - positives
    if not positives or not negatives:
        return None
    ordered = sorted(zip(probabilities, targets), key=lambda item: item[0])
    rank_sum = 0.0
    index = 0
    while index < len(ordered):
        end = index + 1
        while end < len(ordered) and ordered[end][0] == ordered[index][0]:
            end += 1
        average_rank = ((index + 1) + end) / 2.0
        rank_sum += average_rank * sum(target for _, target in ordered[index:end])
        index = end
    return (rank_sum - positives * (positives + 1) / 2.0) / (
        positives * negatives
    )


def binary_metrics(targets, probabilities):
    n = len(targets)
    if not n or len(probabilities) != n:
        raise RuntimeError("Invalid Tranche F metric population")
    prevalence = sum(targets) / n
    mean_probability = sum(probabilities) / n
    brier = sum(
        (probability - target) ** 2
        for target, probability in zip(targets, probabilities)
    ) / n
    logloss = -sum(
        target * math.log(max(probability, 1e-15))
        + (1 - target) * math.log(max(1 - probability, 1e-15))
        for target, probability in zip(targets, probabilities)
    ) / n
    accuracy = sum(
        int((probability >= 0.5) == bool(target))
        for target, probability in zip(targets, probabilities)
    ) / n
    return {
        "n": n,
        "positive_prevalence": prevalence,
        "mean_predicted_probability": mean_probability,
        "calibration_gap_signed": prevalence - mean_probability,
        "calibration_gap_absolute": abs(prevalence - mean_probability),
        "accuracy_at_0_5": accuracy,
        "brier": brier,
        "logloss": logloss,
        "roc_auc": _roc_auc(targets, probabilities),
    }


def wilson_interval(successes, n, z=1.959963984540054):
    if not n:
        return {"lower": None, "upper": None, "confidence": 0.95, "method": "WILSON"}
    p = successes / n
    denominator = 1.0 + z * z / n
    centre = (p + z * z / (2 * n)) / denominator
    margin = z * math.sqrt((p * (1 - p) + z * z / (4 * n)) / n) / denominator
    return {
        "lower": max(0.0, centre - margin),
        "upper": min(1.0, centre + margin),
        "confidence": 0.95,
        "method": "WILSON",
    }


def _distribution(values):
    ordered = sorted(values)

    def percentile(q):
        position = (len(ordered) - 1) * q
        low = int(math.floor(position))
        high = int(math.ceil(position))
        if low == high:
            return ordered[low]
        return ordered[low] + (ordered[high] - ordered[low]) * (position - low)

    mean = sum(values) / len(values)
    return {
        "n": len(values),
        "min": ordered[0],
        "p05": percentile(0.05),
        "p25": percentile(0.25),
        "median": percentile(0.50),
        "p75": percentile(0.75),
        "p95": percentile(0.95),
        "max": ordered[-1],
        "mean": mean,
        "std_population": math.sqrt(sum((value - mean) ** 2 for value in values) / len(values)),
    }


def _assert_close(actual, expected, label):
    if actual is None or expected is None:
        if actual != expected:
            raise RuntimeError(f"Tranche F metric mismatch: {label}")
        return
    if not math.isclose(
        float(actual), float(expected), rel_tol=METRIC_TOLERANCE, abs_tol=METRIC_TOLERANCE
    ):
        raise RuntimeError(
            f"Tranche F metric mismatch: {label}: {actual!r} != {expected!r}"
        )


def _reconcile_quality(summary, computed, label, *, m7=False):
    mapping = {
        "n": "n",
        "positive_rate" if m7 else "actual_hit_rate": "positive_prevalence",
        "mean_probability" if m7 else "mean_predicted_probability": "mean_predicted_probability",
        "calibration_gap": "calibration_gap_signed",
        "brier": "brier",
        "logloss": "logloss",
        "roc_auc": "roc_auc",
    }
    for source_key, computed_key in mapping.items():
        if source_key not in summary:
            raise RuntimeError(f"Missing source metric: {label}.{source_key}")
        _assert_close(computed[computed_key], summary[source_key], f"{label}.{source_key}")


def _identities(rows):
    identities = [
        {
            "match_id": int(row["match_id"]),
            "kickoff": str(row["kickoff"]),
            "outcome": int(row["outcome"]),
            "outcome_key": str(row["outcome_key"]),
        }
        for row in rows
    ]
    if len({tuple(item[field] for field in IDENTITY_FIELDS) for item in identities}) != len(identities):
        raise RuntimeError("Duplicate candidate identity")
    return identities


def _validate_candidate_rows(rows, label, target_field, cutoff):
    expected_key = {0: "H", 1: "D", 2: "A"}
    for row in rows:
        if expected_key.get(row.get("outcome")) != row.get("outcome_key"):
            raise RuntimeError(f"{label} candidate outcome semantics mismatch")
        _binary(row.get(target_field), f"{label}.{target_field}")
        odds = _finite(row.get("odds"), f"{label}.odds")
        if odds <= 1.0:
            raise RuntimeError(f"{label} invalid decimal odds")
        _probability(row.get("market_probability"), f"{label}.market_probability")
        if _timestamp(row.get("kickoff"), f"{label}.kickoff") < cutoff:
            raise RuntimeError(f"{label} contains pre-cutoff row")
    return _identities(rows)


def _top_one(rows, probability_field):
    groups = defaultdict(list)
    for row in rows:
        probability = _probability(row.get(probability_field), probability_field)
        odds = _finite(row.get("odds"), "selection.odds")
        if odds <= 1.0:
            raise RuntimeError("Selection row lacks valid decimal odds")
        ev = probability * odds - 1.0
        groups[int(row["match_id"])].append((row, probability, ev))
    selected = []
    for candidates in groups.values():
        candidates.sort(
            key=lambda item: (
                -item[2],
                -item[1],
                OUTCOME_ORDER[item[0]["outcome_key"]],
            )
        )
        selected.append(candidates[0])
    selected.sort(key=lambda item: (item[0]["kickoff"], int(item[0]["match_id"])))
    return selected


def _threshold_rows(rows, probability_field, target_field, source_summary, *, daily=False):
    top = _top_one(rows, probability_field)
    output = []
    all_days = sorted(
        {
            _timestamp(row["kickoff"], "kickoff")
            .astimezone(ZoneInfo("Europe/Kyiv"))
            .date()
            .isoformat()
            for row in rows
        }
    )
    for threshold in THRESHOLDS:
        key = f"{threshold:.2f}"
        chosen = [item for item in top if item[2] >= threshold]
        n = len(chosen)
        hits = sum(_binary(row[target_field], target_field) for row, _, _ in chosen)
        profit = sum(
            float(row["odds"]) - 1.0 if bool(row[target_field]) else -1.0
            for row, _, _ in chosen
        )
        result = {
            "threshold_identity": f"{probability_field.upper()}_EV{int(threshold * 100):02d}",
            "threshold": threshold,
            "threshold_provenance": "RETROSPECTIVE_DESCRIPTIVE",
            "exploratory_only": True,
            "n": n,
            "coverage_of_candidate_rows": n / len(rows),
            "coverage_of_matches": n / len(top),
            "event_rate": hits / n if n else None,
            "event_rate_wilson_95": wilson_interval(hits, n),
            "mean_odds": sum(float(row["odds"]) for row, _, _ in chosen) / n if n else None,
            "mean_predicted_probability": sum(probability for _, probability, _ in chosen) / n if n else None,
            "mean_predicted_ev": sum(ev for _, _, ev in chosen) / n if n else None,
            "profit_units": profit,
            "roi": profit / n if n else None,
            "roi_contract": {
                "complete": True,
                "valid_decimal_odds": n,
                "selected_rows": n,
                "silently_dropped_rows": 0,
                "settlement": "KNOWN_BINARY_HIT_MISS",
                "stake": "ONE_UNIT_PER_SELECTED_ROW",
                "void_handling": "NOT_APPLICABLE_TO_SETTLED_1X2_ROWS",
            },
            "small_n": n < 50,
            "small_n_rule": "N_LT_50",
        }
        source = source_summary[key]
        source_mapping = {
            "n": "n",
            "hit_rate": "event_rate",
            "avg_odds" if "avg_odds" in source else "average_odds": "mean_odds",
            "mean_predicted_probability" if "mean_predicted_probability" in source else "mean_probability": "mean_predicted_probability",
            "mean_predicted_ev": "mean_predicted_ev",
            "profit_units": "profit_units",
            "roi": "roi",
        }
        for source_key, result_key in source_mapping.items():
            _assert_close(result[result_key], source[source_key], f"threshold.{key}.{source_key}")
        if source.get("matches") is not None:
            _assert_close(n, source["matches"], f"threshold.{key}.matches")
        if daily:
            counts = {day: 0 for day in all_days}
            for row, _, _ in chosen:
                day = (
                    _timestamp(row["kickoff"], "kickoff")
                    .astimezone(ZoneInfo("Europe/Kyiv"))
                    .date()
                    .isoformat()
                )
                counts[day] += 1
            ordered_counts = sorted(counts.values())
            middle = len(ordered_counts) // 2
            median = (
                ordered_counts[middle]
                if len(ordered_counts) % 2
                else (ordered_counts[middle - 1] + ordered_counts[middle]) / 2
            )
            daily_result = {
                "calendar_days": len(all_days),
                "days_with_at_least_1_pick": sum(value > 0 for value in counts.values()),
                "median_picks_per_day": float(median),
                "min_picks_per_day": min(counts.values()),
                "max_picks_per_day": max(counts.values()),
            }
            if daily_result != source["daily_availability"]:
                raise RuntimeError(f"Threshold daily availability mismatch: {key}")
            result["daily_availability"] = daily_result
        output.append(result)
    return output


def _paired_delta(targets, model, comparator):
    brier_differences = [
        (p_model - target) ** 2 - (p_other - target) ** 2
        for target, p_model, p_other in zip(targets, model, comparator)
    ]
    logloss_differences = []
    for target, p_model, p_other in zip(targets, model, comparator):
        model_loss = -(
            target * math.log(max(p_model, 1e-15))
            + (1 - target) * math.log(max(1 - p_model, 1e-15))
        )
        other_loss = -(
            target * math.log(max(p_other, 1e-15))
            + (1 - target) * math.log(max(1 - p_other, 1e-15))
        )
        logloss_differences.append(model_loss - other_loss)
    return {
        "n": len(targets),
        "same_row_paired": True,
        "model_minus_comparator": {
            "brier": sum(brier_differences) / len(targets),
            "logloss": sum(logloss_differences) / len(targets),
        },
        "lower_is_better": True,
        "uncertainty_claim": "NONE_DESCRIPTIVE_POINT_ESTIMATE_ONLY",
    }


def adapt_m7(*, evidence_index):
    config = SOURCES[M7]
    manifest = load_evidence_json(config["manifest"], evidence_index)
    report = load_evidence_json(config["report"], evidence_index)
    freeze = load_evidence_json(config["freeze"], evidence_index)
    rows = load_evidence_rows(config["rows"], evidence_index)
    cutoff = _timestamp(report.get("cutoff"), "M7.cutoff")
    if manifest.get("cutoff") != report.get("cutoff"):
        raise RuntimeError("M7 cutoff mismatch")
    if manifest.get("random_split") is not False or manifest.get("threshold_search") is not False:
        raise RuntimeError("M7 experiment split/search contract mismatch")
    if report.get("warning") != "Retrospective time-held validation. Not prospective evidence.":
        raise RuntimeError("M7 retrospective warning mismatch")
    if len(rows) != 1852:
        raise RuntimeError("M7 universal row count mismatch")
    universal_identities = _validate_candidate_rows(rows, "M7", "actual_hit", cutoff)
    rich_rows = [row for row in rows if row.get("m7r_probability") is not None]
    if len(rich_rows) != 506:
        raise RuntimeError("M7 rich row count mismatch")
    rich_identities = _identities(rich_rows)
    if any(row.get("m7r_probability") is not None for row in rows if row not in rich_rows):
        raise RuntimeError("M7 rich population extraction mismatch")

    targets_u = [_binary(row["actual_hit"], "actual_hit") for row in rows]
    targets_r = [_binary(row["actual_hit"], "actual_hit") for row in rich_rows]
    probabilities_u = {
        "M7U": [_probability(row["m7u_probability"], "m7u_probability") for row in rows],
        "MARKET": [_probability(row["market_probability"], "market_probability") for row in rows],
    }
    probabilities_r = {
        "M7R": [_probability(row["m7r_probability"], "m7r_probability") for row in rich_rows],
        "MARKET": [_probability(row["market_probability"], "market_probability") for row in rich_rows],
    }
    metrics_u = {name: binary_metrics(targets_u, values) for name, values in probabilities_u.items()}
    metrics_r = {name: binary_metrics(targets_r, values) for name, values in probabilities_r.items()}
    for name, metrics in metrics_u.items():
        _reconcile_quality(report["universal"]["metrics"][name], metrics, f"M7.universal.{name}", m7=True)
    for name, metrics in metrics_r.items():
        _reconcile_quality(report["rich"]["metrics"][name], metrics, f"M7.rich.{name}", m7=True)

    selection_u = _threshold_rows(
        rows,
        "m7u_probability",
        "actual_hit",
        report["universal"]["selection_by_predicted_ev"],
    )
    selection_r = _threshold_rows(
        rich_rows,
        "m7r_probability",
        "actual_hit",
        report["rich"]["selection_by_predicted_ev"],
    )
    if freeze.get("development_reference_only", {}).get("warning") != "Observed retrospective validation results. Not prospective evidence.":
        raise RuntimeError("M7 threshold chronology warning mismatch")

    return {
        "state": TYPED_READY,
        "adapter": "CANDIDATE_VALUE_HISTORICAL_TIME_HELD",
        "metric_family": "BINARY_1X2_CANDIDATE_PROBABILITY_AND_VALUE",
        "evidence_scope": "HISTORICAL_TIME_HELD",
        "prospective_validated": False,
        "product_validated": False,
        "result_direction": "POSITIVE_SMALL_HISTORICAL",
        "historical_improvement_demonstrated": True,
        "metrics": {
            "target_semantics": {
                "question": "Probability that this concrete offered 1X2 candidate outcome hits",
                "positive_class": "CANDIDATE_OUTCOME_HIT",
                "negative_class": "CANDIDATE_OUTCOME_MISS",
                "label_field": "actual_hit",
                "candidate_fields": ["outcome", "outcome_key"],
                "candidate_mapping": {"0": "H", "1": "D", "2": "A"},
                "verified_on_all_rows": True,
            },
            "market_probability_semantics": {
                "definition": "NORMALIZED_THREE_WAY_NO_VIG_FROM_CLOSE_ODDS",
                "same_candidate_row": True,
                "same_cutoff_population": True,
                "odds_field": "odds",
                "timing": "CLOSE source mode",
                "timing_limitation": "Prediction ledger omits snapshot_captured_at; exact capture time cannot be independently rechecked from bundled rows.",
            },
            "populations": {
                "universal": {
                    "name": "POST_CUTOFF_UNIVERSAL_ELIGIBLE_CANDIDATES",
                    "n": len(rows),
                    "matches": len({row["match_id"] for row in rows}),
                    "cutoff": cutoff.isoformat(),
                    "all_rows_at_or_after_cutoff": True,
                    "identity_fields": list(IDENTITY_FIELDS),
                    "identity_sha256": sha256_payload(universal_identities),
                    "probability_quality": metrics_u,
                    "score_distribution": _distribution(probabilities_u["M7U"]),
                    "paired_market_delta": _paired_delta(targets_u, probabilities_u["M7U"], probabilities_u["MARKET"]),
                    "selective_performance": selection_u,
                },
                "rich": {
                    "name": "POST_CUTOFF_RICH_FEATURE_ELIGIBLE_SUBSET",
                    "n": len(rich_rows),
                    "matches": len({row["match_id"] for row in rich_rows}),
                    "cutoff": cutoff.isoformat(),
                    "is_strict_subset_of_universal": True,
                    "identity_fields": list(IDENTITY_FIELDS),
                    "identity_sha256": sha256_payload(rich_identities),
                    "probability_quality": metrics_r,
                    "score_distribution": _distribution(probabilities_r["M7R"]),
                    "paired_market_delta": _paired_delta(targets_r, probabilities_r["M7R"], probabilities_r["MARKET"]),
                    "selective_performance": selection_r,
                },
            },
            "threshold_guard": {
                "historical_table_classification": "RETROSPECTIVE_DESCRIPTIVE",
                "winner_selected": False,
                "all_source_thresholds_preserved": True,
                "source_threshold_search": False,
                "later_prospective_shadow_freeze": {
                    "frozen_at": freeze["frozen_at"],
                    "rules": freeze["rules"],
                    "classification": "FROZEN_BEFORE_FUTURE_SHADOW_OUTCOMES_ONLY",
                    "historical_results_reclassified_as_prospective": False,
                    "settled_prospective_evidence_in_this_adapter": False,
                },
            },
            "reconciliation": {
                "all_emitted_source_summary_metrics_reconciled": True,
                "probability_populations": ["M7U", "M7R", "MARKET"],
                "threshold_rows": 8,
                "numerical_tolerance": METRIC_TOLERANCE,
            },
        },
        "evidence": {
            key: value for key, value in config.items()
        },
        "notes": [
            "Historical time-held reconstruction; not prospective or product validation.",
            "The 1,852 universal rows and 506 rich rows are not merged.",
            "All threshold tables are exploratory; no best threshold was selected.",
            "Complete descriptive ROI is retained because every selected row has decimal odds and a binary settled label.",
        ],
    }


def _residual_bands(rows):
    definitions = (
        ("<=-0.50", -math.inf, -0.50),
        ("-0.50..-0.25", -0.50, -0.25),
        ("-0.25..0", -0.25, 0.0),
        ("0..+0.25", 0.0, 0.25),
        ("+0.25..+0.50", 0.25, 0.50),
        (">=+0.50", 0.50, math.inf),
    )
    output = {}
    for name, low, high in definitions:
        group = [row for row in rows if low <= row["m10_logit_correction"] < high]
        targets = [_binary(row["hit"], "hit") for row in group]
        output[name] = {
            "n": len(group),
            "event_rate": sum(targets) / len(group) if group else None,
            "event_rate_wilson_95": wilson_interval(sum(targets), len(group)),
            "market_mean_probability": sum(row["market_probability"] for row in group) / len(group) if group else None,
            "m10_mean_probability": sum(row["m10r_probability"] for row in group) / len(group) if group else None,
            "market_logloss": binary_metrics(targets, [row["market_probability"] for row in group])["logloss"] if group else None,
            "m10_logloss": binary_metrics(targets, [row["m10r_probability"] for row in group])["logloss"] if group else None,
            "small_n": len(group) < 50,
        }
    return output


def adapt_m10(*, evidence_index):
    config = SOURCES[M10]
    manifest = load_evidence_json(config["manifest"], evidence_index)
    report = load_evidence_json(config["report"], evidence_index)
    freeze = load_evidence_json(config["freeze"], evidence_index)
    rows = load_evidence_rows(config["rows"], evidence_index)
    cutoff = _timestamp(manifest.get("cutoff"), "M10.cutoff")
    if len(rows) != 506 or report.get("validation", {}).get("candidates") != 506:
        raise RuntimeError("M10 validation population mismatch")
    identities = _validate_candidate_rows(rows, "M10", "hit", cutoff)
    if manifest.get("formulation") != "fixed_market_logit_offset":
        raise RuntimeError("M10 residual formulation mismatch")
    if manifest.get("market_logit_coefficient") != 1.0:
        raise RuntimeError("M10 market offset coefficient mismatch")
    if manifest.get("threshold_search") is not False or manifest.get("random_split") is not False:
        raise RuntimeError("M10 experiment split/search contract mismatch")

    targets = [_binary(row["hit"], "hit") for row in rows]
    fields = {
        "MARKET": "market_probability",
        "FP3_AVG": "fp3_avg_probability",
        "RICH_AVG": "rich_avg_probability",
        "ALL5_AVG": "all5_avg_probability",
        "M7R": "m7r_probability",
        "M10R": "m10r_probability",
    }
    probabilities = {
        name: [_probability(row[field], field) for row in rows]
        for name, field in fields.items()
    }
    metrics = {name: binary_metrics(targets, values) for name, values in probabilities.items()}
    for name, computed in metrics.items():
        _reconcile_quality(report["quality"][name], computed, f"M10.{name}")

    max_probability_error = 0.0
    for row in rows:
        market = _probability(row["market_probability"], "market_probability")
        correction = _finite(row["m10_logit_correction"], "m10_logit_correction")
        reconstructed = 1.0 / (1.0 + math.exp(-(math.log(market / (1 - market)) + correction)))
        max_probability_error = max(max_probability_error, abs(reconstructed - row["m10r_probability"]))
        _assert_close(
            row["m10r_predicted_ev"],
            row["m10r_probability"] * row["odds"] - 1.0,
            "M10.predicted_ev",
        )
        _assert_close(
            row["m7r_predicted_ev"],
            row["m7r_probability"] * row["odds"] - 1.0,
            "M7R.predicted_ev",
        )
    if max_probability_error > METRIC_TOLERANCE:
        raise RuntimeError("M10 fixed market-logit residual identity mismatch")

    comparisons = {
        name: _paired_delta(targets, probabilities["M10R"], probabilities[name])
        for name in ("MARKET", "M7R")
    }
    for name, comparison in comparisons.items():
        for metric in ("brier", "logloss"):
            _assert_close(
                comparison["model_minus_comparator"][metric],
                report["delta"][name][metric],
                f"M10.delta.{name}.{metric}",
            )
        comparison["roc_auc_delta"] = metrics["M10R"]["roc_auc"] - metrics[name]["roc_auc"]
        _assert_close(comparison["roc_auc_delta"], report["delta"][name]["roc_auc"], f"M10.delta.{name}.roc_auc")

    selection = {}
    for name, field in (("M7R", "m7r_probability"), ("M10R", "m10r_probability")):
        selection[name] = _threshold_rows(
            rows, field, "hit", report["selection"][name], daily=True
        )
    bands = _residual_bands(rows)
    for name, computed in bands.items():
        source = report["residual_analysis"]["correction_calibration"][name]
        mapping = {
            "n": "n",
            "hit_rate": "event_rate",
            "market_mean_probability": "market_mean_probability",
            "m10_mean_probability": "m10_mean_probability",
            "market_logloss": "market_logloss",
            "m10_logloss": "m10_logloss",
        }
        for source_key, computed_key in mapping.items():
            _assert_close(computed[computed_key], source[source_key], f"M10.band.{name}.{source_key}")
    if "descriptive only" not in report.get("limitation", "").lower():
        raise RuntimeError("M10 retrospective limitation missing")

    return {
        "state": TYPED_READY,
        "adapter": "CANDIDATE_VALUE_HISTORICAL_TIME_HELD",
        "metric_family": "BINARY_1X2_MARKET_RESIDUAL_PROBABILITY_AND_VALUE",
        "evidence_scope": "HISTORICAL_TIME_HELD",
        "prospective_validated": False,
        "product_validated": False,
        "result_direction": "POSITIVE_SMALL_HISTORICAL",
        "historical_improvement_demonstrated": True,
        "metrics": {
            "target_semantics": {
                "question": "Probability that this concrete offered 1X2 candidate outcome hits",
                "positive_class": "CANDIDATE_OUTCOME_HIT",
                "negative_class": "CANDIDATE_OUTCOME_MISS",
                "label_field": "hit",
                "candidate_mapping": {"0": "H", "1": "D", "2": "A"},
                "verified_on_all_rows": True,
            },
            "residual_semantics": {
                "formulation": "logit(market_probability) + learned_logit_correction",
                "market_logit_coefficient": 1.0,
                "residual_field": "m10_logit_correction",
                "candidate_score": "m10r_probability * decimal_odds - 1",
                "row_identity_verified": True,
                "max_reconstruction_error": max_probability_error,
                "correction_distribution": _distribution([row["m10_logit_correction"] for row in rows]),
                "correction_calibration_bands": bands,
            },
            "market_probability_semantics": {
                "definition": "NORMALIZED_THREE_WAY_NO_VIG_FROM_CLOSE_ODDS",
                "same_candidate_row": True,
                "same_cutoff_population": True,
                "used_as_fixed_logit_offset": True,
                "odds_field": "odds",
                "timing": "CLOSE source mode",
                "timing_limitation": "Prediction ledger omits snapshot_captured_at; exact capture time cannot be independently rechecked from bundled rows.",
            },
            "population": {
                "name": "POST_CUTOFF_RICH_FEATURE_ELIGIBLE_CANDIDATES",
                "n": len(rows),
                "matches": len({row["match_id"] for row in rows}),
                "cutoff": cutoff.isoformat(),
                "identity_fields": list(IDENTITY_FIELDS),
                "identity_sha256": sha256_payload(identities),
                "all_rows_at_or_after_cutoff": True,
            },
            "probability_quality": metrics,
            "score_distribution": _distribution(probabilities["M10R"]),
            "paired_comparisons": comparisons,
            "selective_performance": selection,
            "threshold_guard": {
                "historical_table_classification": "RETROSPECTIVE_DESCRIPTIVE",
                "winner_selected": False,
                "all_source_thresholds_preserved": True,
                "source_threshold_search": False,
                "later_prospective_shadow_freeze": {
                    "frozen_at": freeze["frozen_at"],
                    "rules": freeze["rules"],
                    "classification": "FROZEN_BEFORE_FUTURE_SHADOW_OUTCOMES_ONLY",
                    "parallel_rules_no_winner": True,
                    "historical_results_reclassified_as_prospective": False,
                    "settled_prospective_evidence_in_this_adapter": False,
                },
            },
            "reconciliation": {
                "all_source_probability_summaries_reconciled": True,
                "all_paired_deltas_reconciled": True,
                "all_threshold_rows_reconciled": True,
                "all_residual_bands_reconciled": True,
                "numerical_tolerance": METRIC_TOLERANCE,
            },
        },
        "evidence": {key: value for key, value in config.items()},
        "notes": [
            "Historical time-held reconstruction; not prospective or product validation.",
            "M10 is represented as a fixed market-logit residual probability model.",
            "All threshold tables are exploratory; no best threshold was selected.",
            "Complete descriptive ROI is retained because every selected row has decimal odds and a binary settled label.",
        ],
    }


TRANCHE_F_ADAPTERS = {M7: adapt_m7, M10: adapt_m10}


def load_tranche_e_predecessors():
    path = repo_root() / TRANCHE_E_PATH
    if sha256_file(path) != PREDECESSOR_SHA256:
        raise RuntimeError("Frozen Tranche E predecessor SHA-256 mismatch")
    payload = _load_json(path, "Frozen Tranche E predecessor")
    if payload.get("pass") != "TYPED_PERFORMANCE_ADAPTERS_TRANCHE_E":
        raise RuntimeError("Unexpected frozen Tranche E predecessor")
    rows = payload.get("units")
    if not isinstance(rows, list) or len(rows) != 52:
        raise RuntimeError("Expected 52 frozen Tranche E units")
    by_id = {row.get("analysis_unit_id"): row for row in rows}
    if len(by_id) != 52 or None in by_id or not TRANCHE_F_IDS.issubset(by_id):
        raise RuntimeError("Malformed frozen Tranche E unit inventory")
    return payload, by_id


def _cross_model_identity(evidence_index):
    m7_rows = load_evidence_rows(SOURCES[M7]["rows"], evidence_index)
    m7_rich = [row for row in m7_rows if row.get("m7r_probability") is not None]
    m10_rows = load_evidence_rows(SOURCES[M10]["rows"], evidence_index)
    m7_identities = _identities(m7_rich)
    m10_identities = _identities(m10_rows)
    if m7_identities != m10_identities:
        raise RuntimeError("M7 rich and M10 populations are not identical")
    shared = (
        "match_id",
        "kickoff",
        "outcome",
        "outcome_key",
        "odds",
        "market_probability",
        "m7r_probability",
    )
    for index, (m7_row, m10_row) in enumerate(zip(m7_rich, m10_rows)):
        for field in shared:
            if m7_row[field] != m10_row[field]:
                raise RuntimeError(f"M7/M10 shared row mismatch: {index}.{field}")
        if bool(m7_row["actual_hit"]) != bool(m10_row["hit"]):
            raise RuntimeError(f"M7/M10 label mismatch: {index}")
    digest = sha256_payload(m7_identities)
    return {
        "paired_comparison_valid": True,
        "common_n": len(m10_rows),
        "ordered_identity_equal": True,
        "identity_sha256": digest,
        "shared_fields_exact": list(shared),
        "labels_exact": True,
        "same_target": True,
        "same_cutoff": True,
        "same_market_probability": True,
        "same_odds": True,
        "timing_limitation": "Both ledgers inherit CLOSE mode, but omit snapshot_captured_at.",
    }


def build_tranche_f_audit():
    manifest, evidence_index, selection = verify_evidence_bundle()
    predecessor_payload, _ = load_tranche_e_predecessors()
    cross_model = _cross_model_identity(evidence_index)
    reports = []
    for predecessor in predecessor_payload["units"]:
        identifier = predecessor["analysis_unit_id"]
        if identifier not in TRANCHE_F_IDS:
            reports.append(predecessor)
            continue
        adapted = TRANCHE_F_ADAPTERS[identifier](evidence_index=evidence_index)
        reports.append(
            {
                "analysis_unit_id": identifier,
                "unit_role": predecessor["unit_role"],
                "typed_adapter_family": predecessor["typed_adapter_family"],
                "scientific_status": predecessor.get("scientific_status"),
                **adapted,
            }
        )
    if len(reports) != 52 or len({row["analysis_unit_id"] for row in reports}) != 52:
        raise RuntimeError("Tranche F output unit inventory mismatch")
    by_id = {row["analysis_unit_id"]: row for row in reports}
    if any(by_id[identifier]["state"] != TYPED_READY for identifier in TRANCHE_F_IDS):
        raise RuntimeError("Tranche F target unresolved")
    if (
        by_id[M7]["metrics"]["populations"]["rich"]["identity_sha256"]
        != cross_model["identity_sha256"]
        or by_id[M10]["metrics"]["population"]["identity_sha256"]
        != cross_model["identity_sha256"]
    ):
        raise RuntimeError("Cross-model output identity mismatch")

    state_counts = Counter(row["state"] for row in reports)
    adapter_counts = Counter((row.get("adapter") or "NONE") for row in reports)
    backlog = sorted(
        row["analysis_unit_id"]
        for row in reports
        if row["state"] == NEEDS_TYPED_ADAPTER
    )
    zero = sorted(
        row["analysis_unit_id"] for row in reports if row["state"] == ZERO_SETTLED
    )
    if len(backlog) != 9:
        raise RuntimeError("Expected exactly 9 unresolved units after Tranche F")

    payload = {
        "schema_version": SCHEMA_VERSION,
        "audit_version": AUDIT_VERSION,
        "pass": PASS_NAME,
        "generated_at": manifest["canonical_generated_at"],
        "input_contract": {
            "analysis_units": 52,
            "immutable_base_commit": IMMUTABLE_BASE_COMMIT,
            "target_selection_path": str(TARGET_SELECTION_PATH),
            "target_selection_sha256": sha256_file(repo_root() / TARGET_SELECTION_PATH),
            "target_selection_source_tranche_d_sha256": selection["source_tranche_d_sha256"],
            "evidence_manifest_path": str(EVIDENCE_MANIFEST_PATH),
            "evidence_manifest_sha256": sha256_file(repo_root() / EVIDENCE_MANIFEST_PATH),
            "evidence_count": manifest["evidence_count"],
            "evidence_bytes": manifest["total_bytes"],
            "tranche_e_path": str(TRANCHE_E_PATH),
            "tranche_e_sha256": PREDECESSOR_SHA256,
            "tranche_e_pass_b2_sha256": predecessor_payload["pass_b2_sha256"],
        },
        "tranche_f_contract": {
            "requested_units": sorted(TRANCHE_F_IDS),
            "resolved_units": sorted(TRANCHE_F_IDS),
            "evidence_scope": "HISTORICAL_TIME_HELD",
            "prospective_validated": False,
            "product_validated": False,
            "model_refit": False,
            "threshold_search": False,
            "winner_selection": False,
            "settlement_recalculation": False,
            "predecessor_source": "FROZEN_TRANCHE_E_ARTIFACT",
            "predecessor_units_carried_forward": 50,
            "predecessor_adapters_executed": False,
        },
        "cross_model_comparison": cross_model,
        "summary": {
            "analysis_units": 52,
            "typed_ready": state_counts[TYPED_READY],
            "non_predictive_ready": state_counts[NON_PREDICTIVE_READY],
            "zero_settled": len(zero),
            "needs_typed_adapter": len(backlog),
            "tranche_f_requested": 2,
            "tranche_f_resolved": 2,
            "state_counts": dict(sorted(state_counts.items())),
            "adapter_counts": dict(sorted(adapter_counts.items())),
        },
        "units": reports,
        "adapter_backlog": backlog,
        "zero_settled": zero,
        "scientific_guard": {
            "historical_time_held_scope_explicit": True,
            "prospective_validation_claimed": False,
            "product_validation_claimed": False,
            "probabilities_validated": True,
            "outcome_semantics_verified": True,
            "market_semantics_explicit": True,
            "source_summaries_reconciled": True,
            "same_population_paired_comparisons_only": True,
            "retrospective_thresholds_labeled_exploratory": True,
            "winner_selection_performed": False,
            "complete_roi_contract_enforced": True,
            "small_n_visible": True,
            "model_training": False,
            "model_fitting": False,
            "database_access": False,
            "network_access": False,
            "predecessor_rows_recomputed": False,
            "predecessor_adapters_executed": False,
        },
    }
    payload["pass_b2_sha256"] = sha256_payload(payload)
    return payload


def text_report(payload):
    by_id = {row["analysis_unit_id"]: row for row in payload["units"]}
    m7u = by_id[M7]["metrics"]["populations"]["universal"]["probability_quality"]["M7U"]
    m7r = by_id[M7]["metrics"]["populations"]["rich"]["probability_quality"]["M7R"]
    m10 = by_id[M10]["metrics"]["probability_quality"]["M10R"]
    cross = payload["cross_model_comparison"]
    summary = payload["summary"]
    lines = [
        "=" * 120,
        "MAGICSCORE FULL MODEL AUDIT",
        "PASS B.2 — TRANCHE F / M7 CANDIDATE SCORER + M10 MARKET RESIDUAL",
        "=" * 120,
        "HISTORICAL TIME-HELD ONLY / NOT PROSPECTIVE / NOT PRODUCT VALIDATION",
        "",
        f"Pass B.2 SHA256: {payload['pass_b2_sha256']}",
        f"Analysis units: {summary['analysis_units']}",
        f"Typed ready: {summary['typed_ready']}",
        f"Needs adapter: {summary['needs_typed_adapter']}",
        "",
        "PROBABILITY QUALITY",
        "-" * 120,
        f"M7U  N={m7u['n']} BRIER={m7u['brier']:.9f} LOGLOSS={m7u['logloss']:.9f} AUC={m7u['roc_auc']:.9f}",
        f"M7R  N={m7r['n']} BRIER={m7r['brier']:.9f} LOGLOSS={m7r['logloss']:.9f} AUC={m7r['roc_auc']:.9f}",
        f"M10R N={m10['n']} BRIER={m10['brier']:.9f} LOGLOSS={m10['logloss']:.9f} AUC={m10['roc_auc']:.9f}",
        "",
        "CROSS-MODEL",
        "-" * 120,
        f"M7 rich and M10 ordered population identity: PASS, common N={cross['common_n']}",
        f"Identity SHA256: {cross['identity_sha256']}",
        "",
        "SCIENTIFIC GUARD",
        "-" * 120,
        "All historical threshold tables are RETROSPECTIVE_DESCRIPTIVE and exploratory.",
        "Later prospective freezes are chronology evidence only; this adapter contains no prospective settlements.",
        "No threshold winner, production policy, training, refit, DB, or network operation was performed.",
        "Frozen Tranche E rows are carried forward exactly; earlier adapters are not executed.",
    ]
    return "\n".join(lines) + "\n"


def write_tranche_f_report(payload):
    root = repo_root() / OUTPUT_ROOT
    root.mkdir(parents=True, exist_ok=True)
    json_path = root / "typed_performance.json"
    text_path = root / "typed_performance.txt"
    backlog_path = root / "typed_adapter_backlog.json"
    json_path.write_text(
        json.dumps(payload, ensure_ascii=False, indent=2, sort_keys=True) + "\n",
        encoding="utf-8",
    )
    text_path.write_text(text_report(payload), encoding="utf-8")
    backlog_path.write_text(
        json.dumps(
            {
                "needs_typed_adapter": payload["adapter_backlog"],
                "zero_settled": payload["zero_settled"],
            },
            ensure_ascii=False,
            indent=2,
            sort_keys=True,
        )
        + "\n",
        encoding="utf-8",
    )
    return json_path, text_path, backlog_path
