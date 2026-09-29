from __future__ import annotations

import gzip
import hashlib
import json
import math

from collections import Counter
from datetime import datetime
from pathlib import Path

from django.conf import settings

from predictions.services.full_model_audit_performance_typed import (
    NEEDS_TYPED_ADAPTER,
    NON_PREDICTIVE_READY,
    TYPED_READY,
    ZERO_SETTLED,
)


SCHEMA_VERSION = "magicscore_full_model_audit_pass_b2_typed_v5"
AUDIT_VERSION = "FULL_MODEL_AUDIT_PASS_B2"
PASS_NAME = "TYPED_PERFORMANCE_ADAPTERS_TRANCHE_E"
EVIDENCE_MANIFEST_SCHEMA = "magicscore_tranche_e_evidence_manifest_v1"
IMMUTABLE_BASE_COMMIT = "2470b34508ab620b377581d8990ff2f6f1d08b69"
PREDECESSOR_SHA256 = "84b5d3f1123ad1cb6e7a6aeb1bb48bcb8c760b093460177ae44a9a314eab15af"
EXPECTED_EVIDENCE_COUNT = 8
EXPECTED_EVIDENCE_BYTES = 439839
METRIC_TOLERANCE = 1e-12
COMPLEMENT_TOLERANCE = 1e-12

OUTPUT_ROOT = Path(
    "artifacts/audits/full_model_audit_v1/pass_b2_typed_tranche_e"
)
EVIDENCE_ROOT = OUTPUT_ROOT / "evidence"
EVIDENCE_MANIFEST_PATH = OUTPUT_ROOT / "evidence_manifest.json"
TRANCHE_D_PATH = Path(
    "artifacts/audits/full_model_audit_v1/"
    "pass_b2_typed_tranche_d/typed_performance.json"
)
TARGET_SELECTION_PATH = Path(
    "artifacts/audits/full_model_audit_v1/tranche_e_target_selection.json"
)

TRANCHE_E_IDS = frozenset({
    "COHERENT_TOTALS_M16",
    "COHERENT_TOTALS_M16_COMPACT",
    "COHERENT_TOTALS_M16_RICH",
    "COHERENT_TOTALS_M16_XG",
})

VARIANTS = {
    "COHERENT_TOTALS_M16": {
        "variant": "BASE",
        "report": (
            "artifacts/model_arena/coherent_totals_m16_v1/"
            "m16g_time_validation.json"
        ),
        "rows": (
            "artifacts/model_arena/coherent_totals_m16_v1/"
            "m16g_25_validation_over.jsonl.gz"
        ),
        "expected_n": 1685,
        "summary_metrics": "quality",
        "model_summary": "M16G",
        "model_probability": "m16g_probability_over",
        "complement_probability": "m16g_probability_under",
        "comparators": {
            "MARKET": "market_probability",
            "M14": "m14_probability",
            "M2B": "m2b_total_probability",
        },
        "population_type": "TIME_CUT_VALIDATION",
        "population_restriction": "EXACT_1685_ROW_POST_CUTOFF_VALIDATION",
        "cutoff_key": "cutoff",
        "summary_pass_key": "primary_pass",
    },
    "COHERENT_TOTALS_M16_COMPACT": {
        "variant": "COMPACT",
        "report": (
            "artifacts/model_arena/coherent_totals_m16_compact_dev_v1/"
            "m16g_compact_walk_forward.json"
        ),
        "rows": (
            "artifacts/model_arena/coherent_totals_m16_compact_dev_v1/"
            "m16g_compact_oof.jsonl.gz"
        ),
        "expected_n": 581,
        "summary_metrics": "aggregate",
        "model_summary": "M16G_COMPACT",
        "model_probability": "m16g_compact_probability",
        "complement_probability": None,
        "comparators": {
            "MARKET": "market_probability",
            "M14": "m14_probability",
            "M2B": "m2b_probability",
            "M16G_BASE": "m16g_base_probability",
        },
        "population_type": "FOUR_FOLD_PRE_CUTOFF_OOF",
        "population_restriction": "EXACT_581_ROW_COMPACT_ELIGIBLE_OOF",
        "cutoff_key": "development_end_exclusive",
        "summary_pass_key": "development_pass",
    },
    "COHERENT_TOTALS_M16_RICH": {
        "variant": "RICH",
        "report": (
            "artifacts/model_arena/coherent_totals_m16_rich_v2/"
            "m16g_rich_validation.json"
        ),
        "rows": (
            "artifacts/model_arena/coherent_totals_m16_rich_v2/"
            "m16g_rich_25_validation.jsonl.gz"
        ),
        "expected_n": 514,
        "summary_metrics": "quality",
        "model_summary": "M16G_RICH",
        "model_probability": "m16g_rich_probability",
        "complement_probability": "m16g_rich_under_probability",
        "comparators": {
            "MARKET": "market_probability",
            "M14": "m14_probability",
            "M2B": "m2b_total_probability",
            "M16G_FULL": "m16g_full_probability",
            "M16G_SUBSET": "m16g_subset_probability",
        },
        "population_type": "FIXED_RICH_ELIGIBLE_TIME_CUT_SUBSET",
        "population_restriction": "EXACT_514_ROW_RICH_FEATURE_ELIGIBLE_SUBSET",
        "cutoff_key": "cutoff",
        "summary_pass_key": "primary_pass",
    },
    "COHERENT_TOTALS_M16_XG": {
        "variant": "XG",
        "report": (
            "artifacts/model_arena/coherent_totals_m16_xg_dev_v1/"
            "m16x_walk_forward.json"
        ),
        "rows": (
            "artifacts/model_arena/coherent_totals_m16_xg_dev_v1/"
            "m16x_oof.jsonl.gz"
        ),
        "expected_n": 508,
        "summary_metrics": "aggregate",
        "model_summary": "M16X",
        "model_probability": "m16x_probability",
        "complement_probability": None,
        "comparators": {
            "MARKET": "market_probability",
            "M14": "m14_probability",
            "M2B": "m2b_probability",
            "M16G_BASE": "m16g_base_probability",
        },
        "population_type": "FOUR_FOLD_PRE_CUTOFF_XG_ELIGIBLE_OOF",
        "population_restriction": "EXACT_508_ROW_XG_ELIGIBLE_OOF",
        "cutoff_key": "development_end_exclusive",
        "summary_pass_key": "development_pass",
    },
}


