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


SCHEMA_VERSION = "magicscore_full_model_audit_pass_b2_typed_v7"
AUDIT_VERSION = "FULL_MODEL_AUDIT_PASS_B2"
PASS_NAME = "TYPED_PERFORMANCE_ADAPTERS_TRANCHE_G"
EVIDENCE_MANIFEST_SCHEMA = "magicscore_tranche_g_evidence_manifest_v1"
IMMUTABLE_BASE_COMMIT = "8b2b33dc3cfd5919a91034f481772bc5a242890e"
PREDECESSOR_SHA256 = "f1c5b1e95c5678b8b876773d36626b9ee537ec2246a18956abb4d0c67069a267"
EXPECTED_EVIDENCE_COUNT = 4
EXPECTED_EVIDENCE_BYTES = 2029493
METRIC_TOLERANCE = 1e-12
MASS_TOLERANCE = 1e-10
CUTOFF = "2026-09-15T00:00:00+00:00"

OUTPUT_ROOT = Path("artifacts/audits/full_model_audit_v1/pass_b2_typed_tranche_g")
EVIDENCE_ROOT = OUTPUT_ROOT / "evidence"
EVIDENCE_MANIFEST_PATH = OUTPUT_ROOT / "evidence_manifest.json"
TRANCHE_F_PATH = Path(
    "artifacts/audits/full_model_audit_v1/pass_b2_typed_tranche_f/typed_performance.json"
)
TARGET_SELECTION_PATH = Path(
    "artifacts/audits/full_model_audit_v1/tranche_e_target_selection.json"
)

M16E = "GOAL_SPLIT_M16E"
M16F = "GOAL_DISTRIBUTION_M16F"
TRANCHE_G_IDS = frozenset({M16E, M16F})
SOURCES = {
    M16E: {
        "report": "artifacts/model_arena/goal_split_m16e_v0/m16e_goal_split_baseline_v0.json",
        "rows": "artifacts/model_arena/goal_split_m16e_v0/m16e_goal_split_rows.jsonl.gz",
    },
    M16F: {
        "report": "artifacts/model_arena/goal_distribution_m16f_v0/m16f_market_reconstruction_v0.json",
        "rows": "artifacts/model_arena/goal_distribution_m16f_v0/m16f_market_reconstruction_rows.jsonl.gz",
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
        if isinstance(item, dict) and item.get("analysis_unit_id") in TRANCHE_G_IDS
    }
    if set(selected) != TRANCHE_G_IDS:
        raise RuntimeError("Tranche G target selection unit set mismatch")
    paths = []
    for identifier in sorted(TRANCHE_G_IDS):
        item = selected[identifier]
        if item.get("classification") != "STRONG_HISTORICAL":
            raise RuntimeError("Tranche G source classification mismatch")
        evidence = item.get("artifact_paths")
        if not isinstance(evidence, list) or len(evidence) != 2:
            raise RuntimeError("Tranche G target evidence inventory is invalid")
        paths.extend(evidence)
    expected = {path for config in SOURCES.values() for path in config.values()}
    if len(paths) != EXPECTED_EVIDENCE_COUNT or set(paths) != expected:
        raise RuntimeError("Tranche G configured evidence differs from selection audit")
    return payload, expected


def verify_evidence_bundle():
    """Fail closed on predecessor and bundle integrity before adapter execution."""
    predecessor = repo_root() / TRANCHE_F_PATH
    if not predecessor.is_file() or sha256_file(predecessor) != PREDECESSOR_SHA256:
        raise RuntimeError("Frozen Tranche F predecessor SHA-256 mismatch")
    selection, selected_paths = _selection_inventory()
    manifest = _load_json(
        repo_root() / EVIDENCE_MANIFEST_PATH, "Tranche G evidence manifest"
    )
    required = {
        "schema_version": EVIDENCE_MANIFEST_SCHEMA,
        "pass_name": PASS_NAME,
        "immutable_base_commit": IMMUTABLE_BASE_COMMIT,
        "predecessor_tranche": "PASS_B2_TYPED_TRANCHE_F",
        "predecessor_sha256": PREDECESSOR_SHA256,
        "evidence_count": EXPECTED_EVIDENCE_COUNT,
        "total_bytes": EXPECTED_EVIDENCE_BYTES,
    }
    for key, expected in required.items():
        if manifest.get(key) != expected:
            raise RuntimeError(f"Tranche G evidence manifest {key} mismatch")
    if not isinstance(manifest.get("canonical_generated_at"), str):
        raise RuntimeError("Tranche G canonical generated_at is missing")
    entries = manifest.get("files")
    if not isinstance(entries, list) or len(entries) != EXPECTED_EVIDENCE_COUNT:
        raise RuntimeError("Tranche G evidence count mismatch")
    canonical_paths = [entry.get("canonical_bundle_path") for entry in entries]
    if canonical_paths != sorted(canonical_paths):
        raise RuntimeError("Tranche G evidence manifest paths are not canonical")
    evidence_root = (repo_root() / EVIDENCE_ROOT).resolve()
    actual = {
        str(path.resolve().relative_to(repo_root()))
        for path in evidence_root.rglob("*")
        if path.is_file()
    }
    if actual != set(canonical_paths):
        raise RuntimeError("Unexpected or missing Tranche G evidence file")
    index = {}
    total = 0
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
            or used_by[0] not in TRANCHE_G_IDS
            or not entry.get("purpose")
            or not entry.get("evidence_class")
        ):
            raise RuntimeError("Invalid Tranche G evidence manifest entry")
        path = (repo_root() / canonical).resolve()
        try:
            path.relative_to(evidence_root)
        except ValueError as exc:
            raise RuntimeError("Tranche G evidence path escapes bundle") from exc
        if not path.is_file() or path.stat().st_size != size:
            raise RuntimeError(f"Tranche G evidence size mismatch: {canonical}")
        if sha256_file(path) != digest:
            raise RuntimeError(f"Tranche G evidence SHA-256 mismatch: {canonical}")
        total += size
        index[provenance] = {**entry, "physical_path": path}
    if set(index) != selected_paths or total != EXPECTED_EVIDENCE_BYTES:
        raise RuntimeError("Tranche G evidence inventory or byte total mismatch")
    for identifier, config in SOURCES.items():
        for provenance in config.values():
            if index[provenance]["used_by"] != [identifier]:
                raise RuntimeError("Tranche G evidence used_by mismatch")
    return manifest, index, selection


