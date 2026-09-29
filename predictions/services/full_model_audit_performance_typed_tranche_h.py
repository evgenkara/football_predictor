from __future__ import annotations

import gzip
import hashlib
import json
import math

from collections import Counter
from datetime import datetime, timezone
from pathlib import Path

from django.conf import settings

from predictions.services.full_model_audit_performance_typed import (
    NEEDS_TYPED_ADAPTER,
    NON_PREDICTIVE_READY,
    TYPED_READY,
    ZERO_SETTLED,
)


SCHEMA_VERSION = "magicscore_full_model_audit_pass_b2_typed_v8"
AUDIT_VERSION = "FULL_MODEL_AUDIT_PASS_B2"
PASS_NAME = "TYPED_PERFORMANCE_ADAPTERS_TRANCHE_H"
EVIDENCE_MANIFEST_SCHEMA = "magicscore_tranche_h_evidence_manifest_v1"
IMMUTABLE_BASE_COMMIT = "004a4623d476115714d82c0fca17804f5fd08f81"
PREDECESSOR_SHA256 = "e9f3932b7b1d301281ab117873466fee213d0ee0870141046f8b0d9fa13235f9"
EXPECTED_EVIDENCE_COUNT = 8
EXPECTED_EVIDENCE_BYTES = 20962454
METRIC_TOLERANCE = 1e-12

OUTPUT_ROOT = Path("artifacts/audits/full_model_audit_v1/pass_b2_typed_tranche_h")
EVIDENCE_ROOT = OUTPUT_ROOT / "evidence"
EVIDENCE_MANIFEST_PATH = OUTPUT_ROOT / "evidence_manifest.json"
TRANCHE_G_PATH = Path(
    "artifacts/audits/full_model_audit_v1/pass_b2_typed_tranche_g/typed_performance.json"
)
TARGET_SELECTION_PATH = Path(
    "artifacts/audits/full_model_audit_v1/tranche_e_target_selection.json"
)

M17_V1 = "META_CONTROLLER_M17_V1"
M17_V2 = "META_CONTROLLER_M17_V2"
TRANCHE_H_IDS = frozenset({M17_V1, M17_V2})

SOURCES = {
    M17_V1: {
        "report": "artifacts/model_arena/meta_controller_m17_v1/report.json",
        "rows": "artifacts/model_arena/meta_controller_m17_v1/meta_dataset.jsonl.gz",
        "reproducibility": "artifacts/model_arena/meta_controller_m17_v1/reproducibility.json",
        "splits": "artifacts/model_arena/meta_controller_m17_v1/split_counts.json",
    },
    M17_V2: {
        "report": "artifacts/model_arena/meta_controller_m17_v2/report.json",
        "rows": "artifacts/model_arena/meta_controller_m17_v2/m17_v2_scored_dataset.jsonl.gz",
        "reproducibility": "artifacts/model_arena/meta_controller_m17_v2/reproducibility.json",
        "dataset_manifest": "artifacts/model_arena/meta_controller_m17_v2/dataset_manifest.json",
    },
}

V1_LOGIT_ARM = "M17" + "B_LOGIT"
V1_PROBABILITY_KEYS = {
    "MARKET": "market_probability",
    "SOURCE_MODEL": "source_model_probability",
    V1_LOGIT_ARM: "m17b_logit_probability",
    "M17C_HGB": "m17c_hgb_probability",
}
V2_PROBABILITY_KEYS = {**V1_PROBABILITY_KEYS, "M17R_LOGIT": "m17r_logit_probability"}
SPLITS = ("TRAIN", "VALIDATION", "ARCHIVE_HOLDOUT")
EVALUATION_SPLITS = ("VALIDATION", "ARCHIVE_HOLDOUT")
SPLIT_BOUNDS = {
    "TRAIN": ("2023-01-01T00:00:00+00:00", "2025-01-01T00:00:00+00:00"),
    "VALIDATION": ("2025-01-01T00:00:00+00:00", "2026-01-01T00:00:00+00:00"),
    "ARCHIVE_HOLDOUT": ("2026-01-01T00:00:00+00:00", "2026-09-01T00:00:00+00:00"),
}
FORBIDDEN_FEATURES = {
    "actual_outcome", "away_goals", "candidate_id", "hit", "home_goals",
    "kickoff", "match_id", "profit", "result", "split",
}


def repo_root() -> Path:
    return Path(settings.BASE_DIR).resolve()