def repo_root() -> Path:
    return Path(settings.BASE_DIR).resolve()


def canonical_bytes(value) -> bytes:
    return json.dumps(
        value,
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
    ).encode("utf-8")


def sha256_payload(value) -> str:
    return hashlib.sha256(canonical_bytes(value)).hexdigest()


def sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        while True:
            block = handle.read(1024 * 1024)
            if not block:
                break
            digest.update(block)
    return digest.hexdigest()


def _load_json(path: Path, label: str):
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise RuntimeError(f"{label} is unreadable: {path}") from exc


def _selection_inventory():
    path = repo_root() / TARGET_SELECTION_PATH
    payload = _load_json(path, "Tranche E target selection")

    selected = payload.get("recommended_tranche_e")
    if not isinstance(selected, list):
        raise RuntimeError("Tranche E target selection is missing its inventory")

    ids = [item.get("analysis_unit_id") for item in selected]
    if set(ids) != TRANCHE_E_IDS or len(ids) != len(TRANCHE_E_IDS):
        raise RuntimeError("Tranche E target selection unit set mismatch")

    paths = []
    for item in selected:
        evidence = item.get("evidence_artifacts")
        if not isinstance(evidence, list) or len(evidence) != 2:
            raise RuntimeError("Tranche E target evidence inventory is invalid")
        paths.extend(evidence)

    if len(paths) != EXPECTED_EVIDENCE_COUNT or len(set(paths)) != len(paths):
        raise RuntimeError("Tranche E target evidence inventory is not exact")

    if payload.get("source_tranche_d_sha256") != PREDECESSOR_SHA256:
        raise RuntimeError("Tranche E target selection predecessor mismatch")

    return payload, set(paths)


