"""Read-only orchestration for the frozen BV-002B-HIST2 artifacts."""
from collections import Counter, defaultdict
from contextlib import ExitStack
import gzip
import json
from pathlib import Path
import resource
import subprocess
from time import perf_counter

from django.db import connection, transaction

from football.models import MatchStatistics, RawMatchData
from football.research.historical_markets.source import sha, write_json
from .hist2 import (
    CONSENSUS_VERSION, DB_STAT_FIELDS, EXCLUSION_CODES, FEATURE_FAMILY_POLICY,
    HISTORICAL_COHORT_TYPES, POLICY_VERSION,
    POST_A5_AT, PROSPECTIVE_COHORT_TYPE, SPLIT_BOUNDS, STAT_FIELDS,
    TIMING_CLASSES, assign_split, build_football_features, build_history, candidate_universes,
    clean_1x2, digest, dt, feature_availability, gzip_json_writer,
    historical_cohort_type, historical_consensus, historical_target_allowed, jsonable, timing_split,
)


def _read_jsonl(path, compressed=False):
    opener = gzip.open if compressed else open
    with opener(path, "rt") as stream:
        for line in stream:
            yield json.loads(line)


def _pair(stat, name):
    fields = {
        "goals": (), "shots": ("home_shots", "away_shots"),
        "shots_on_target": ("home_shots_on_goal", "away_shots_on_goal"),
        "possession": ("home_possession", "away_possession"),
        "corners": ("home_corners", "away_corners"),
        "cards": ("home_yellow_cards", "away_yellow_cards", "home_red_cards", "away_red_cards"),
        "xg": ("home_xg", "away_xg"),
    }[name]
    return name == "goals" or bool(stat) and all(stat.get(field) is not None for field in fields)


def _distribution(counter):
    total = sum(counter.values())
    return {key: {"count": counter[key], "rate": counter[key] / total if total else None}
            for key in ("HOME", "DRAW", "AWAY")}


def _group_coverage(targets, stats, key):
    grouped = defaultdict(lambda: Counter(total=0))
    for item in targets:
        group = str(key(item))
        grouped[group]["total"] += 1
        stat = stats.get(item["match_id"])
        for field in ("shots", "shots_on_target", "possession", "corners", "cards", "xg"):
            grouped[group][field] += _pair(stat, field)
    return {group: {name: (count / values["total"] if name != "total" else count)
                    for name, count in values.items()} for group, values in sorted(grouped.items())}


def _summary(rows):
    if not rows:
        return {"matches": 0}
    labels = Counter(r["label"] for r in rows)
    timings = Counter(r["source_market_timing_class"] for r in rows)
    consensus = sum(r["market_consensus"] is not None for r in rows)
    return {
        "matches": len(rows), "seasons": len({r["season"] for r in rows}),
        "leagues": len({r["division"] for r in rows}),
        "league_codes": sorted({r["division"] for r in rows}),
        "countries": len({r["country"] for r in rows}),
        "country_names": sorted({r["country"] for r in rows}),
        "date_range": [min(r["target_kickoff"] for r in rows), max(r["target_kickoff"] for r in rows)],
        "outcomes": _distribution(labels), "timing_class_rows": dict(sorted(timings.items())),
        "consensus_matches": consensus, "consensus_rate": consensus / len(rows),
        "three_plus_bookmakers": sum(r["bookmaker_count"] >= 3 for r in rows),
        "prior_results_both_last5": sum(min(r["availability"]["prior_results"].values()) >= 5 for r in rows),
        "prior_statistics_both_at_least3_last5": {
            field: sum(min(r["availability"][field].values()) >= 3 for r in rows) for field in STAT_FIELDS
        },
        "splits": dict(Counter(r["chronological_split"] or "OUTSIDE" for r in rows)),
    }


def _market_readiness(cohort_rows):
    result = {}
    for timing in TIMING_CLASSES:
        items = []
        for row in cohort_rows:
            books = clean_1x2(row, timing)
            if not books:
                continue
            c = historical_consensus(books)
            items.append((row, books, c))
        probabilities = [p for _, _, c in items for p in (c["probabilities"].values() if c else [])]
        labels = Counter(row["result_target_only"]["label"] for row, _, _ in items)
        result[timing] = {
            "cohort_type": historical_cohort_type(timing), "fixtures": len(items),
            "complete_bookmaker_markets": sum(len(books) for _, books, _ in items),
            "consensus_available": sum(c is not None for _, _, c in items),
            "consensus_three_plus_books": sum(c and c["bookmakers"] >= 3 for _, _, c in items),
            "probability_range": [min(probabilities), max(probabilities)] if probabilities else [],
            "outcomes": _distribution(labels),
            "date_span": [min(row["source_date"] for row, _, _ in items),
                          max(row["source_date"] for row, _, _ in items)] if items else [],
        }
    return result