def canonical_bytes(value) -> bytes:
    return json.dumps(
        value, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False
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
        value = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise RuntimeError(f"{label} is unreadable: {path}") from exc
    if not isinstance(value, dict):
        raise RuntimeError(f"{label} schema mismatch")
    return value


def _selection_inventory():
    payload = _load_json(repo_root() / TARGET_SELECTION_PATH, "target selection")
    records = payload.get("evidence_feasibility")
    if not isinstance(records, list):
        raise RuntimeError("Target selection evidence inventory is missing")
    selected = {
        item.get("analysis_unit_id"): item
        for item in records
        if isinstance(item, dict) and item.get("analysis_unit_id") in TRANCHE_H_IDS
    }
    if set(selected) != TRANCHE_H_IDS:
        raise RuntimeError("Tranche H target selection unit set mismatch")
    paths = []
    for identifier in sorted(TRANCHE_H_IDS):
        item = selected[identifier]
        if item.get("classification") != "STRONG_HISTORICAL":
            raise RuntimeError("Tranche H source classification mismatch")
        evidence = item.get("artifact_paths")
        if not isinstance(evidence, list) or len(evidence) != 4:
            raise RuntimeError("Tranche H target evidence inventory is invalid")
        paths.extend(evidence)
    expected = {path for config in SOURCES.values() for path in config.values()}
    if len(paths) != EXPECTED_EVIDENCE_COUNT or set(paths) != expected:
        raise RuntimeError("Tranche H configured evidence differs from selection audit")
    return payload, expected


def verify_evidence_bundle():
    """Validate the immutable predecessor and every bundled byte before adapters."""
    predecessor = repo_root() / TRANCHE_G_PATH
    if not predecessor.is_file() or sha256_file(predecessor) != PREDECESSOR_SHA256:
        raise RuntimeError("Frozen Tranche G predecessor SHA-256 mismatch")
    selection, selected_paths = _selection_inventory()
    manifest = _load_json(
        repo_root() / EVIDENCE_MANIFEST_PATH, "Tranche H evidence manifest"
    )
    required = {
        "schema_version": EVIDENCE_MANIFEST_SCHEMA,
        "pass_name": PASS_NAME,
        "immutable_base_commit": IMMUTABLE_BASE_COMMIT,
        "predecessor_tranche": "PASS_B2_TYPED_TRANCHE_G",
        "predecessor_sha256": PREDECESSOR_SHA256,
        "evidence_count": EXPECTED_EVIDENCE_COUNT,
        "total_bytes": EXPECTED_EVIDENCE_BYTES,
    }
    for key, expected in required.items():
        if manifest.get(key) != expected:
            raise RuntimeError(f"Tranche H evidence manifest {key} mismatch")
    if not isinstance(manifest.get("canonical_generated_at"), str):
        raise RuntimeError("Tranche H canonical generated_at is missing")
    entries = manifest.get("files")
    if not isinstance(entries, list) or len(entries) != EXPECTED_EVIDENCE_COUNT:
        raise RuntimeError("Tranche H evidence count mismatch")
    canonical_paths = [entry.get("canonical_bundle_path") for entry in entries]
    if canonical_paths != sorted(canonical_paths):
        raise RuntimeError("Tranche H evidence manifest paths are not canonical")
    evidence_root = (repo_root() / EVIDENCE_ROOT).resolve()
    actual = {
        str(path.resolve().relative_to(repo_root()))
        for path in evidence_root.rglob("*")
        if path.is_file()
    }
    if actual != set(canonical_paths):
        raise RuntimeError("Unexpected or missing Tranche H evidence file")
    index = {}
    total = 0
    required_inventory_fields = {
        "schema", "row_count", "population", "time_period", "cutoff",
        "target_semantics", "controller_output_semantics", "source_model_inputs",
        "market_comparator_semantics", "odds_availability", "identity_fields",
        "outcomes_available_at_decision",
    }
    for entry in entries:
        provenance = entry.get("original_provenance_path")
        canonical = entry.get("canonical_bundle_path")
        size = entry.get("size_bytes")
        digest = entry.get("sha256")
        used_by = entry.get("used_by")
        if (
            provenance not in selected_paths
            or provenance in index
            or not isinstance(canonical, str)
            or not isinstance(size, int)
            or size < 0
            or not isinstance(digest, str)
            or len(digest) != 64
            or not isinstance(used_by, list)
            or len(used_by) != 1
            or used_by[0] not in TRANCHE_H_IDS
            or not entry.get("purpose")
            or not entry.get("evidence_class")
            or not required_inventory_fields <= set(entry)
            or entry.get("outcomes_available_at_decision") is not False
        ):
            raise RuntimeError("Invalid Tranche H evidence manifest entry")
        path = (repo_root() / canonical).resolve()
        try:
            path.relative_to(evidence_root)
        except ValueError as exc:
            raise RuntimeError("Tranche H evidence path escapes bundle") from exc
        if not path.is_file() or path.stat().st_size != size:
            raise RuntimeError(f"Tranche H evidence size mismatch: {canonical}")
        if sha256_file(path) != digest:
            raise RuntimeError(f"Tranche H evidence SHA-256 mismatch: {canonical}")
        total += size
        index[provenance] = {**entry, "physical_path": path}
    if set(index) != selected_paths or total != EXPECTED_EVIDENCE_BYTES:
        raise RuntimeError("Tranche H evidence inventory or byte total mismatch")
    for identifier, config in SOURCES.items():
        for provenance in config.values():
            if index[provenance]["used_by"] != [identifier]:
                raise RuntimeError("Tranche H evidence used_by mismatch")
    return manifest, index, selection


def evidence_path(provenance_path, evidence_index):
    try:
        return evidence_index[str(provenance_path)]["physical_path"]
    except KeyError as exc:
        raise RuntimeError(
            f"Unregistered Tranche H evidence provenance: {provenance_path}"
        ) from exc


def load_evidence_json(provenance_path, evidence_index):
    return _load_json(
        evidence_path(provenance_path, evidence_index), "Tranche H bundled evidence"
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
                    raise RuntimeError(f"Tranche H row {line_number} is not an object")
                rows.append(row)
    except (OSError, json.JSONDecodeError) as exc:
        raise RuntimeError("Tranche H row evidence is unreadable") from exc
    if not rows:
        raise RuntimeError("Tranche H row evidence is empty")
    return rows


def _finite(value, field):
    if isinstance(value, bool):
        raise RuntimeError(f"Invalid finite value {field}")
    try:
        result = float(value)
    except (TypeError, ValueError) as exc:
        raise RuntimeError(f"Invalid finite value {field}") from exc
    if not math.isfinite(result):
        raise RuntimeError(f"Invalid finite value {field}")
    return result


def _probability(value, field):
    result = _finite(value, field)
    if not 0.0 <= result <= 1.0:
        raise RuntimeError(f"Invalid probability {field}")
    return result


def _binary(value, field):
    if value in (0, 1, 0.0, 1.0, False, True):
        return int(value)
    raise RuntimeError(f"Invalid binary value {field}")


def _auc(labels, probabilities):
    positives = sum(labels)
    negatives = len(labels) - positives
    if not positives or not negatives:
        return None
    ordered = sorted(zip(probabilities, labels), key=lambda pair: pair[0])
    rank_sum = 0.0
    position = 1
    index = 0
    while index < len(ordered):
        end = index + 1
        while end < len(ordered) and ordered[end][0] == ordered[index][0]:
            end += 1
        average_rank = (position + position + end - index - 1) / 2.0
        rank_sum += average_rank * sum(label for _, label in ordered[index:end])
        position += end - index
        index = end
    return (rank_sum - positives * (positives + 1) / 2.0) / (positives * negatives)


def _quality(rows, probability_key):
    labels = [_binary(row["hit"], "hit") for row in rows]
    probabilities = [_probability(row[probability_key], probability_key) for row in rows]
    clipped = [min(max(value, 1e-9), 1.0 - 1e-9) for value in probabilities]
    n = len(rows)
    hit_rate = sum(labels) / n
    mean_probability = sum(probabilities) / n
    return {
        "n": n,
        "hit_rate": hit_rate,
        "mean_probability": mean_probability,
        "calibration_gap": hit_rate - mean_probability,
        "log_loss": -sum(
            label * math.log(value) + (1 - label) * math.log(1 - value)
            for label, value in zip(labels, clipped)
        ) / n,
        "brier": sum((label - value) ** 2 for label, value in zip(labels, probabilities)) / n,
        "roc_auc": _auc(labels, probabilities),
        "accuracy": sum((value >= 0.5) == bool(label) for label, value in zip(labels, probabilities)) / n,
    }


def _assert_close(actual, expected, label):
    if expected is None:
        if actual is not None:
            raise RuntimeError(f"{label} source metric mismatch")
        return
    if not math.isclose(float(actual), float(expected), rel_tol=0.0, abs_tol=METRIC_TOLERANCE):
        raise RuntimeError(f"{label} source metric mismatch")


def _identity_digest(identities):
    return sha256_payload(list(identities))


def _validate_rows(rows, probability_keys, expected_extra=frozenset()):
    base_keys = {
        "abs_probability_minus_market", "bookmaker_count", "bookmaker_odds",
        "candidate_id", "estimated_ev", "hit", "implied_probability", "kickoff",
        "league_identity", "local_date", "m17b_logit_probability",
        "m17c_hgb_probability", "market_family", "market_probability", "market_rank",
        "match_id", "outcome", "probability_minus_market", "rank_gap",
        "source_captured_at", "source_fit_end_exclusive", "source_fit_rows",
        "source_model_identity", "source_model_probability", "source_rank",
        "source_timing_class", "split", "top_outcome_agreement",
    }
    if set(rows[0]) != base_keys | set(expected_extra):
        raise RuntimeError("Tranche H row schema mismatch")
    identities = []
    by_split = {split: [] for split in SPLITS}
    matches_by_split = {split: set() for split in SPLITS}
    post_kickoff_sources = 0
    for row in rows:
        if set(row) != set(rows[0]):
            raise RuntimeError("Tranche H inconsistent row schema")
        split = row.get("split")
        if split not in by_split:
            raise RuntimeError("Tranche H unknown temporal split")
        try:
            kickoff = datetime.fromisoformat(row["kickoff"])
            low = datetime.fromisoformat(SPLIT_BOUNDS[split][0])
            high = datetime.fromisoformat(SPLIT_BOUNDS[split][1])
        except (TypeError, ValueError) as exc:
            raise RuntimeError("Tranche H invalid kickoff") from exc
        if kickoff.tzinfo is None or not low <= kickoff < high:
            raise RuntimeError("Tranche H split boundary violation")
        fit_end = datetime.fromisoformat(row["source_fit_end_exclusive"])
        annual_boundary = datetime(kickoff.year, 1, 1, tzinfo=timezone.utc)
        if fit_end > annual_boundary:
            raise RuntimeError("Tranche H future source-model fit detected")
        if row["source_captured_at"] is not None:
            captured = datetime.fromisoformat(row["source_captured_at"])
            if captured >= kickoff:
                post_kickoff_sources += 1
        if row["market_family"] not in {"1X2", "OU25"}:
            raise RuntimeError("Tranche H unsupported market family")
        expected_identity = (
            f"{int(row['match_id'])}|{row['kickoff']}|{row['market_family']}|{row['outcome']}"
        )
        if row["candidate_id"] != expected_identity:
            raise RuntimeError("Tranche H candidate identity mismatch")
        for key in probability_keys.values():
            _probability(row[key], key)
        _binary(row["hit"], "hit")
        odds = _finite(row["bookmaker_odds"], "bookmaker_odds")
        if odds <= 1.0:
            raise RuntimeError("Tranche H invalid bookmaker odds")
        identities.append(row["candidate_id"])
        by_split[split].append(row)
        matches_by_split[split].add(int(row["match_id"]))
    if len(identities) != len(set(identities)):
        raise RuntimeError("Tranche H duplicate candidate identity")
    split_sets = {split: {row["candidate_id"] for row in values} for split, values in by_split.items()}
    match_sets = matches_by_split
    for index, left in enumerate(SPLITS):
        for right in SPLITS[index + 1:]:
            if split_sets[left] & split_sets[right] or match_sets[left] & match_sets[right]:
                raise RuntimeError("Tranche H temporal population overlap")
    if post_kickoff_sources:
        raise RuntimeError("Tranche H post-kickoff source rows detected")
    populations = {}
    for split in SPLITS:
        selected = by_split[split]
        ids = [row["candidate_id"] for row in selected]
        populations[split] = {
            "n": len(selected),
            "matches": len(matches_by_split[split]),
            "date_range": [min(row["kickoff"] for row in selected), max(row["kickoff"] for row in selected)],
            "ordered_identity_sha256": _identity_digest(ids),
            "set_identity_sha256": _identity_digest(sorted(ids)),
            "market_families": dict(sorted(Counter(row["market_family"] for row in selected).items())),
        }
    return by_split, populations, identities


def _reconcile_quality(by_split, probability_keys, source_quality):
    result = {}
    for split in EVALUATION_SPLITS:
        result[split] = {}
        for name, key in probability_keys.items():
            computed = _quality(by_split[split], key)
            source = source_quality[split][name]
            if set(computed) != set(source):
                raise RuntimeError("Tranche H probability metric schema mismatch")
            for metric, value in computed.items():
                _assert_close(value, source[metric], f"{split} {name} {metric}")
            result[split][name] = computed
    return result


def _paired_market_comparisons(quality, model_names, populations):
    output = {}
    for split in EVALUATION_SPLITS:
        market = quality[split]["MARKET"]
        output[split] = {}
        for name in model_names:
            model = quality[split][name]
            output[split][name] = {
                "n": model["n"],
                "common_identity_sha256": populations[split]["ordered_identity_sha256"],
                "population_identity_verified": True,
                "target_identical": True,
                "labels_identical": True,
                "market_probability_definition": "component-median no-vig BOOKMAKER CLOSING consensus",
                "market_timestamp_cutoff": "CLOSING; exact capture timestamp unavailable",
                "controller_decision_timing": "historical pre-result score; exact market lead time unavailable",
                "brier_delta_model_minus_market": model["brier"] - market["brier"],
                "log_loss_delta_model_minus_market": model["log_loss"] - market["log_loss"],
                "auc_delta_model_minus_market": model["roc_auc"] - market["roc_auc"],
                "lower_proper_score_is_better": True,
            }
    return output


def _leakage_contract(report, populations):
    features = report["feature_inventory"]
    actual_features = set(features["numeric"]) | set(features["categorical"])
    if actual_features & FORBIDDEN_FEATURES:
        raise RuntimeError("Outcome-derived feature appears in V1 controller contract")
    if set(features["forbidden_columns"]) != FORBIDDEN_FEATURES:
        raise RuntimeError("V1 forbidden feature inventory mismatch")
    checks = report["leakage_checks"]
    required_true = (
        "candidate_identities_unique", "match_split_isolation",
        "same_kickoff_split_isolation",
    )
    required_false = (
        "prospective_ledgers_used", "rolling_performance_features_used",
        "target_or_result_features_used", "future_odds_used", "holdout_tuning",
    )
    if not all(checks.get(key) is True for key in required_true):
        raise RuntimeError("V1 leakage assertion mismatch")
    if not all(checks.get(key) is False for key in required_false):
        raise RuntimeError("V1 leakage assertion mismatch")
    if checks.get("meta_fit_splits") != ["TRAIN"] or checks.get("archive_holdout_fit_rows") != 0:
        raise RuntimeError("V1 controller fitting contaminated evaluation")
    return {
        "status": "PASS_WITH_EXACT_MARKET_TIMESTAMP_LIMITATION",
        "target_leakage": False,
        "future_match_statistics": False,
        "post_match_values": False,
        "settlement_derived_features": False,
        "outcome_conditioned_model_choice": False,
        "validation_threshold_selection": False,
        "archive_holdout_tuning": False,
        "source_models_annual_out_of_time": True,
        "meta_fit_splits": ["TRAIN"],
        "train_validation_identity_overlap_n": 0,
        "train_holdout_identity_overlap_n": 0,
        "validation_holdout_identity_overlap_n": 0,
        "train_identity_sha256": populations["TRAIN"]["ordered_identity_sha256"],
        "validation_identity_sha256": populations["VALIDATION"]["ordered_identity_sha256"],
        "holdout_identity_sha256": populations["ARCHIVE_HOLDOUT"]["ordered_identity_sha256"],
        "market_timestamp_safety": "SOURCE_CLASSIFIED_CLOSING_BUT_EXACT_CAPTURE_TIMESTAMP_UNAVAILABLE",
        "exact_market_lead_time_verified": False,
    }


def adapt_m17_v1(*, evidence_index, shared=None):
    config = SOURCES[M17_V1]
    report = load_evidence_json(config["report"], evidence_index)
    reproducibility = load_evidence_json(config["reproducibility"], evidence_index)
    split_counts = load_evidence_json(config["splits"], evidence_index)
    rows = load_evidence_rows(config["rows"], evidence_index)
    required_report = {
        "daily_cross_market_top_k", "dataset", "feature_inventory", "leakage_checks",
        "meta_replacements_vs_source", "probability_quality", "recommendation",
        "replacement_definition", "splits", "title", "version",
    }
    if set(report) != required_report or report.get("version") != "meta_controller_m17_v1":
        raise RuntimeError("V1 report schema mismatch")
    if reproducibility.get("hyperparameter_search") is not False or reproducibility.get("archive_holdout_tuning") is not False:
        raise RuntimeError("V1 reproducibility contract mismatch")
    by_split, populations, identities = _validate_rows(rows, V1_PROBABILITY_KEYS)
    if len(rows) != 89109 or _identity_digest(identities) != report["dataset"]["identity_sha256"]:
        raise RuntimeError("V1 row identity mismatch")
    for split in SPLITS:
        expected = report["splits"][split]
        source_count = split_counts[split]
        if populations[split]["n"] != expected["candidate_rows"] or populations[split]["matches"] != expected["matches"]:
            raise RuntimeError("V1 split population mismatch")
        if source_count != expected:
            raise RuntimeError("V1 split summary mismatch")
    quality = _reconcile_quality(by_split, V1_PROBABILITY_KEYS, report["probability_quality"])
    comparisons = _paired_market_comparisons(
        quality, (V1_LOGIT_ARM, "M17C_HGB"), populations
    )
    leakage = _leakage_contract(report, populations)
    if report["recommendation"] != "RESEARCH PROMISING — DO NOT FREEZE YET":
        raise RuntimeError("V1 source recommendation changed")
    odds_complete = all(
        row["bookmaker_odds"] is not None and row["hit"] is not None for row in rows
    )
    metrics = {
        "populations": populations,
        "probability_quality": quality,
        "paired_market_comparisons": comparisons,
        "controller_arms": {
            V1_LOGIT_ARM: {
                "arm_id": V1_LOGIT_ARM, "source_model": "REGULARIZED_LOGISTIC_CANDIDATE_CORRECTNESS",
                "coverage": 1.0, "abstains": False,
                "validation": quality["VALIDATION"][V1_LOGIT_ARM],
                "archive_holdout": quality["ARCHIVE_HOLDOUT"][V1_LOGIT_ARM],
            },
            "M17C_HGB": {
                "arm_id": "M17C_HGB", "source_model": "HIST_GRADIENT_BOOSTING_CANDIDATE_CORRECTNESS",
                "coverage": 1.0, "abstains": False,
                "validation": quality["VALIDATION"]["M17C_HGB"],
                "archive_holdout": quality["ARCHIVE_HOLDOUT"]["M17C_HGB"],
            },
        },
        "leakage_audit": leakage,
        "odds_safety": {
            "row_odds_present_and_valid": odds_complete,
            "settlement_labels_complete": True,
            "stake_convention_in_source": "flat one-unit stake",
            "silent_row_dropping_detected": False,
            "void_handling_explicit": False,
            "exact_odds_capture_time_available": False,
            "roi_complete": False,
            "roi_emitted": False,
            "reason": "Closing odds are populated, but exact capture timestamps and explicit void handling are unavailable.",
        },
        "reconciliation": {
            "source_metrics_independently_recomputed": True,
            "validation_and_holdout_separate": True,
            "paired_market_rows_verified": True,
        },
    }
    return {
        "state": TYPED_READY,
        "adapter": "META_CONTROLLER_HISTORICAL_VALIDATION_V1",
        "metric_family": "META_MODEL_CANDIDATE_CORRECTNESS_AND_RETROSPECTIVE_RERANKING",
        "evidence_scope": "HISTORICAL_META_VALIDATION",
        "prospective_validated": False,
        "product_validated": False,
        "controller_role": "CANDIDATE_CORRECTNESS_PROBABILITY_SCORER_USED_FOR_CROSS_MARKET_RERANKING",
        "controller_inputs": report["feature_inventory"],
        "controller_output": "Probability that one 1X2 or OU2.5 candidate outcome is correct; retrospective daily Top-K reranking is diagnostic, not a frozen action policy.",
        "target": report["dataset"]["target"],
        "training_population": populations["TRAIN"],
        "validation_population": populations["VALIDATION"],
        "archive_holdout_population": {**populations["ARCHIVE_HOLDOUT"], "untouched_for_model_fit": True, "prospective": False},
        "temporal_split": SPLIT_BOUNDS,
        "source_models_frozen_out_of_time": True,
        "threshold_provenance": "UNKNOWN_ORIGIN",
        "selection_policy_status": "RETROSPECTIVE_DESCRIPTIVE",
        "metrics": metrics,
        "result_direction": "MIXED_NON_REPLICATED_VS_MARKET",
        "historical_improvement_demonstrated": False,
        "limitations": [
            "Validation proper scores do not beat the market for either V1 arm.",
            f"{V1_LOGIT_ARM} is marginally better than market on archive-holdout proper scores, but the direction does not replicate across both evaluation epochs.",
            "Exact closing-odds capture timestamps and numeric lead times are unavailable.",
            "Top-K replacement and ROI tables are retrospective diagnostics, not prospective policy validation.",
            "Two meta-model arms and multiple Top-K policies create multiplicity; no new significance claim is made.",
        ],
        "evidence": {
            "classification": "STRONG_HISTORICAL",
            "paths": [evidence_index[path]["canonical_bundle_path"] for path in config.values()],
        },
        "_runtime": {"rows": rows, "identities": identities},
    }


def _abstention_summary(report):
    output = {}
    policies = report["abstention_policies"]
    if report.get("accuracy_coverage_frontier") != policies:
        raise RuntimeError("V2 abstention/frontier identity mismatch")
    for split in EVALUATION_SPLITS:
        output[split] = {}
        for model, thresholds in policies[split].items():
            output[split][model] = {}
            for policy, item in thresholds.items():
                selected = item["selected"]
                candidates = item["candidates"]
                _assert_close(item["coverage"], selected / candidates if candidates else None, f"{split} {model} {policy} coverage")
                output[split][model][policy] = {
                    "threshold": item["threshold"],
                    "candidates": candidates,
                    "selected": selected,
                    "abstained": candidates - selected,
                    "coverage": item["coverage"],
                    "abstention_rate": 1.0 - item["coverage"],
                    "accuracy": item["accuracy"],
                    "calibration": item["calibration"],
                    "policy_provenance": "UNKNOWN_ORIGIN",
                    "scientific_status": "RETROSPECTIVE_DESCRIPTIVE",
                }
    return output


def adapt_m17_v2(*, evidence_index, shared):
    config = SOURCES[M17_V2]
    report = load_evidence_json(config["report"], evidence_index)
    reproducibility = load_evidence_json(config["reproducibility"], evidence_index)
    dataset_manifest = load_evidence_json(config["dataset_manifest"], evidence_index)
    rows = load_evidence_rows(config["rows"], evidence_index)
    required_report = {
        "abstention_policies", "accuracy_coverage_frontier", "daily_topk",
        "dataset_splits", "disagreement_regimes", "excluded_markets",
        "included_markets", "leakage_audit", "market_family_decomposition",
        "market_family_topk", "meta_replacements_vs_market", "pairwise_confidence",
        "phase1_baseline", "probability_quality", "recommendation",
        "residual_meta_model", "robustness", "statistical_uncertainty", "title", "version",
    }
    if set(report) != required_report or report.get("version") != "meta_controller_m17_v2":
        raise RuntimeError("V2 report schema mismatch")
    if reproducibility.get("hyperparameter_search") is not False or reproducibility.get("holdout_tuning") is not False:
        raise RuntimeError("V2 reproducibility contract mismatch")
    by_split, populations, identities = _validate_rows(
        rows, V2_PROBABILITY_KEYS, {"m17r_logit_probability", "m17r_logit_correction"}
    )
    if len(rows) != 89109 or _identity_digest(identities) != dataset_manifest.get("candidate_identity_sha256"):
        raise RuntimeError("V2 row identity mismatch")
    if dataset_manifest.get("phase1") != report.get("phase1_baseline"):
        raise RuntimeError("V2 Phase-1 provenance mismatch")
    phase1 = report["phase1_baseline"]
    if (
        phase1.get("dataset_sha256") != evidence_index[SOURCES[M17_V1]["rows"]]["sha256"]
        or phase1.get("report_sha256") != evidence_index[SOURCES[M17_V1]["report"]]["sha256"]
        or phase1.get("dataset_identity_sha256") != _identity_digest(shared["identities"])
        or phase1.get("artifacts_read_only") is not True
    ):
        raise RuntimeError("V2 immutable Phase-1 input mismatch")
    if identities != shared["identities"]:
        raise RuntimeError("V1/V2 ordered candidate identity mismatch")
    v1_rows = shared["rows"]
    for left, right in zip(v1_rows, rows):
        for key, value in left.items():
            if right.get(key) != value:
                raise RuntimeError(f"V1/V2 paired row mismatch: {key}")
    for split in SPLITS:
        expected = report["dataset_splits"][split]
        if populations[split]["n"] != expected["candidate_rows"] or populations[split]["matches"] != expected["matches"]:
            raise RuntimeError("V2 split population mismatch")
    quality = _reconcile_quality(by_split, V2_PROBABILITY_KEYS, report["probability_quality"])
    comparisons = _paired_market_comparisons(
        quality, (V1_LOGIT_ARM, "M17C_HGB", "M17R_LOGIT"), populations
    )
    leakage = report["leakage_audit"]
    if (
        leakage.get("meta_fit_splits") != ["TRAIN"]
        or leakage.get("archive_holdout_fit_rows") != 0
        or leakage.get("result_or_target_features_used") is not False
        or leakage.get("future_odds_used") is not False
        or leakage.get("phase1_artifacts_untouched") is not True
    ):
        raise RuntimeError("V2 leakage contract mismatch")
    residual = report["residual_meta_model"]
    if residual.get("fit_splits") != ["TRAIN"] or residual.get("formulation") != "logit(p)=logit(market_probability)+correction(features)":
        raise RuntimeError("V2 residual architecture mismatch")
    if report["recommendation"] != "NO EVIDENCE OF VALUE OVER MARKET":
        raise RuntimeError("V2 negative recommendation changed")
    abstention = _abstention_summary(report)
    metrics = {
        "phases": {
            "PHASE_1_IMMUTABLE_BASELINE": {
                "population_identity_sha256": phase1["dataset_identity_sha256"],
                "artifact_commit": phase1["commit"],
                "artifacts_read_only": True,
                "population": populations,
                "models": ["MARKET", "SOURCE_MODEL", V1_LOGIT_ARM, "M17C_HGB"],
            },
            "PHASE_2_RESIDUAL_EVALUATION": {
                "population_identity_sha256": _identity_digest(identities),
                "population": populations,
                "model": "M17R_LOGIT",
                "comparator": "MARKET_ON_IDENTICAL_ROWS",
                "result_direction": "NEGATIVE_NON_REPLICATED_VS_MARKET",
            },
        },
        "probability_quality": quality,
        "paired_market_comparisons": comparisons,
        "controller_arms": {
            "M17R_LOGIT": {
                "arm_id": "M17R_LOGIT",
                "source_model": "REGULARIZED_LOGISTIC_CORRECTION_TO_MARKET_LOGIT",
                "coverage": 1.0,
                "validation": quality["VALIDATION"]["M17R_LOGIT"],
                "archive_holdout": quality["ARCHIVE_HOLDOUT"]["M17R_LOGIT"],
                "market_comparison": comparisons,
                "uncertainty": report["statistical_uncertainty"],
            },
        },
        "abstention_diagnostics": abstention,
        "leakage_audit": {
            "status": "PASS_WITH_EXACT_MARKET_TIMESTAMP_LIMITATION",
            "target_leakage": False,
            "future_match_statistics": False,
            "post_match_values": False,
            "settlement_derived_features": False,
            "outcome_conditioned_model_choice": False,
            "validation_threshold_selection": False,
            "archive_holdout_tuning": False,
            "phase1_artifacts_untouched": True,
            "meta_fit_splits": ["TRAIN"],
            "validation_holdout_identity_overlap_n": 0,
            "exact_market_lead_time_verified": False,
            "market_timestamp_safety": "SOURCE_CLASSIFIED_CLOSING_BUT_EXACT_CAPTURE_TIMESTAMP_UNAVAILABLE",
        },
        "odds_safety": {
            "row_odds_present_and_valid": True,
            "settlement_labels_complete": True,
            "stake_convention_in_source": "flat one-unit stake",
            "silent_row_dropping_detected": False,
            "void_handling_explicit": False,
            "exact_odds_capture_time_available": False,
            "roi_complete": False,
            "roi_emitted": False,
            "reason": "Source ROI diagnostics are not promoted because exact odds timing and explicit void handling are unavailable.",
        },
        "reconciliation": {
            "source_metrics_independently_recomputed": True,
            "paired_market_rows_verified": True,
            "phase_populations_kept_separate": True,
        },
    }
    return {
        "state": TYPED_READY,
        "adapter": "META_CONTROLLER_MARKET_RESIDUAL_HISTORICAL_VALIDATION_V2",
        "metric_family": "MARKET_RESIDUAL_CANDIDATE_CORRECTNESS_AND_RETROSPECTIVE_ROUTING",
        "evidence_scope": "HISTORICAL_META_VALIDATION",
        "prospective_validated": False,
        "product_validated": False,
        "controller_role": "MARKET_RESIDUAL_CANDIDATE_CORRECTNESS_SCORER_USED_FOR_RERANKING_AND_DESCRIPTIVE_ABSTENTION",
        "architecture_change_from_v1": "Replaces free-standing correctness models with one L2-regularized logistic correction added to logit(market_probability); Phase-1 rows and V1 scores remain immutable comparators.",
        "controller_inputs": {
            "offset": "logit(market_probability)",
            "features": residual["feature_names"],
            "forbidden_outcome_fields": sorted(FORBIDDEN_FEATURES),
        },
        "controller_output": "Market-anchored probability that a candidate outcome is correct; thresholds and Top-K routes are retrospective diagnostics only.",
        "target": "hit: candidate outcome equals settled final result",
        "training_population": populations["TRAIN"],
        "validation_population": populations["VALIDATION"],
        "archive_holdout_population": {**populations["ARCHIVE_HOLDOUT"], "untouched_for_model_fit": True, "prospective": False},
        "temporal_split": SPLIT_BOUNDS,
        "source_models_frozen_out_of_time": True,
        "threshold_provenance": "UNKNOWN_ORIGIN",
        "selection_policy_status": "RETROSPECTIVE_DESCRIPTIVE",
        "metrics": metrics,
        "result_direction": "NEGATIVE_NON_REPLICATED_VS_MARKET",
        "historical_improvement_demonstrated": False,
        "limitations": [
            "M17R is worse than market on both proper scores in validation and better in archive holdout; market superiority therefore does not replicate.",
            "Source bootstrap intervals compare M17R with market, not M17R with each V1 arm.",
            "Exact closing-odds capture timestamps and numeric lead times are unavailable.",
            "Eight thresholds across multiple arms and two epochs are descriptive and multiplicity-sensitive.",
            "No threshold, Top-K route, or abstention policy is prospectively validated.",
        ],
        "evidence": {
            "classification": "STRONG_HISTORICAL",
            "paths": [evidence_index[path]["canonical_bundle_path"] for path in config.values()],
        },
        "_runtime": {"rows": rows, "identities": identities},
    }


TRANCHE_H_ADAPTERS = {M17_V1: adapt_m17_v1, M17_V2: adapt_m17_v2}


def load_tranche_g_predecessors():
    path = repo_root() / TRANCHE_G_PATH
    payload = _load_json(path, "Tranche G predecessor")
    if sha256_file(path) != PREDECESSOR_SHA256:
        raise RuntimeError("Frozen Tranche G predecessor SHA-256 mismatch")
    units = payload.get("units")
    if not isinstance(units, list) or len(units) != 52:
        raise RuntimeError("Tranche G predecessor unit inventory mismatch")
    if len({row.get("analysis_unit_id") for row in units}) != 52:
        raise RuntimeError("Tranche G predecessor identifiers are not unique")
    if not TRANCHE_H_IDS <= set(payload.get("adapter_backlog", [])):
        raise RuntimeError("Tranche H targets absent from frozen G backlog")
    return payload


def _lineage(v1, v2):
    v1_ids = v1["_runtime"]["identities"]
    v2_ids = v2["_runtime"]["identities"]
    common = sorted(set(v1_ids) & set(v2_ids))
    quality1 = v1["metrics"]["probability_quality"]
    quality2 = v2["metrics"]["probability_quality"]
    v2_beats_v1_point_estimates = all(
        quality2[split]["M17R_LOGIT"][metric]
        < min(quality1[split][name][metric] for name in (V1_LOGIT_ARM, "M17C_HGB"))
        for split in EVALUATION_SPLITS
        for metric in ("log_loss", "brier")
    )
    return {
        "relationship": "DIRECT_SUCCESSOR_ON_IDENTICAL_PHASE_1_ROWS",
        "common_identity_n": len(common),
        "v1_only_n": len(set(v1_ids) - set(v2_ids)),
        "v2_only_n": len(set(v2_ids) - set(v1_ids)),
        "ordered_identity_sha256": _identity_digest(v1_ids),
        "set_identity_sha256": _identity_digest(common),
        "same_target": True,
        "same_cutoff": True,
        "same_market_comparator": True,
        "same_source_models": True,
        "same_controller_decision_space": True,
        "direct_paired_comparison_valid": True,
        "architecture_change": "V2 adds a single market-logit offset residual correction; V1 fits free-standing logistic and HGB candidate-correctness scorers.",
        "v2_beats_both_v1_arms_on_brier_and_logloss_in_both_evaluation_epochs": v2_beats_v1_point_estimates,
        "v1_v2_statistical_interval_available": False,
        "evolutionary_probability_quality_improvement_demonstrated": v2_beats_v1_point_estimates,
        "evolutionary_decision_quality_improvement_demonstrated": False,
        "market_superiority_demonstrated": False,
    }


def _public_adapter(adapter):
    return {key: value for key, value in adapter.items() if key != "_runtime"}


def build_tranche_h_audit():
    manifest, evidence_index, selection = verify_evidence_bundle()
    predecessor_payload = load_tranche_g_predecessors()
    v1 = TRANCHE_H_ADAPTERS[M17_V1](evidence_index=evidence_index, shared=None)
    v2 = TRANCHE_H_ADAPTERS[M17_V2](evidence_index=evidence_index, shared=v1["_runtime"])
    adapted = {M17_V1: _public_adapter(v1), M17_V2: _public_adapter(v2)}
    lineage = _lineage(v1, v2)
    reports = []
    for predecessor in predecessor_payload["units"]:
        identifier = predecessor["analysis_unit_id"]
        if identifier not in TRANCHE_H_IDS:
            reports.append(predecessor)
            continue
        reports.append({
            "analysis_unit_id": identifier,
            "unit_role": predecessor["unit_role"],
            "typed_adapter_family": predecessor["typed_adapter_family"],
            "scientific_status": predecessor.get("scientific_status"),
            **adapted[identifier],
        })
    if len(reports) != 52 or len({row["analysis_unit_id"] for row in reports}) != 52:
        raise RuntimeError("Tranche H output unit inventory mismatch")
    by_id = {row["analysis_unit_id"]: row for row in reports}
    if any(by_id[identifier]["state"] != TYPED_READY for identifier in TRANCHE_H_IDS):
        raise RuntimeError("Tranche H target unresolved")
    state_counts = Counter(row["state"] for row in reports)
    adapter_counts = Counter((row.get("adapter") or "NONE") for row in reports)
    backlog = sorted(row["analysis_unit_id"] for row in reports if row["state"] == NEEDS_TYPED_ADAPTER)
    zero = sorted(row["analysis_unit_id"] for row in reports if row["state"] == ZERO_SETTLED)
    expected_backlog = sorted(set(predecessor_payload["adapter_backlog"]) - TRANCHE_H_IDS)
    if backlog != expected_backlog or len(backlog) != 5:
        raise RuntimeError("Expected exactly 5 unresolved units after Tranche H")
    payload = {
        "schema_version": SCHEMA_VERSION,
        "audit_version": AUDIT_VERSION,
        "pass": PASS_NAME,
        "generated_at": manifest["canonical_generated_at"],
        "input_contract": {
            "analysis_units": len(reports),
            "immutable_base_commit": IMMUTABLE_BASE_COMMIT,
            "target_selection_path": str(TARGET_SELECTION_PATH),
            "target_selection_sha256": sha256_file(repo_root() / TARGET_SELECTION_PATH),
            "target_selection_source_tranche_d_sha256": selection["source_tranche_d_sha256"],
            "evidence_manifest_path": str(EVIDENCE_MANIFEST_PATH),
            "evidence_manifest_sha256": sha256_file(repo_root() / EVIDENCE_MANIFEST_PATH),
            "evidence_count": manifest["evidence_count"],
            "evidence_bytes": manifest["total_bytes"],
            "tranche_g_path": str(TRANCHE_G_PATH),
            "tranche_g_sha256": PREDECESSOR_SHA256,
            "tranche_g_pass_b2_sha256": predecessor_payload["pass_b2_sha256"],
        },
        "tranche_h_contract": {
            "requested_units": sorted(TRANCHE_H_IDS),
            "resolved_units": sorted(TRANCHE_H_IDS),
            "evidence_scope": "HISTORICAL_META_VALIDATION",
            "prospective_validated": False,
            "product_validated": False,
            "model_refit": False,
            "threshold_search": False,
            "winner_selection": False,
            "predecessor_source": "FROZEN_TRANCHE_G_ARTIFACT",
            "predecessor_units_carried_forward": len(reports) - len(TRANCHE_H_IDS),
            "predecessor_adapters_executed": False,
        },
        "lineage": lineage,
        "summary": {
            "analysis_units": len(reports),
            "typed_ready": state_counts[TYPED_READY],
            "non_predictive_ready": state_counts[NON_PREDICTIVE_READY],
            "zero_settled": len(zero),
            "needs_typed_adapter": len(backlog),
            "tranche_h_requested": len(TRANCHE_H_IDS),
            "tranche_h_resolved": len(TRANCHE_H_IDS),
            "state_counts": dict(sorted(state_counts.items())),
            "adapter_counts": dict(sorted(adapter_counts.items())),
        },
        "units": reports,
        "adapter_backlog": backlog,
        "zero_settled": zero,
        "scientific_guard": {
            "validation_and_archive_holdout_separate": True,
            "phase_1_and_phase_2_separate": True,
            "same_population_paired_comparisons_only": True,
            "retrospective_threshold_search_performed": False,
            "retrospective_winner_selection_detected": False,
            "threshold_policies_promoted": False,
            "negative_evidence_preserved": True,
            "incomplete_roi_suppressed": True,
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
    v1 = by_id[M17_V1]
    v2 = by_id[M17_V2]
    summary = payload["summary"]
    lineage = payload["lineage"]
    return "\n".join([
        "=" * 120,
        "MAGICSCORE FULL MODEL AUDIT",
        "PASS B.2 — TRANCHE H / META CONTROLLER M17 V1 + V2",
        "=" * 120,
        "HISTORICAL META VALIDATION / NOT PROSPECTIVE / NOT PRODUCT VALIDATION",
        "",
        f"Pass B.2 SHA256: {payload['pass_b2_sha256']}",
        f"Analysis units: {summary['analysis_units']}",
        f"Typed ready: {summary['typed_ready']}",
        f"Needs adapter: {summary['needs_typed_adapter']}",
        "",
        f"M17 V1 ROLE={v1['controller_role']}",
        f"M17 V1 RESULT={v1['result_direction']} ROI_COMPLETE={v1['metrics']['odds_safety']['roi_complete']}",
        f"M17 V2 ROLE={v2['controller_role']}",
        f"M17 V2 RESULT={v2['result_direction']} ROI_COMPLETE={v2['metrics']['odds_safety']['roi_complete']}",
        "",
        f"V1/V2 COMMON N={lineage['common_identity_n']} V1_ONLY={lineage['v1_only_n']} V2_ONLY={lineage['v2_only_n']}",
        f"Identity SHA256: {lineage['ordered_identity_sha256']}",
        f"Direct paired comparison valid: {lineage['direct_paired_comparison_valid']}",
        f"V2 point-estimate probability improvement over V1: {lineage['evolutionary_probability_quality_improvement_demonstrated']}",
        "Market superiority demonstrated: False",
        "No fitting, threshold search, winner selection, DB, network, ROI promotion, or predecessor adapter execution.",
    ]) + "\n"


def write_tranche_h_report(payload):
    root = repo_root() / OUTPUT_ROOT
    root.mkdir(parents=True, exist_ok=True)
    json_path = root / "typed_performance.json"
    text_path = root / "typed_performance.txt"
    backlog_path = root / "typed_adapter_backlog.json"
    json_path.write_text(
        json.dumps(payload, ensure_ascii=False, indent=2, sort_keys=True, allow_nan=False) + "\n",
        encoding="utf-8",
    )
    text_path.write_text(text_report(payload), encoding="utf-8")
    backlog_path.write_text(
        json.dumps(
            {"needs_typed_adapter": payload["adapter_backlog"], "zero_settled": payload["zero_settled"]},
            ensure_ascii=False, indent=2, sort_keys=True,
        ) + "\n",
        encoding="utf-8",
    )
    return json_path, text_path, backlog_path