def verify_evidence_bundle():
    """Validate the complete canonical bundle before an adapter may run."""
    predecessor_path = repo_root() / TRANCHE_D_PATH
    if not predecessor_path.is_file():
        raise RuntimeError("Frozen Tranche D predecessor is missing")
    if sha256_file(predecessor_path) != PREDECESSOR_SHA256:
        raise RuntimeError("Frozen Tranche D predecessor SHA-256 mismatch")

    selection, selected_paths = _selection_inventory()
    manifest_path = repo_root() / EVIDENCE_MANIFEST_PATH
    manifest = _load_json(manifest_path, "Tranche E evidence manifest")

    required_scalars = {
        "schema_version": EVIDENCE_MANIFEST_SCHEMA,
        "pass_name": PASS_NAME,
        "immutable_base_commit": IMMUTABLE_BASE_COMMIT,
        "predecessor_tranche": "PASS_B2_TYPED_TRANCHE_D",
        "predecessor_sha256": PREDECESSOR_SHA256,
        "evidence_count": EXPECTED_EVIDENCE_COUNT,
        "total_bytes": EXPECTED_EVIDENCE_BYTES,
    }
    for key, expected in required_scalars.items():
        if manifest.get(key) != expected:
            raise RuntimeError(f"Tranche E evidence manifest {key} mismatch")

    generated_at = manifest.get("canonical_generated_at")
    if not isinstance(generated_at, str) or not generated_at:
        raise RuntimeError("Tranche E canonical generated_at is missing")

    entries = manifest.get("files")
    if not isinstance(entries, list) or len(entries) != EXPECTED_EVIDENCE_COUNT:
        raise RuntimeError("Tranche E evidence count mismatch")

    canonical_paths = [
        entry.get("canonical_bundle_path")
        for entry in entries
        if isinstance(entry, dict)
    ]
    if len(canonical_paths) != len(entries) or canonical_paths != sorted(canonical_paths):
        raise RuntimeError("Tranche E evidence manifest paths are not canonical")

    evidence_root = (repo_root() / EVIDENCE_ROOT).resolve()
    actual_files = {
        str(path.resolve().relative_to(repo_root()))
        for path in evidence_root.rglob("*")
        if path.is_file()
    }
    if actual_files != set(canonical_paths):
        raise RuntimeError("Unexpected or missing Tranche E evidence file")

    index = {}
    total_bytes = 0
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
            or used_by[0] not in TRANCHE_E_IDS
            or not entry.get("evidence_class")
            or not entry.get("purpose")
        ):
            raise RuntimeError("Invalid Tranche E evidence manifest entry")

        path = (repo_root() / canonical).resolve()
        try:
            path.relative_to(evidence_root)
        except ValueError as exc:
            raise RuntimeError("Tranche E evidence path escapes bundle") from exc

        if not path.is_file():
            raise RuntimeError(f"Tranche E evidence file is missing: {canonical}")
        if path.stat().st_size != expected_size:
            raise RuntimeError(f"Tranche E evidence size mismatch: {canonical}")
        if sha256_file(path) != expected_sha:
            raise RuntimeError(f"Tranche E evidence SHA-256 mismatch: {canonical}")

        total_bytes += expected_size
        index[provenance] = {**entry, "physical_path": path}

    if set(index) != selected_paths:
        raise RuntimeError("Tranche E evidence provenance set mismatch")
    if total_bytes != EXPECTED_EVIDENCE_BYTES:
        raise RuntimeError("Tranche E evidence total byte count mismatch")

    expected_usage = {
        path: identifier
        for identifier, config in VARIANTS.items()
        for path in (config["report"], config["rows"])
    }
    if set(expected_usage) != selected_paths:
        raise RuntimeError("Tranche E adapter inventory diverges from target selection")
    for path, identifier in expected_usage.items():
        if index[path]["used_by"] != [identifier]:
            raise RuntimeError("Tranche E evidence used_by mismatch")

    return manifest, index, selection


def evidence_path(provenance_path, evidence_index):
    try:
        return evidence_index[str(provenance_path)]["physical_path"]
    except KeyError as exc:
        raise RuntimeError(
            f"Unregistered Tranche E evidence provenance: {provenance_path}"
        ) from exc


def load_evidence_json(provenance_path, evidence_index):
    return _load_json(
        evidence_path(provenance_path, evidence_index),
        "Tranche E bundled evidence",
    )


def load_evidence_rows(provenance_path, evidence_index):
    rows = []
    try:
        with gzip.open(
            evidence_path(provenance_path, evidence_index),
            "rt",
            encoding="utf-8",
        ) as handle:
            for line_number, line in enumerate(handle, start=1):
                if not line.strip():
                    continue
                row = json.loads(line)
                if not isinstance(row, dict):
                    raise RuntimeError(
                        f"Tranche E evidence row {line_number} is not an object"
                    )
                rows.append(row)
    except (OSError, json.JSONDecodeError) as exc:
        raise RuntimeError("Tranche E row evidence is unreadable") from exc
    return rows