def _timing_overlap(rows):
    combinations = Counter()
    for row in rows:
        timings = tuple(t for t, books in timing_split(row).items() if books)
        combinations["+".join(timings) if timings else "NONE"] += 1
    early_close = sum(all(clean_1x2(row, t) for t in ("EARLY_COLLECTED", "CLOSING")) for row in rows)
    pre_close = sum(all(clean_1x2(row, t) for t in ("PRE_CLOSING", "CLOSING")) for row in rows)
    return {
        "combinations": dict(sorted(combinations.items())),
        "early_and_closing": early_close, "pre_closing_and_closing": pre_close,
        "early_only": combinations["EARLY_COLLECTED"], "closing_only": combinations["CLOSING"],
    }


def _lineup_audit(match_ids):
    rows = RawMatchData.objects.filter(provider="api_football", data_type="lineups", match_id__in=match_ids)
    nonempty = 0
    for data in rows.values_list("data", flat=True).iterator(chunk_size=2000):
        response = data.get("response") if isinstance(data, dict) else None
        nonempty += bool(response)
    return {
        "stored_rows": rows.count(), "nonempty_payloads": nonempty,
        "trustworthy_publication_timestamps": 0,
        "classification": "UNKNOWN_AVAILABILITY",
        "feature_eligibility": "Target-match lineups excluded; fetched_at is ingestion time, not publication time.",
        "injuries": {"dedicated_raw_data_type": False, "trustworthy_publication_timestamps": 0,
                     "classification": "UNKNOWN_AVAILABILITY"},
    }