def evidence_path(provenance_path, evidence_index):
    try:
        return evidence_index[str(provenance_path)]["physical_path"]
    except KeyError as exc:
        raise RuntimeError(
            f"Unregistered Tranche G evidence provenance: {provenance_path}"
        ) from exc


def load_evidence_json(provenance_path, evidence_index):
    return _load_json(
        evidence_path(provenance_path, evidence_index), "Tranche G bundled evidence"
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
                    raise RuntimeError(f"Tranche G row {line_number} is not an object")
                rows.append(row)
    except (OSError, json.JSONDecodeError) as exc:
        raise RuntimeError("Tranche G row evidence is unreadable") from exc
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
    if value in (0, 1, 0.0, 1.0, False, True):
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


def _assert_close(actual, expected, label, tolerance=METRIC_TOLERANCE):
    if actual is None or expected is None:
        if actual != expected:
            raise RuntimeError(f"Tranche G metric mismatch: {label}")
        return
    if not math.isclose(float(actual), float(expected), rel_tol=tolerance, abs_tol=tolerance):
        raise RuntimeError(f"Tranche G metric mismatch: {label}: {actual!r} != {expected!r}")


def binary_metrics(rows, probability_field, target_field):
    probabilities = [_probability(row[probability_field], probability_field) for row in rows]
    targets = [_binary(row[target_field], target_field) for row in rows]
    n = len(rows)
    if not n:
        raise RuntimeError("Empty binary metric population")
    actual = sum(targets) / n
    mean_probability = sum(probabilities) / n
    return {
        "n": n,
        "actual_rate": actual,
        "mean_probability": mean_probability,
        "calibration_gap": actual - mean_probability,
        "logloss": -sum(
            target * math.log(max(probability, 1e-12))
            + (1 - target) * math.log(max(1 - probability, 1e-12))
            for target, probability in zip(targets, probabilities)
        ) / n,
        "brier": sum(
            (probability - target) ** 2
            for target, probability in zip(targets, probabilities)
        ) / n,
    }


def multiclass_metrics(rows, prefix):
    order = ("HOME", "DRAW", "AWAY")
    probabilities = []
    for row in rows:
        values = [
            _probability(row[f"{prefix}_p_{label.lower()}"], f"{prefix}_{label}")
            for label in order
        ]
        if abs(sum(values) - 1.0) > MASS_TOLERANCE:
            raise RuntimeError("M16F 1X2 probability mass mismatch")
        probabilities.append(values)
    n = len(rows)
    indexes = [order.index(row["actual_1x2"]) for row in rows]
    return {
        "n": n,
        "logloss": -sum(math.log(max(p[index], 1e-12)) for p, index in zip(probabilities, indexes)) / n,
        "brier": sum(
            sum((value - int(column == index)) ** 2 for column, value in enumerate(p))
            for p, index in zip(probabilities, indexes)
        ) / n,
        "argmax_accuracy": sum(
            max(range(3), key=lambda column: p[column]) == index
            for p, index in zip(probabilities, indexes)
        ) / n,
    }


def _identity(rows):
    identities = [
        {"match_id": int(row["match_id"]), "kickoff": str(row["kickoff"])}
        for row in rows
    ]
    if len({(item["match_id"], item["kickoff"]) for item in identities}) != len(identities):
        raise RuntimeError("Duplicate structural-goal row identity")
    return identities


def _population(rows, name, role):
    identities = _identity(rows)
    timestamps = [_timestamp(row["kickoff"], "kickoff") for row in rows]
    return {
        "name": name,
        "evidence_role": role,
        "n": len(rows),
        "identity_fields": ["match_id", "kickoff"],
        "ordered_identity_sha256": sha256_payload(identities),
        "set_identity_sha256": sha256_payload(sorted(identities, key=lambda item: (item["match_id"], item["kickoff"]))),
        "time_start": min(timestamps).isoformat(),
        "time_end": max(timestamps).isoformat(),
        "eligibility": "SOURCE_DEFINED_COMPLETE_INPUT_AND_USABLE_ROW",
    }


def _split_populations(rows):
    cutoff = _timestamp(CUTOFF, "cutoff")
    pre = [row for row in rows if _timestamp(row["kickoff"], "kickoff") < cutoff]
    post = [row for row in rows if _timestamp(row["kickoff"], "kickoff") >= cutoff]
    if len(pre) + len(post) != len(rows):
        raise RuntimeError("Temporal population split mismatch")
    return pre, post


def _reconcile_binary(computed, source, label):
    for field in ("n", "actual_rate", "mean_probability", "calibration_gap", "logloss", "brier"):
        _assert_close(computed[field], source[field], f"{label}.{field}")


def _paired_binary(rows, model_field, comparator_field, target_field):
    model = binary_metrics(rows, model_field, target_field)
    comparator = binary_metrics(rows, comparator_field, target_field)
    return {
        "n": len(rows),
        "population_identity_verified": True,
        "comparison_status": "PAIRED_IDENTICAL_POPULATION",
        "lower_is_better": True,
        "model_minus_comparator": {
            "brier": model["brier"] - comparator["brier"],
            "logloss": model["logloss"] - comparator["logloss"],
        },
    }


def _validate_common_rows(rows, experiment):
    for row in rows:
        if row.get("schema_version") != 1 or row.get("experiment") != experiment:
            raise RuntimeError("Structural-goal row schema mismatch")
        home = int(row["home_goals"])
        away = int(row["away_goals"])
        if home < 0 or away < 0 or int(row["total_goals"]) != home + away:
            raise RuntimeError("Malformed score cell")
        if _binary(row["btts_hit"], "btts_hit") != int(home > 0 and away > 0):
            raise RuntimeError("BTTS outcome mismatch")
        for line in (15, 25, 35):
            expected = int(home + away > line / 10)
            if _binary(row[f"over_{line}_hit"], f"over_{line}_hit") != expected:
                raise RuntimeError("Total-goal outcome mismatch")


def adapt_m16e(*, evidence_index):
    config = SOURCES[M16E]
    report = load_evidence_json(config["report"], evidence_index)
    rows = load_evidence_rows(config["rows"], evidence_index)
    if (
        report.get("experiment") != "m16e_goal_split_baseline_v0"
        or report.get("cutoff") != CUTOFF
        or report.get("learned_parameters") != 0
        or report.get("training") is not False
        or len(rows) != 5327
    ):
        raise RuntimeError("M16E report contract mismatch")
    _validate_common_rows(rows, report["experiment"])
    pre, post = _split_populations(rows)
    if len(pre) != 3565 or len(post) != 1762:
        raise RuntimeError("M16E temporal population mismatch")
    maximum_mass_gap = 0.0
    maximum_total_gap = 0.0
    maximum_totals_gap = 0.0
    for row in rows:
        market_lambda = _finite(row["market_lambda"], "market_lambda")
        home_share = _probability(row["m2b_home_share"], "m2b_home_share")
        home = _finite(row["m16e_lambda_home"], "m16e_lambda_home")
        away = _finite(row["m16e_lambda_away"], "m16e_lambda_away")
        if min(market_lambda, home, away) < 0:
            raise RuntimeError("M16E negative intensity")
        maximum_total_gap = max(maximum_total_gap, abs(home + away - market_lambda))
        _assert_close(home, market_lambda * home_share, "M16E.home_split")
        expected_btts = (1 - math.exp(-home)) * (1 - math.exp(-away))
        _assert_close(row["m16e_btts_yes"], expected_btts, "M16E.BTTS")
        for line in (15, 25, 35):
            model = _probability(row[f"m16e_over_{line}"], f"m16e_over_{line}")
            joint = _probability(row[f"joint_over_{line}"], f"joint_over_{line}")
            maximum_totals_gap = max(maximum_totals_gap, abs(model - joint))
        maximum_mass_gap = max(maximum_mass_gap, abs((home / market_lambda) + (away / market_lambda) - 1.0))
    if maximum_total_gap > MASS_TOLERANCE or maximum_totals_gap > MASS_TOLERANCE:
        raise RuntimeError("M16E structural coherence violation")

    populations = {}
    definitions = (
        ("pre_cutoff_development", pre, "PRE_CUTOFF_DEVELOPMENT"),
        ("post_cutoff_seen_descriptive", post, "ALREADY_SEEN_POST_CUTOFF_DESCRIPTIVE"),
        ("all_overlap_descriptive", rows, "RETROSPECTIVE_ALL_OVERLAP_DESCRIPTIVE"),
    )
    for source_key, group, role in definitions:
        source = report[source_key]
        if source["n_matches"] != len(group):
            raise RuntimeError("M16E source population count mismatch")
        metrics = {
            name: binary_metrics(group, field, "btts_hit")
            for name, field in (
                ("M16E", "m16e_btts_yes"),
                ("M2B", "m2b_btts_yes"),
                ("MARKET", "market_btts_yes"),
            )
        }
        for name, computed in metrics.items():
            _reconcile_binary(computed, source["btts"][name], f"M16E.{source_key}.{name}")
        totals = {}
        for line in ("1.5", "2.5", "3.5"):
            compact = line.replace(".", "")
            totals[line] = {}
            for name, field in (
                ("M16E", f"m16e_over_{compact}"),
                ("JOINT", f"joint_over_{compact}"),
                ("MARKET", f"market_over_{compact}"),
            ):
                computed = binary_metrics(group, field, f"over_{compact}_hit")
                _reconcile_binary(computed, source["totals"][line][name], f"M16E.{source_key}.{line}.{name}")
                totals[line][name] = computed
        paired = {
            comparator: _paired_binary(group, "m16e_btts_yes", field, "btts_hit")
            for comparator, field in (("M2B", "m2b_btts_yes"), ("MARKET", "market_btts_yes"))
        }
        for comparator, comparison in paired.items():
            for metric in ("brier", "logloss"):
                _assert_close(
                    comparison["model_minus_comparator"][metric],
                    source["deltas"][f"M16E_vs_{comparator}"][metric],
                    f"M16E.{source_key}.delta.{comparator}.{metric}",
                )
        population = _population(group, source_key.upper(), role)
        population.update({"predictive_quality": {"btts": metrics, "totals": totals}, "paired_comparisons": paired})
        populations[source_key] = population
    return {
        "state": TYPED_READY,
        "adapter": "STRUCTURAL_GOAL_MODEL_HISTORICAL_RECONSTRUCTION",
        "metric_family": "GOAL_SPLIT_STRUCTURAL_AND_BINARY_PROBABILITY_QUALITY",
        "evidence_scope": "HISTORICAL_STRUCTURAL_VALIDATION",
        "prospective_validated": False,
        "product_validated": False,
        "result_direction": "NEGATIVE_OVERALL_WITH_MIXED_SEEN_POST_CUTOFF_RESULT",
        "historical_improvement_demonstrated": False,
        "metrics": {
            "architecture": {
                "parameter_free": True,
                "total_input": "JOINT_LATENT_POISSON_LAMBDA_FROM_NATIVE_OU_1_5_2_5_3_5",
                "split_input": "M2B_HOME_SHARE_EQUALS_LAMBDA_HOME_OVER_LAMBDA_TOTAL",
                "lambda_home": "market_lambda * m2b_home_share",
                "lambda_away": "market_lambda * (1 - m2b_home_share)",
                "derived_markets": ["TOTAL_GOALS", "BTTS"],
                "independence_assumption": "INDEPENDENT_HOME_AND_AWAY_POISSON",
            },
            "structural_quality": {
                "rows_validated": len(rows),
                "maximum_lambda_total_gap": maximum_total_gap,
                "maximum_split_mass_gap": maximum_mass_gap,
                "maximum_joint_totals_probability_gap": maximum_totals_gap,
                "probability_bounds_valid": True,
                "score_cells_valid": True,
                "normalization_tolerance": MASS_TOLERANCE,
            },
            "populations": populations,
            "temporal_guard": {
                "cutoff": CUTOFF,
                "post_cutoff_was_already_seen_during_design": True,
                "post_cutoff_is_prospective_holdout": False,
                "populations_merged_for_metrics": False,
            },
            "reconciliation": {
                "source_metrics_independently_recomputed": True,
                "paired_deltas_reconciled": True,
                "numerical_tolerance": METRIC_TOLERANCE,
            },
        },
        "evidence": dict(config),
        "limitations": [
            "Retrospective architecture benchmark; the post-cutoff population was already seen and is not prospective.",
            "M16E is worse than M2B and market on the all-overlap BTTS Brier and log loss metrics.",
            "The construction assumes independent Poisson home and away goals.",
        ],
    }


def adapt_m16f(*, evidence_index):
    config = SOURCES[M16F]
    report = load_evidence_json(config["report"], evidence_index)
    rows = load_evidence_rows(config["rows"], evidence_index)
    if (
        report.get("experiment") != "m16f_cross_market_goal_distribution_v0"
        or report.get("cutoff") != CUTOFF
        or report.get("learned_parameters") != 0
        or report.get("same_snapshot_market_inputs") is not True
        or report.get("snapshot_label") != "T24"
        or len(rows) != 3901
    ):
        raise RuntimeError("M16F report contract mismatch")
    _validate_common_rows(rows, report["experiment"])
    pre, post = _split_populations(rows)
    if len(pre) != 2284 or len(post) != 1617:
        raise RuntimeError("M16F temporal population mismatch")
    feasibility = report["all_descriptive"]["feasibility"]
    total_n = int(feasibility["attempted"])
    feasible_n = int(feasibility["feasible"])
    infeasible_n = int(feasibility["infeasible"])
    if total_n != 6059 or feasible_n != len(rows) or infeasible_n != 2158 or feasible_n + infeasible_n != total_n:
        raise RuntimeError("M16F feasibility denominator mismatch")
    _assert_close(feasibility["feasible_rate"], feasible_n / total_n, "M16F.feasible_rate")
    max_total_gap = max_btts_gap = max_totals_gap = max_1x2_mass_gap = 0.0
    for row in rows:
        home = _finite(row["lambda_home"], "lambda_home")
        away = _finite(row["lambda_away"], "lambda_away")
        total = _finite(row["lambda_total"], "lambda_total")
        if min(home, away, total) < 0:
            raise RuntimeError("M16F negative intensity")
        max_total_gap = max(max_total_gap, abs(home + away - total))
        max_btts_gap = max(max_btts_gap, abs(_probability(row["m16f_btts_yes"], "m16f_btts_yes") - _probability(row["market_btts_yes"], "market_btts_yes")))
        for line in (15, 25, 35):
            max_totals_gap = max(max_totals_gap, abs(_probability(row[f"m16f_over_{line}"], "m16f_total") - _probability(row[f"joint_over_{line}"], "joint_total")))
        mass = sum(_probability(row[f"m16f_p_{outcome}"], "m16f_1x2") for outcome in ("home", "draw", "away"))
        max_1x2_mass_gap = max(max_1x2_mass_gap, abs(mass - 1.0))
        expected_direction = "HOME" if row["market_p_home"] >= row["market_p_away"] else "AWAY"
        if not (row["direction"] == expected_direction or (row["direction_tie"] and row["direction"] == "TIE_HOME_DETERMINISTIC")):
            raise RuntimeError("M16F 1X2 direction mismatch")
    if max(max_total_gap, max_btts_gap, max_totals_gap, max_1x2_mass_gap) > MASS_TOLERANCE:
        raise RuntimeError("M16F structural coherence violation")

    populations = {}
    definitions = (
        ("pre_cutoff_development", pre, "PRE_CUTOFF_DEVELOPMENT"),
        ("post_cutoff_seen_descriptive", post, "ALREADY_SEEN_POST_CUTOFF_DESCRIPTIVE"),
        ("all_descriptive", rows, "RETROSPECTIVE_ALL_FEASIBLE_DESCRIPTIVE"),
    )
    for source_key, group, role in definitions:
        source = report[source_key]
        source_feasibility = source["feasibility"]
        if source_feasibility["feasible"] != len(group):
            raise RuntimeError("M16F temporal feasibility count mismatch")
        _assert_close(source_feasibility["feasible_rate"], source_feasibility["feasible"] / source_feasibility["attempted"], "M16F.temporal_feasible_rate")
        scored = source["scored"]
        btts = {
            name: binary_metrics(group, field, "btts_hit")
            for name, field in (("M16F", "m16f_btts_yes"), ("MARKET", "market_btts_yes"))
        }
        for name, computed in btts.items():
            _reconcile_binary(computed, scored["btts"][name], f"M16F.{source_key}.BTTS.{name}")
        one_x_two = {name: multiclass_metrics(group, prefix) for name, prefix in (("M16F", "m16f"), ("MARKET", "market"))}
        for name, computed in one_x_two.items():
            for field in ("n", "logloss", "brier", "argmax_accuracy"):
                _assert_close(computed[field], scored["one_x_two"][name][field], f"M16F.{source_key}.1X2.{name}.{field}")
        totals = {}
        for line in ("1.5", "2.5", "3.5"):
            compact = line.replace(".", "")
            totals[line] = {}
            for name, field in (("M16F", f"m16f_over_{compact}"), ("JOINT", f"joint_over_{compact}"), ("MARKET", f"market_over_{compact}")):
                computed = binary_metrics(group, field, f"over_{compact}_hit")
                _reconcile_binary(computed, scored["totals"][line][name], f"M16F.{source_key}.{line}.{name}")
                totals[line][name] = computed
        population = _population(group, source_key.upper(), role)
        population.update({
            "target_n": int(source_feasibility["attempted"]),
            "feasible_n": int(source_feasibility["feasible"]),
            "infeasible_n": int(source_feasibility["infeasible"]),
            "feasibility_rate": source_feasibility["feasible_rate"],
            "predictive_quality": {"btts": btts, "one_x_two": one_x_two, "totals": totals},
            "paired_comparisons": {
                "BTTS_MARKET": _paired_binary(group, "m16f_btts_yes", "market_btts_yes", "btts_hit"),
                "ONE_X_TWO_MARKET": {
                    "n": len(group),
                    "comparison_status": "PAIRED_IDENTICAL_POPULATION",
                    "population_identity_verified": True,
                    "lower_is_better": True,
                    "model_minus_comparator": {
                        "brier": one_x_two["M16F"]["brier"] - one_x_two["MARKET"]["brier"],
                        "logloss": one_x_two["M16F"]["logloss"] - one_x_two["MARKET"]["logloss"],
                    },
                },
            },
        })
        populations[source_key] = population
    return {
        "state": TYPED_READY,
        "adapter": "STRUCTURAL_GOAL_MODEL_HISTORICAL_RECONSTRUCTION",
        "metric_family": "GOAL_DISTRIBUTION_STRUCTURAL_AND_PROBABILITY_QUALITY",
        "evidence_scope": "HISTORICAL_STRUCTURAL_VALIDATION",
        "prospective_validated": False,
        "product_validated": False,
        "result_direction": "STRUCTURALLY_COHERENT_LIMITED_COVERAGE_PREDICTIVELY_MIXED",
        "historical_improvement_demonstrated": False,
        "metrics": {
            "architecture": {
                "parameter_free": True,
                "input_representation": "SAME_T24_SNAPSHOT_NO_VIG_TOTALS_BTTS_AND_1X2",
                "lambda_total": "JOINT_LATENT_POISSON_FROM_NATIVE_OU_1_5_2_5_3_5",
                "imbalance_magnitude": "EXACT_BTTS_MARKET_INVERSION_WHEN_FEASIBLE",
                "imbalance_direction": "SIGN_OF_MARKET_P_HOME_MINUS_P_AWAY",
                "score_distribution": "INDEPENDENT_POISSON_HOME_AND_AWAY_GOALS",
                "derived_markets": ["TOTAL_GOALS", "BTTS", "1X2"],
            },
            "feasibility": {
                "total_target_n": total_n,
                "feasible_n": feasible_n,
                "infeasible_n": infeasible_n,
                "feasibility_rate": feasible_n / total_n,
                "success_denominator": "ALL_TARGET_ROWS",
                "infeasible_reason": "MARKET_BTTS_EXCEEDS_INDEPENDENT_POISSON_MAXIMUM_GIVEN_TOTAL",
                "infeasible_reason_n": infeasible_n,
                "row_ledger_scope": "FEASIBLE_ROWS_ONLY",
            },
            "structural_quality": {
                "feasible_rows_validated": len(rows),
                "all_probabilities_finite_and_bounded": True,
                "score_cells_valid": True,
                "maximum_lambda_total_gap": max_total_gap,
                "maximum_btts_reconstruction_gap": max_btts_gap,
                "maximum_joint_totals_probability_gap": max_totals_gap,
                "maximum_1x2_mass_gap": max_1x2_mass_gap,
                "score_distribution_normalization": "ANALYTIC_INDEPENDENT_POISSON_PRODUCT_MASS_EQUALS_ONE",
                "normalization_tolerance": MASS_TOLERANCE,
            },
            "populations": populations,
            "temporal_guard": {
                "cutoff": CUTOFF,
                "post_cutoff_was_already_seen_during_design": True,
                "post_cutoff_is_prospective_holdout": False,
                "populations_merged_for_metrics": False,
            },
            "reconciliation": {
                "source_metrics_independently_recomputed": True,
                "feasibility_denominators_reconciled": True,
                "numerical_tolerance": METRIC_TOLERANCE,
            },
        },
        "evidence": dict(config),
        "limitations": [
            "Retrospective structural benchmark; neither temporal population is prospective validation.",
            "Only 3,901 of 6,059 target rows are feasible under the independent-Poisson BTTS constraint.",
            "M16F exactly reconstructs feasible BTTS and coherent totals but has worse 1X2 Brier and log loss than the same-row market comparator overall.",
        ],
    }


TRANCHE_G_ADAPTERS = {M16E: adapt_m16e, M16F: adapt_m16f}


def load_tranche_f_predecessors():
    path = repo_root() / TRANCHE_F_PATH
    if sha256_file(path) != PREDECESSOR_SHA256:
        raise RuntimeError("Frozen Tranche F predecessor SHA-256 mismatch")
    payload = _load_json(path, "Frozen Tranche F predecessor")
    if payload.get("pass") != "TYPED_PERFORMANCE_ADAPTERS_TRANCHE_F":
        raise RuntimeError("Unexpected frozen Tranche F predecessor")
    rows = payload.get("units")
    if not isinstance(rows, list) or len(rows) != 52:
        raise RuntimeError("Expected 52 frozen Tranche F units")
    by_id = {row.get("analysis_unit_id"): row for row in rows}
    if len(by_id) != 52 or None in by_id or not TRANCHE_G_IDS.issubset(by_id):
        raise RuntimeError("Malformed frozen Tranche F unit inventory")
    return payload, by_id


def _lineage(evidence_index):
    e_rows = load_evidence_rows(SOURCES[M16E]["rows"], evidence_index)
    f_rows = load_evidence_rows(SOURCES[M16F]["rows"], evidence_index)
    e_index = {(int(row["match_id"]), row["kickoff"]): row for row in e_rows}
    f_index = {(int(row["match_id"]), row["kickoff"]): row for row in f_rows}
    common_keys = sorted(set(e_index) & set(f_index))
    identities = [{"match_id": match_id, "kickoff": kickoff} for match_id, kickoff in common_keys]
    shared_fields = (
        "home_goals", "away_goals", "total_goals", "btts_hit",
        "market_btts_yes", "market_over_15", "market_over_25", "market_over_35",
        "joint_over_15", "joint_over_25", "joint_over_35",
    )
    for key in common_keys:
        for field in shared_fields:
            if e_index[key][field] != f_index[key][field]:
                raise RuntimeError(f"M16E/M16F shared field mismatch: {field}")
    if len(common_keys) != 3393:
        raise RuntimeError("M16E/M16F common population mismatch")
    return {
        "relationship": "SHARED_STRUCTURAL_TOTAL_CONCEPT_DIFFERENT_SPLIT_INPUTS",
        "m16f_consumes_m16e_outputs": False,
        "shared_concept": "JOINT_MARKET_LATENT_POISSON_TOTAL_AND_INDEPENDENT_POISSON_DERIVATION",
        "architectural_change": "M2B_HOME_SHARE_REPLACED_BY_SAME_SNAPSHOT_BTTS_INVERSION_WITH_1X2_DIRECTION",
        "common_identity_n": len(common_keys),
        "ordered_and_set_identity_sha256": sha256_payload(identities),
        "shared_fields_exact": list(shared_fields),
        "m16e_only_n": len(e_index) - len(common_keys),
        "m16f_only_n": len(f_index) - len(common_keys),
        "direct_paired_comparison_valid": False,
        "comparison_status": "UNPAIRED_NON_IDENTICAL_FULL_POPULATIONS",
        "reason": "Full populations and snapshot provenance differ; model numbering does not establish an evolution experiment.",
        "evolutionary_improvement_demonstrated": False,
    }


def build_tranche_g_audit():
    manifest, evidence_index, selection = verify_evidence_bundle()
    predecessor_payload, _ = load_tranche_f_predecessors()
    lineage = _lineage(evidence_index)
    reports = []
    for predecessor in predecessor_payload["units"]:
        identifier = predecessor["analysis_unit_id"]
        if identifier not in TRANCHE_G_IDS:
            reports.append(predecessor)
            continue
        adapted = TRANCHE_G_ADAPTERS[identifier](evidence_index=evidence_index)
        reports.append({
            "analysis_unit_id": identifier,
            "unit_role": predecessor["unit_role"],
            "typed_adapter_family": predecessor["typed_adapter_family"],
            "scientific_status": predecessor.get("scientific_status"),
            **adapted,
        })
    if len(reports) != 52 or len({row["analysis_unit_id"] for row in reports}) != 52:
        raise RuntimeError("Tranche G output unit inventory mismatch")
    by_id = {row["analysis_unit_id"]: row for row in reports}
    if any(by_id[identifier]["state"] != TYPED_READY for identifier in TRANCHE_G_IDS):
        raise RuntimeError("Tranche G target unresolved")
    state_counts = Counter(row["state"] for row in reports)
    adapter_counts = Counter((row.get("adapter") or "NONE") for row in reports)
    backlog = sorted(row["analysis_unit_id"] for row in reports if row["state"] == NEEDS_TYPED_ADAPTER)
    zero = sorted(row["analysis_unit_id"] for row in reports if row["state"] == ZERO_SETTLED)
    expected_backlog = sorted(set(predecessor_payload["adapter_backlog"]) - TRANCHE_G_IDS)
    if backlog != expected_backlog or len(backlog) != 7:
        raise RuntimeError("Expected exactly 7 unresolved units after Tranche G")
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
            "tranche_f_path": str(TRANCHE_F_PATH),
            "tranche_f_sha256": PREDECESSOR_SHA256,
            "tranche_f_pass_b2_sha256": predecessor_payload["pass_b2_sha256"],
        },
        "tranche_g_contract": {
            "requested_units": sorted(TRANCHE_G_IDS),
            "resolved_units": sorted(TRANCHE_G_IDS),
            "evidence_scope": "HISTORICAL_STRUCTURAL_VALIDATION",
            "prospective_validated": False,
            "product_validated": False,
            "model_refit": False,
            "threshold_search": False,
            "winner_selection": False,
            "predecessor_source": "FROZEN_TRANCHE_F_ARTIFACT",
            "predecessor_units_carried_forward": len(reports) - len(TRANCHE_G_IDS),
            "predecessor_adapters_executed": False,
        },
        "lineage": lineage,
        "summary": {
            "analysis_units": len(reports),
            "typed_ready": state_counts[TYPED_READY],
            "non_predictive_ready": state_counts[NON_PREDICTIVE_READY],
            "zero_settled": len(zero),
            "needs_typed_adapter": len(backlog),
            "tranche_g_requested": len(TRANCHE_G_IDS),
            "tranche_g_resolved": len(TRANCHE_G_IDS),
            "state_counts": dict(sorted(state_counts.items())),
            "adapter_counts": dict(sorted(adapter_counts.items())),
        },
        "units": reports,
        "adapter_backlog": backlog,
        "zero_settled": zero,
        "scientific_guard": {
            "structural_and_predictive_metrics_separate": True,
            "temporal_populations_separate": True,
            "prospective_validation_claimed": False,
            "product_validation_claimed": False,
            "all_target_feasibility_denominator_preserved": True,
            "same_population_paired_comparisons_only": True,
            "retrospective_threshold_search_performed": False,
            "negative_evidence_preserved": True,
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
    e = by_id[M16E]
    f = by_id[M16F]
    feasibility = f["metrics"]["feasibility"]
    summary = payload["summary"]
    return "\n".join([
        "=" * 120,
        "MAGICSCORE FULL MODEL AUDIT",
        "PASS B.2 — TRANCHE G / M16E GOAL SPLIT + M16F GOAL DISTRIBUTION",
        "=" * 120,
        "HISTORICAL STRUCTURAL VALIDATION / NOT PROSPECTIVE / NOT PRODUCT VALIDATION",
        "",
        f"Pass B.2 SHA256: {payload['pass_b2_sha256']}",
        f"Analysis units: {summary['analysis_units']}",
        f"Typed ready: {summary['typed_ready']}",
        f"Needs adapter: {summary['needs_typed_adapter']}",
        "",
        f"M16E N=5327 PRE=3565 SEEN_POST=1762 RESULT={e['result_direction']}",
        f"M16F TARGET={feasibility['total_target_n']} FEASIBLE={feasibility['feasible_n']} INFEASIBLE={feasibility['infeasible_n']} RATE={feasibility['feasibility_rate']:.9f}",
        f"M16F RESULT={f['result_direction']}",
        "",
        f"M16E/M16F COMMON N={payload['lineage']['common_identity_n']}",
        f"Identity SHA256: {payload['lineage']['ordered_and_set_identity_sha256']}",
        "Direct paired comparison: INVALID (non-identical full populations and provenance).",
        "No fitting, threshold search, winner selection, DB, network, or predecessor adapter execution.",
    ]) + "\n"


def write_tranche_g_report(payload):
    root = repo_root() / OUTPUT_ROOT
    root.mkdir(parents=True, exist_ok=True)
    json_path = root / "typed_performance.json"
    text_path = root / "typed_performance.txt"
    backlog_path = root / "typed_adapter_backlog.json"
    json_path.write_text(json.dumps(payload, ensure_ascii=False, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    text_path.write_text(text_report(payload), encoding="utf-8")
    backlog_path.write_text(json.dumps({"needs_typed_adapter": payload["adapter_backlog"], "zero_settled": payload["zero_settled"]}, ensure_ascii=False, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    return json_path, text_path, backlog_path