def _finite_probability(value, field):
    if isinstance(value, bool):
        raise RuntimeError(f"Invalid probability {field}")
    try:
        value = float(value)
    except (TypeError, ValueError) as exc:
        raise RuntimeError(f"Invalid probability {field}") from exc
    if not math.isfinite(value) or not 0.0 <= value <= 1.0:
        raise RuntimeError(f"Invalid probability {field}")
    return value


def _binary_target(value):
    if isinstance(value, bool):
        return int(value)
    if value in (0, 1, 0.0, 1.0):
        return int(value)
    raise RuntimeError("Invalid O/U 2.5 binary target")


def _roc_auc(targets, probabilities):
    positives = sum(targets)
    negatives = len(targets) - positives
    if not positives or not negatives:
        return None

    ordered = sorted(zip(probabilities, targets), key=lambda item: item[0])
    positive_rank_sum = 0.0
    index = 0
    while index < len(ordered):
        end = index + 1
        while end < len(ordered) and ordered[end][0] == ordered[index][0]:
            end += 1
        average_rank = ((index + 1) + end) / 2.0
        positive_rank_sum += average_rank * sum(
            target for _, target in ordered[index:end]
        )
        index = end

    return (
        positive_rank_sum - positives * (positives + 1) / 2.0
    ) / (positives * negatives)


def binary_metrics(targets, probabilities):
    n = len(targets)
    if not n or len(probabilities) != n:
        raise RuntimeError("Invalid Tranche E metric population")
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
        "outcome_prevalence": prevalence,
        "mean_predicted_probability": mean_probability,
        "calibration_gap_absolute": abs(prevalence - mean_probability),
        "accuracy_at_0_5": accuracy,
        "brier": brier,
        "logloss": logloss,
        "roc_auc": _roc_auc(targets, probabilities),
    }


def _assert_close(actual, expected, label):
    if actual is None or expected is None:
        if actual != expected:
            raise RuntimeError(f"Tranche E metric mismatch: {label}")
        return
    if not math.isclose(
        float(actual),
        float(expected),
        rel_tol=METRIC_TOLERANCE,
        abs_tol=METRIC_TOLERANCE,
    ):
        raise RuntimeError(
            f"Tranche E metric mismatch: {label}: {actual!r} != {expected!r}"
        )


def _reconcile_summary(summary, computed, label):
    mapping = {
        "n": "n",
        "actual_hit_rate": "outcome_prevalence",
        "mean_predicted_probability": "mean_predicted_probability",
        "calibration_gap": "calibration_gap_absolute",
        "brier": "brier",
        "logloss": "logloss",
        "roc_auc": "roc_auc",
    }
    for source_key, computed_key in mapping.items():
        if source_key not in summary:
            raise RuntimeError(f"Missing source metric: {label}.{source_key}")
        _assert_close(
            computed[computed_key],
            summary[source_key],
            f"{label}.{source_key}",
        )


def _parse_timestamp(value, field):
    try:
        parsed = datetime.fromisoformat(str(value))
    except ValueError as exc:
        raise RuntimeError(f"Invalid Tranche E timestamp: {field}") from exc
    if parsed.tzinfo is None:
        raise RuntimeError(f"Naive Tranche E timestamp: {field}")
    return parsed