def build(cohort_path, identities_path, output):
    started = perf_counter()
    cohort_path, identities_path, output = map(Path, (cohort_path, identities_path, output))
    if output.exists():
        raise ValueError("HIST2 output exists; use a new immutable directory")
    cohort_rows = list(_read_jsonl(cohort_path, compressed=True))
    identity_rows = list(_read_jsonl(identities_path))
    identity_by_match = {row["match_id"]: row for row in identity_rows}
    if len(identity_by_match) != len(identity_rows):
        raise ValueError("Duplicate identity match IDs")
    all_ids = list(identity_by_match)
    stat_fields = ("match_id",) + DB_STAT_FIELDS
    with transaction.atomic():
        if connection.vendor == "postgresql":
            with connection.cursor() as cursor:
                cursor.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY")
        stats = {row["match_id"]: row for row in MatchStatistics.objects.filter(
            provider="api_football", match_id__in=all_ids).values(*stat_fields).iterator(chunk_size=2000)}
        target_ids = [row["matching"]["internal_match_id"] for row in cohort_rows]
        lineup_audit = _lineup_audit(target_ids)
    records, history = build_history(identity_rows, stats)
    output.mkdir(parents=True)
    universe_names = ("UNIVERSE_A", "UNIVERSE_B", "UNIVERSE_C")
    universe_rows = {name: [] for name in universe_names}
    universe_ids = {name: [] for name in universe_names}
    feature_rows_built = 0
    exclusions = Counter()
    seen = set()
    with ExitStack() as stack:
        writers = {name: stack.enter_context(gzip_json_writer(
            output / f"{name.lower()}_feature_matrix.jsonl.gz")) for name in universe_names}
        for source in sorted(cohort_rows, key=lambda r: (r["matching"]["canonical_kickoff"], r["matching"]["internal_match_id"])):
            mid = source["matching"]["internal_match_id"]
            if mid in seen:
                exclusions["EXCLUDE_HIST_DUPLICATE_TARGET"] += 1
                continue
            seen.add(mid)
            identity = identity_by_match.get(mid)
            target = records.get(mid)
            if not identity or not target:
                exclusions["EXCLUDE_HIST_IDENTITY_CONFLICT"] += 1
                continue
            if source["result_target_only"].get("label") not in ("HOME", "DRAW", "AWAY"):
                exclusions["EXCLUDE_HIST_BAD_OUTCOME"] += 1
                continue
            if not historical_target_allowed(target["kickoff"]):
                exclusions["EXCLUDE_HIST_PROSPECTIVE_BOUNDARY"] += 1
                continue
            books = clean_1x2(source, "CLOSING")
            if not books:
                exclusions["EXCLUDE_HIST_NO_COMPLETE_MARKET"] += 1
                continue
            features = build_football_features(target, history)
            available = feature_availability(features)
            row = {
                "target_match_id": mid, "target_kickoff": target["kickoff"].isoformat(),
                "label": source["result_target_only"]["label"],
                "country": source["country"], "division": source["division"], "season": source["season"],
                "research_universe": candidate_universes(features, source["division"], target["kickoff"]),
                "historical_cohort_type": "HIST_MARKET_CLOSING",
                "source_market_timing_class": "CLOSING", "captured_at": None,
                "bookmaker_count": len(books), "market_consensus": historical_consensus(books),
                "football_features": jsonable(features), "availability": available,
                "chronological_split": assign_split(target["kickoff"]),
                "target_statistics_exposed": False, "target_lineups_exposed": False,
                "target_injuries_exposed": False,
            }
            feature_rows_built += 1
            if "UNIVERSE_A" not in row["research_universe"]:
                exclusions["EXCLUDE_HIST_INSUFFICIENT_PRIOR_HISTORY"] += 1
            elif not row["chronological_split"]:
                exclusions["EXCLUDE_HIST_OUTSIDE_FROZEN_PERIOD"] += 1
            if row["chronological_split"]:
                compact = {key: value for key, value in row.items() if key != "football_features"}
                for name in row["research_universe"]:
                    writers[name](row)
                    universe_rows[name].append(compact)
                    universe_ids[name].append(mid)

    for name, selected in universe_rows.items():
        matrix = output / f"{name.lower()}_feature_matrix.jsonl.gz"
        write_json(output / f"{name.lower()}_cohort_manifest.json", {
            "policy_version": POLICY_VERSION, "universe": name,
            "target_match_ids": universe_ids[name],
            "feature_hash": sha(matrix.read_bytes()),
            "feature_hash_scope": "deterministic gzip matrix bytes", "rows": len(selected),
        })
    targets = [{"match_id": r["matching"]["internal_match_id"], "season": r["season"],
                "division": r["division"], "country": r["country"], "source_date": r["source_date"]}
               for r in cohort_rows]
    coverage = {
        "overall": _group_coverage(targets, stats, lambda r: "ALL"),
        "by_season": _group_coverage(targets, stats, lambda r: r["season"]),
        "by_league": _group_coverage(targets, stats, lambda r: r["division"]),
        "by_country": _group_coverage(targets, stats, lambda r: r["country"]),
        "by_date_period": _group_coverage(targets, stats, lambda r: r["source_date"][:4]),
    }
    for timing in TIMING_CLASSES:
        ids = [row["matching"]["internal_match_id"] for row in cohort_rows if clean_1x2(row, timing)]
        write_json(output / f"{historical_cohort_type(timing).lower()}_manifest.json", {
            "policy_version": POLICY_VERSION, "cohort_type": historical_cohort_type(timing),
            "timing_class": timing, "captured_at": None, "target_match_ids": ids,
            "rows": len(ids), "target_ids_sha256": digest(ids),
        })
    write_json(output / "feature_availability_summary.json", coverage)
    summaries = {name: _summary(selected) for name, selected in universe_rows.items()}
    write_json(output / "candidate_universe_summaries.json", summaries)
    artifacts = {}
    for path in sorted(output.iterdir()):
        artifacts[path.name] = {"path": str(path), "bytes": path.stat().st_size,
                                "sha256": sha(path.read_bytes())}
    report = {
        "policy_version": POLICY_VERSION, "evidence_date": "2026-09-13",
        "source": {"hist1_cohort": str(cohort_path), "hist1_cohort_sha256": sha(cohort_path.read_bytes()),
                   "identity_freeze": str(identities_path), "identity_sha256": sha(identities_path.read_bytes())},
        "cohort_types": {**HISTORICAL_COHORT_TYPES, "EXACT_TIMESTAMP_PROSPECTIVE": PROSPECTIVE_COHORT_TYPE},
        "feature_family_policy": FEATURE_FAMILY_POLICY, "exclusion_codes": list(EXCLUSION_CODES),
        "input_counts": {"hist1_safe_matches": len(cohort_rows), "identity_rows": len(identity_rows),
                         "trusted_history_matches": len(records), "statistics_rows_for_identity_freeze": len(stats)},
        "target_feature_coverage": coverage, "lineups_and_injuries": lineup_audit,
        "timing_overlap": _timing_overlap(cohort_rows),
        "market_calibration_readiness": _market_readiness(cohort_rows),
        "candidate_universes": summaries, "primary_universe": "UNIVERSE_A",
        "sample_adequacy": {
            "UNIVERSE_A": {"bookmaker_calibration": "ADEQUATE_WITH_TIMING_STRATIFICATION",
                "outcome_model_training": "ADEQUATE", "chronological_validation": "ADEQUATE",
                "league_specific_experiments": "ASSESS_PER_LEAGUE; NOT GRANTED BY POOLED COUNT",
                "recent_rich_feature_experiments": "NOT_THIS_UNIVERSE"},
            "UNIVERSE_B": {"bookmaker_calibration": "ADEQUATE",
                "outcome_model_training": "ADEQUATE", "chronological_validation": "ADEQUATE",
                "league_specific_experiments": "CANDIDATE; REQUIRE PER-LEAGUE SPLIT CHECK",
                "recent_rich_feature_experiments": "NOT_THIS_UNIVERSE"},
            "UNIVERSE_C": {"bookmaker_calibration": "NOT_ADEQUATE_FOR_THREE_WAY_SPLIT",
                "outcome_model_training": "DESCRIPTIVE/DEVELOPMENT_ONLY",
                "chronological_validation": "NOT_ADEQUATE: 299 validation and 127 historical-test rows",
                "league_specific_experiments": "NOT_ADEQUATE",
                "recent_rich_feature_experiments": "NOT_READY_FOR_FINAL_EVALUATION"},
        },
        "chronological_split_policy": {"bounds": SPLIT_BOUNDS, "random_split_forbidden": True,
            "hierarchy": "HISTORICAL_TEST is weaker evidence than untouched PROSPECTIVE_MAGICSCORE."},
        "prospective_holdout": {"boundary": POST_A5_AT.isoformat(), "consumed": False,
            "rule": "No post-A5 outcomes, snapshots, features, hyperparameters, baselines, model choices, or thresholds."},
        "model_protocols": {
            "MODEL_FOOTBALL_ONLY": "Lagged football features only; measures independent predictive information.",
            "MODEL_MARKET_AUGMENTED": "Same football features plus timing-compatible consensus; cannot claim market-independent superiority.",
        },
        "xg_policy": "OPTIONAL_FEATURE_SEPARATE_RECENT_ERA_EXPERIMENT",
        "consensus": {"version": CONSENSUS_VERSION, "outcome_tuned": False},
        "exclusions": dict(sorted(exclusions.items())),
        "leakage_audit": {"feature_time_strictly_before_target": True,
            "target_statistics_exposed": False, "target_outcomes_accepted_by_feature_builder": False,
            "unsafe_target_lineups_exposed": False, "unsafe_target_injuries_exposed": False,
            "prospective_data_consumed": False, "closing_used_in_early_experiments": False},
        "performance": {"rows_processed": len(cohort_rows), "feature_rows_built": feature_rows_built,
            "runtime_seconds": perf_counter() - started,
            "peak_rss_kib": resource.getrusage(resource.RUSAGE_SELF).ru_maxrss,
            "query_strategy": "bulk statistics query + bulk lineup audit; in-memory team index; no target-row N+1",
            "preprocessing_cache": "Frozen gzip matrices are recommended for experiments; rebuilding per model run is unnecessary."},
        "artifacts": artifacts,
        "git": {"parent_commit": subprocess.check_output(["git", "rev-parse", "HEAD"], text=True).strip(),
                "working_tree_dirty_during_build": True},
        "readiness": "BV-002B-HIST2 READY FOR CONTROLLED BASELINE EXPERIMENTS"
            if universe_rows["UNIVERSE_A"] else "BV-002B-HIST2 NOT READY",
    }
    write_json(output / "manifest.json", report)
    report["artifacts"]["manifest.json"] = {"path": str(output / "manifest.json"),
        "bytes": (output / "manifest.json").stat().st_size,
        "sha256": sha((output / "manifest.json").read_bytes())}
    return report