def _validate_population(identifier, config, report, rows):
    expected_n = config["expected_n"]
    if len(rows) != expected_n:
        raise RuntimeError(f"{identifier} row count mismatch")

    match_ids = []
    for row in rows:
        if "match_id" not in row:
            raise RuntimeError(f"{identifier} row missing match_id")
        match_ids.append(str(row["match_id"]))
    if len(match_ids) != len(set(match_ids)):
        raise RuntimeError(f"{identifier} duplicate match identity")

    cutoff = _parse_timestamp(report[config["cutoff_key"]], "cutoff")
    kickoffs = [_parse_timestamp(row.get("kickoff"), "kickoff") for row in rows]

    if config["variant"] in {"BASE", "RICH"}:
        if any(kickoff < cutoff for kickoff in kickoffs):
            raise RuntimeError(f"{identifier} contains pre-cutoff validation row")
        chronology = {
            "mode": "TIME_CUT_VALIDATION",
            "cutoff": cutoff.isoformat(),
            "all_rows_at_or_after_cutoff": True,
            "fold_count": None,
        }
    else:
        folds = report.get("folds")
        if not isinstance(folds, list) or len(folds) != 4:
            raise RuntimeError(f"{identifier} does not have four folds")
        if report.get("post_cutoff_scored") is not False:
            raise RuntimeError(f"{identifier} is not strictly pre-cutoff")

        expected_fold_ids = [1, 2, 3, 4]
        if [fold.get("fold") for fold in folds] != expected_fold_ids:
            raise RuntimeError(f"{identifier} fold numbering mismatch")

        previous_end = None
        fold_counts = Counter()
        fold_ranges = []
        for fold in folds:
            fold_id = fold["fold"]
            start = _parse_timestamp(fold["validation_start"], "validation_start")
            end = _parse_timestamp(fold["validation_end"], "validation_end")
            if start > end or end >= cutoff:
                raise RuntimeError(f"{identifier} invalid fold range")
            if previous_end is not None and start <= previous_end:
                raise RuntimeError(f"{identifier} overlapping fold chronology")
            previous_end = end
            fold_rows = [row for row in rows if row.get("fold") == fold_id]
            if len(fold_rows) != fold.get("validation_n"):
                raise RuntimeError(f"{identifier} fold row count mismatch")
            for row in fold_rows:
                kickoff = _parse_timestamp(row["kickoff"], "kickoff")
                if not start <= kickoff <= end:
                    raise RuntimeError(f"{identifier} row outside fold range")
                fold_counts[fold_id] += 1
            fold_ranges.append({
                "fold": fold_id,
                "validation_start": start.isoformat(),
                "validation_end": end.isoformat(),
                "validation_n": len(fold_rows),
                "train_n": fold.get("train_n"),
            })
        if sum(fold_counts.values()) != expected_n:
            raise RuntimeError(f"{identifier} OOF coverage mismatch")
        chronology = {
            "mode": "EXPANDING_FOUR_FOLD_PRE_CUTOFF_OOF",
            "cutoff_exclusive": cutoff.isoformat(),
            "all_rows_pre_cutoff": True,
            "fold_count": 4,
            "folds": fold_ranges,
        }

    if config["variant"] == "RICH":
        if report.get("counts", {}).get("rich_validation") != expected_n:
            raise RuntimeError("Rich eligibility population mismatch")
        if any(
            not isinstance(row.get("rich_features"), list)
            or len(row["rich_features"]) != 52
            or any(
                isinstance(value, bool)
                or not isinstance(value, (int, float))
                or not math.isfinite(float(value))
                for value in row["rich_features"]
            )
            for row in rows
        ):
            raise RuntimeError("Rich row lacks explicit eligibility features")
    if config["variant"] == "XG":
        if report.get("counts", {}).get("oof_matches") != expected_n:
            raise RuntimeError("xG OOF population mismatch")
        if report.get("minimum_xg_history") != 5:
            raise RuntimeError("xG eligibility contract mismatch")

    return chronology


def adapt_coherent_totals(identifier, *, evidence_index):
    if identifier not in TRANCHE_E_IDS:
        raise RuntimeError(f"Unsupported Tranche E unit: {identifier}")
    config = VARIANTS[identifier]
    report = load_evidence_json(config["report"], evidence_index)
    rows = load_evidence_rows(config["rows"], evidence_index)
    chronology = _validate_population(identifier, config, report, rows)

    if report.get("market", "TOTAL_GOALS_2.5") != "TOTAL_GOALS_2.5":
        raise RuntimeError(f"{identifier} market contract mismatch")
    if report.get("line", 2.5) != 2.5:
        raise RuntimeError(f"{identifier} totals line mismatch")
    over_count = report.get("counts", {}).get("over_matches")
    if over_count is not None and over_count < len(rows):
        raise RuntimeError(f"{identifier} OVER population contract mismatch")

    targets = [_binary_target(row.get("hit")) for row in rows]
    probability_fields = {
        config["model_summary"]: config["model_probability"],
        **config["comparators"],
    }
    computed = {}
    for label, field in probability_fields.items():
        probabilities = [
            _finite_probability(row.get(field), f"{identifier}.{field}")
            for row in rows
        ]
        computed[label] = binary_metrics(targets, probabilities)

    summary_root = report.get(config["summary_metrics"])
    if not isinstance(summary_root, dict):
        raise RuntimeError(f"{identifier} summary metrics missing")
    for label, metrics in computed.items():
        summary_label = "M2B_TOTAL" if (
            config["variant"] == "BASE" and label == "M2B"
        ) else label
        source_summary = summary_root.get(summary_label)
        if not isinstance(source_summary, dict):
            raise RuntimeError(f"{identifier} comparator summary missing: {label}")
        _reconcile_summary(source_summary, metrics, f"{identifier}.{label}")

    complement_field = config["complement_probability"]
    if complement_field:
        max_abs_error = 0.0
        for row in rows:
            over = _finite_probability(
                row.get(config["model_probability"]),
                f"{identifier}.over",
            )
            under = _finite_probability(
                row.get(complement_field),
                f"{identifier}.under",
            )
            max_abs_error = max(max_abs_error, abs((over + under) - 1.0))
        if max_abs_error > COMPLEMENT_TOLERANCE:
            raise RuntimeError(f"{identifier} probability complement mismatch")
        complement = {
            "verified": True,
            "row_count": len(rows),
            "max_abs_error": max_abs_error,
            "tolerance": COMPLEMENT_TOLERANCE,
        }
    else:
        complement = {
            "verified": False,
            "reason": "Bundled OOF rows contain OVER probabilities only; no UNDER column is present.",
        }

    model_label = config["model_summary"]
    comparisons = {}
    for comparator in config["comparators"]:
        model_metrics = computed[model_label]
        comparator_metrics = computed[comparator]
        comparisons[comparator] = {
            "same_evaluation_population": True,
            "population_n": len(rows),
            "comparator_source_identity": comparator,
            "model_minus_comparator": {
                metric: model_metrics[metric] - comparator_metrics[metric]
                for metric in ("brier", "logloss", "roc_auc")
            },
        }

    if report.get(config["summary_pass_key"]) is not False:
        raise RuntimeError(f"{identifier} negative evidence contract changed")

    return {
        "state": TYPED_READY,
        "adapter": "COHERENT_TOTALS_HISTORICAL_VARIANT",
        "metric_family": "BINARY_TOTALS_OU25_PROBABILITY",
        "evidence_scope": "HISTORICAL_DEVELOPMENT_ONLY",
        "prospective_validated": False,
        "product_validated": False,
        "result_direction": "NEGATIVE",
        "historical_improvement_demonstrated": False,
        "metrics": {
            "variant": config["variant"],
            "outcome_contract": {
                "market": "TOTAL_GOALS_2.5",
                "positive_class": "OVER_2_5",
                "negative_class": "UNDER_2_5",
                "target_field": "hit",
                "orientation_evidence": (
                    "Frozen report line/market contract plus explicit over_matches; "
                    "base/rich row fields additionally name OVER and UNDER."
                ),
            },
            "population": {
                "type": config["population_type"],
                "restriction": config["population_restriction"],
                "n": len(rows),
                "identity_field": "match_id",
                "unique_identities": True,
                "not_comparable_as_raw_n_to_base": config["variant"] != "BASE",
            },
            "chronology": chronology,
            "recomputed": computed,
            "paired_comparisons": comparisons,
            "probability_complement": complement,
            "reconciliation": {
                "summary_section": config["summary_metrics"],
                "numerical_tolerance": METRIC_TOLERANCE,
                "all_claimed_metrics_reconciled": True,
                "metrics": [
                    "n",
                    "outcome_prevalence",
                    "mean_predicted_probability",
                    "calibration_gap_absolute",
                    "brier",
                    "logloss",
                    "roc_auc",
                ],
                "accuracy_at_0_5": "RECOMPUTED_ROW_METRIC_NOT_CLAIMED_BY_SOURCE_SUMMARY",
            },
        },
        "evidence": {
            "report": config["report"],
            "rows": config["rows"],
            "report_sha256": sha256_file(evidence_path(config["report"], evidence_index)),
            "rows_sha256": sha256_file(evidence_path(config["rows"], evidence_index)),
        },
        "notes": [
            "Historical scientific reconstruction only.",
            "Not fresh prospective, product, production, or official-pick validation.",
            "Negative evidence is retained as a typed laboratory result.",
            "No model fit, threshold selection, settlement, or policy promotion was performed.",
        ],
    }


def adapt_base(*, evidence_index):
    return adapt_coherent_totals("COHERENT_TOTALS_M16", evidence_index=evidence_index)


def adapt_compact(*, evidence_index):
    return adapt_coherent_totals(
        "COHERENT_TOTALS_M16_COMPACT", evidence_index=evidence_index
    )


def adapt_rich(*, evidence_index):
    return adapt_coherent_totals(
        "COHERENT_TOTALS_M16_RICH", evidence_index=evidence_index
    )


def adapt_xg(*, evidence_index):
    return adapt_coherent_totals(
        "COHERENT_TOTALS_M16_XG", evidence_index=evidence_index
    )


TRANCHE_E_ADAPTERS = {
    "COHERENT_TOTALS_M16": adapt_base,
    "COHERENT_TOTALS_M16_COMPACT": adapt_compact,
    "COHERENT_TOTALS_M16_RICH": adapt_rich,
    "COHERENT_TOTALS_M16_XG": adapt_xg,
}


def load_tranche_d_predecessors():
    path = repo_root() / TRANCHE_D_PATH
    if sha256_file(path) != PREDECESSOR_SHA256:
        raise RuntimeError("Frozen Tranche D predecessor SHA-256 mismatch")
    payload = _load_json(path, "Frozen Tranche D predecessor")
    if payload.get("pass") != "TYPED_PERFORMANCE_ADAPTERS_TRANCHE_D":
        raise RuntimeError("Unexpected frozen Tranche D predecessor")
    rows = payload.get("units")
    if not isinstance(rows, list) or len(rows) != 52:
        raise RuntimeError("Expected 52 frozen Tranche D units")
    by_id = {row.get("analysis_unit_id"): row for row in rows}
    if len(by_id) != len(rows) or None in by_id:
        raise RuntimeError("Duplicate or malformed frozen Tranche D unit")
    if not TRANCHE_E_IDS.issubset(by_id):
        raise RuntimeError("Frozen Tranche D lacks Tranche E targets")
    return payload, by_id


def build_tranche_e_audit():
    manifest, evidence_index, selection = verify_evidence_bundle()
    predecessor_payload, predecessor_by_id = load_tranche_d_predecessors()

    reports = []
    for predecessor in predecessor_payload["units"]:
        identifier = predecessor["analysis_unit_id"]
        if identifier not in TRANCHE_E_IDS:
            reports.append(predecessor)
            continue
        adapted = TRANCHE_E_ADAPTERS[identifier](evidence_index=evidence_index)
        reports.append({
            "analysis_unit_id": identifier,
            "unit_role": predecessor["unit_role"],
            "typed_adapter_family": predecessor["typed_adapter_family"],
            "scientific_status": predecessor.get("scientific_status"),
            **adapted,
        })

    if len(reports) != 52:
        raise RuntimeError("Tranche E output unit count mismatch")
    by_id = {row["analysis_unit_id"]: row for row in reports}
    if len(by_id) != 52:
        raise RuntimeError("Duplicate Tranche E output unit")
    for identifier in TRANCHE_E_IDS:
        if by_id[identifier]["state"] != TYPED_READY:
            raise RuntimeError(f"Tranche E target unresolved: {identifier}")

    state_counts = Counter(row["state"] for row in reports)
    adapter_counts = Counter((row.get("adapter") or "NONE") for row in reports)
    typed = [row for row in reports if row["state"] == TYPED_READY]
    non_predictive = [
        row for row in reports if row["state"] == NON_PREDICTIVE_READY
    ]
    backlog = sorted(
        row["analysis_unit_id"]
        for row in reports
        if row["state"] == NEEDS_TYPED_ADAPTER
    )
    zero = sorted(
        row["analysis_unit_id"]
        for row in reports
        if row["state"] == ZERO_SETTLED
    )

    if len(backlog) != 11:
        raise RuntimeError("Expected exactly 11 unresolved units after Tranche E")

    payload = {
        "schema_version": SCHEMA_VERSION,
        "audit_version": AUDIT_VERSION,
        "pass": PASS_NAME,
        "generated_at": manifest["canonical_generated_at"],
        "input_contract": {
            "analysis_units": 52,
            "target_selection_path": str(TARGET_SELECTION_PATH),
            "target_selection_sha256": sha256_file(repo_root() / TARGET_SELECTION_PATH),
            "target_selection_source_tranche_d_sha256": selection[
                "source_tranche_d_sha256"
            ],
            "evidence_manifest_path": str(EVIDENCE_MANIFEST_PATH),
            "evidence_manifest_sha256": sha256_file(
                repo_root() / EVIDENCE_MANIFEST_PATH
            ),
            "evidence_count": manifest["evidence_count"],
            "evidence_bytes": manifest["total_bytes"],
            "tranche_d_path": str(TRANCHE_D_PATH),
            "tranche_d_sha256": PREDECESSOR_SHA256,
            "tranche_d_pass_b2_sha256": predecessor_payload["pass_b2_sha256"],
        },
        "tranche_e_contract": {
            "requested_units": sorted(TRANCHE_E_IDS),
            "resolved_units": sorted(TRANCHE_E_IDS),
            "metric_family": "BINARY_TOTALS_OU25_PROBABILITY",
            "evidence_scope": "HISTORICAL_DEVELOPMENT_ONLY",
            "prospective_validated": False,
            "product_validated": False,
            "model_refit": False,
            "threshold_fitting": False,
            "settlement_recalculation": False,
            "predecessor_source": "FROZEN_TRANCHE_D_ARTIFACT",
            "predecessor_units_carried_forward": 48,
            "predecessor_adapters_executed": False,
        },
        "comparability": {
            identifier: {
                "population": by_id[identifier]["metrics"]["population"],
                "comparators": by_id[identifier]["metrics"]["paired_comparisons"],
                "cross_variant_raw_n_ranking_allowed": False,
            }
            for identifier in sorted(TRANCHE_E_IDS)
        },
        "summary": {
            "analysis_units": 52,
            "typed_ready": len(typed),
            "non_predictive_ready": len(non_predictive),
            "zero_settled": len(zero),
            "needs_typed_adapter": len(backlog),
            "tranche_e_requested": 4,
            "tranche_e_resolved": 4,
            "state_counts": dict(sorted(state_counts.items())),
            "adapter_counts": dict(sorted(adapter_counts.items())),
        },
        "units": reports,
        "adapter_backlog": backlog,
        "zero_settled": zero,
        "scientific_guard": {
            "historical_development_scope_explicit": True,
            "prospective_validation_claimed": False,
            "product_validation_claimed": False,
            "negative_evidence_preserved": True,
            "binary_outcome_orientation_verified": True,
            "probabilities_validated": True,
            "row_metrics_recomputed": True,
            "source_summaries_reconciled": True,
            "same_population_comparators_only": True,
            "cross_population_ranking_performed": False,
            "model_training": False,
            "model_fitting": False,
            "thresholds_fitted": False,
            "settlement_recalculation": False,
            "predecessor_rows_recomputed": False,
            "predecessor_adapters_executed": False,
            "database_access": False,
            "network_access": False,
        },
    }
    payload["pass_b2_sha256"] = sha256_payload(payload)
    return payload


def text_report(payload):
    by_id = {row["analysis_unit_id"]: row for row in payload["units"]}
    summary = payload["summary"]
    lines = [
        "=" * 120,
        "MAGICSCORE FULL MODEL AUDIT",
        "PASS B.2 — TRANCHE E / COHERENT TOTALS HISTORICAL TYPED ADAPTERS",
        "=" * 120,
        "HISTORICAL DEVELOPMENT ONLY / NOT PROSPECTIVE / NOT PRODUCT VALIDATION",
        "",
        f"Pass B.2 SHA256: {payload['pass_b2_sha256']}",
        f"Analysis units: {summary['analysis_units']}",
        f"Typed ready: {summary['typed_ready']}",
        f"Needs adapter: {summary['needs_typed_adapter']}",
        "",
        "TRANCHE E UNITS",
        "-" * 120,
    ]
    for identifier in sorted(TRANCHE_E_IDS):
        row = by_id[identifier]
        model_label = VARIANTS[identifier]["model_summary"]
        metrics = row["metrics"]["recomputed"][model_label]
        lines.append(
            f"{identifier:<35} {row['state']:<12} "
            f"N={metrics['n']:<5} BRIER={metrics['brier']:.9f} "
            f"LOGLOSS={metrics['logloss']:.9f} AUC={metrics['roc_auc']:.9f} "
            f"RESULT={row['result_direction']}"
        )
    lines.extend([
        "",
        "SCIENTIFIC GUARD",
        "-" * 120,
        "All four units are HISTORICAL_DEVELOPMENT_ONLY.",
        "All four source summaries reconcile with independent row recomputation.",
        "Compact/Rich/XG negative findings are retained as TYPED_READY evidence.",
        "No training, refit, threshold selection, settlement, DB, network, or product change.",
        "Frozen Tranche D rows are carried forward; Tranche D adapters are not executed.",
    ])
    return "\n".join(lines) + "\n"


def write_tranche_e_report(payload):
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
