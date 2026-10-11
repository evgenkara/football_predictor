"""Fail-closed BETON v1.1 recovery of the frozen v1 REVIEW cohort."""

from __future__ import annotations

import hashlib
import json
from collections import Counter, defaultdict
from datetime import timedelta
from statistics import median
from typing import Iterable

from .entity_resolution import EventDiagnostic
from .identity_registry import EvidenceRegistry, RegistryState
from .matcher import BetonFixtureMatcher, FixtureCandidate, MatchClassification
from .safe_resolution import SafeFixtureResolutionRun
from .team_resolution import represent_team_name
from .types import NormalizedEvent


# These fixture-scoped decisions were inspected against the frozen 2026-10-01
# coupon and API context.  They are deliberately not reusable global aliases.
INSPECTED_RECOVERIES = {
    "17614144": "1511688",  # San Felipe v San Luis -> Union San Felipe v San Luis
    "17671772": "1528921",  # Ireland v Austria -> Rep. Of Ireland v Austria
    "17744861": "1611274",  # Torque v Penarol -> Atletico Torque v Penarol
    "17803763": "1621349",  # Hapoel Umm al Fahm v Hapoel Urbani Karmiel
    "17823213": "1636370",  # United FC v Hatta SC -> Dubai United v Hatta SC
    "17839059": "1610848",  # Auto Esporte v Picuiense PB -> Auto Esporte v Picuiense
    "17864037": "1490500",  # NY Red Bulls v Saint Louis City -> St. Louis City
    "17872777": "1643184",  # D. Concepcion v O'Higgins -> Concepcion v O'Higgins
}


def canonical_sha256(payload) -> str:
    return hashlib.sha256(json.dumps(
        payload, ensure_ascii=False, sort_keys=True, separators=(",", ":"),
    ).encode("utf-8")).hexdigest()


def _time_candidates(event: NormalizedEvent, fixtures: Iterable[FixtureCandidate]):
    if event.kickoff is None:
        return []
    return [
        fixture for fixture in fixtures
        if abs((event.kickoff - fixture.kickoff).total_seconds())
        <= BetonFixtureMatcher.MAX_DELTA_SECONDS
    ]


def freeze_review_cohort(
    events: list[NormalizedEvent],
    fixtures: list[FixtureCandidate],
    run: SafeFixtureResolutionRun,
    unresolved: list[dict],
) -> dict:
    """Freeze exactly the v1 REVIEW rows before any v1.1 rule is evaluated."""
    review_ids = {
        str(row["beton_event_id"]) for row in unresolved if row["state"] == "REVIEW"
    }
    by_resolution = {row.source_event_id: row for row in run.resolutions}
    rows = []
    for event in events:
        if event.source_event_id not in review_ids:
            continue
        resolution = by_resolution[event.source_event_id]
        candidates = _time_candidates(event, fixtures)
        rows.append({
            "beton_event_id": event.source_event_id,
            "kickoff": event.kickoff.isoformat() if event.kickoff else None,
            "beton_champ_id": event.source_champ_id,
            "beton_competition": event.source_champ_name,
            "beton_category": event.source_category_name,
            "home_competitor_id": event.home_source_competitor_id,
            "away_competitor_id": event.away_source_competitor_id,
            "beton_home": event.home_name,
            "beton_away": event.away_name,
            "v1_classification": resolution.classification.value,
            "v1_reason": resolution.provenance,
            "time_candidate_count": len(candidates),
            "candidate_api_fixture_ids": [
                fixture.api_football_fixture_id for fixture in candidates
            ],
        })
    rows.sort(key=lambda row: (row["kickoff"] or "", row["beton_event_id"]))
    return {
        "schema_version": "beton_identity_resolution_v1_1",
        "target_date": "2026-10-01",
        "state": "REVIEW",
        "event_count": len(rows),
        "cohort_sha256": canonical_sha256(rows),
        "events": rows,
    }


def build_reason_funnel(
    cohort: dict,
    diagnostics: Iterable[EventDiagnostic],
    fixtures: list[FixtureCandidate],
    competition_registry: EvidenceRegistry,
    event_registry: EvidenceRegistry,
) -> dict:
    event_ids = {row["beton_event_id"] for row in cohort["events"]}
    diagnostic_by_id = {
        row.event.source_event_id: row for row in diagnostics
        if row.event.source_event_id in event_ids
    }
    verified_competitions = {
        row.provider_id: row.canonical_id
        for row in competition_registry.relations.values()
        if row.state == RegistryState.VERIFIED
    }
    verified_events = {
        row.provider_id: row.canonical_id
        for row in event_registry.relations.values()
        if row.state == RegistryState.VERIFIED
    }
    fixture_by_external_id = {row.api_football_fixture_id: row for row in fixtures}
    candidate_counts = Counter()
    reason_counts = Counter()
    verified_comp_events = verified_comp_unique = 0
    verified_event_hits = 0
    rows = []
    for frozen in cohort["events"]:
        event_id = frozen["beton_event_id"]
        diagnostic = diagnostic_by_id[event_id]
        candidates = [row.fixture for row in diagnostic.candidates]
        candidate_counts[len(candidates)] += 1
        reason_counts[diagnostic.bucket] += 1
        competition_target = verified_competitions.get(str(diagnostic.event.source_champ_id))
        competition_candidates = [
            row for row in candidates
            if competition_target is not None
            and str(row.api_league_id) == str(competition_target)
        ]
        if competition_target is not None:
            verified_comp_events += 1
            verified_comp_unique += len(competition_candidates) == 1
        event_target = verified_events.get(event_id)
        event_hit = bool(event_target and event_target in {
            row.api_football_fixture_id for row in candidates
        })
        verified_event_hits += event_hit
        rows.append({
            "beton_event_id": event_id,
            "reason": diagnostic.bucket,
            "time_candidate_count": len(candidates),
            "unique_time_candidate": len(candidates) == 1,
            "verified_competition_target": competition_target,
            "verified_competition_candidate_count": len(competition_candidates),
            "verified_event_target": event_target,
            "verified_event_target_present": event_hit,
            "candidate_exists": any(
                fixture_by_external_id.get(value) for value in frozen["candidate_api_fixture_ids"]
            ),
        })
    return {
        "schema_version": "beton_identity_resolution_v1_1",
        "cohort_sha256": cohort["cohort_sha256"],
        "events": len(rows),
        "reason_buckets": dict(sorted(reason_counts.items())),
        "time_candidate_cardinality": {
            str(key): value for key, value in sorted(candidate_counts.items())
        },
        "unique_time_candidate_events": sum(
            row["unique_time_candidate"] for row in rows
        ),
        "multiple_time_candidate_events": sum(
            row["time_candidate_count"] > 1 for row in rows
        ),
        "verified_competition_mapping_events": verified_comp_events,
        "verified_competition_unique_candidate_events": verified_comp_unique,
        "verified_event_mapping_reuse_events": verified_event_hits,
        "rows": rows,
    }


def _alias_rows(run: SafeFixtureResolutionRun) -> dict[str, dict]:
    return {
        row["beton_competitor_id"]: row
        for row in run.team_report["true_alias_candidates"]
    }


def recover_opponent_anchored(
    cohort: dict,
    run: SafeFixtureResolutionRun,
    competition_registry: EvidenceRegistry,
    team_registry: EvidenceRegistry,
) -> tuple[list[dict], list[dict]]:
    """Apply inspected, fixture-scoped aliases; never promote a global edge."""
    review_ids = {row["beton_event_id"] for row in cohort["events"]}
    baseline = {
        row.event.source_event_id: row
        for row in run.team_report["mode_results"]["safe_resolution"]
    }
    aliases_mode = run.team_report["mode_results"]["safe_resolution_plus_aliases"]
    details = run.team_report["mode_details"]["safe_resolution_plus_aliases"]
    alias_rows = _alias_rows(run)
    verified_competitions = {
        row.provider_id: row.canonical_id
        for row in competition_registry.relations.values()
        if row.state == RegistryState.VERIFIED
    }
    recovered, rejected = [], []
    used_fixtures = Counter(
        row.fixture.api_football_fixture_id for row in aliases_mode
        if row.classification == MatchClassification.MATCHED_HIGH_CONFIDENCE and row.fixture
    )
    for result in aliases_mode:
        event_id = result.event.source_event_id
        if event_id not in review_ids or event_id not in INSPECTED_RECOVERIES:
            continue
        expected = INSPECTED_RECOVERIES[event_id]
        detail = details.get(event_id) or {}
        fixture = result.fixture
        aliases_used = tuple(detail.get("aliases_used") or ())
        alias = alias_rows.get(aliases_used[0]) if len(aliases_used) == 1 else None
        evidence = (alias or {}).get("event_evidence") or []
        event_evidence = next(
            (row for row in evidence if row.get("event_id") == event_id), None
        )
        negative = []
        if baseline[event_id].classification == MatchClassification.MATCHED_HIGH_CONFIDENCE:
            negative.append("NOT_IN_V1_REVIEW")
        if result.classification != MatchClassification.MATCHED_HIGH_CONFIDENCE or fixture is None:
            negative.append("ALIAS_MODE_NOT_UNIQUELY_MATCHED")
        if fixture and fixture.api_football_fixture_id != expected:
            negative.append("INSPECTED_FIXTURE_ID_MISMATCH")
        if fixture and used_fixtures[fixture.api_football_fixture_id] != 1:
            negative.append("FIXTURE_COLLISION")
        if not alias or alias.get("conflict_count"):
            negative.append("TEAM_EDGE_CONFLICT")
        if alias:
            existing_edges = [
                row for row in team_registry.relations.values()
                if row.provider_id == aliases_used[0]
            ]
            if any(
                row.state in {RegistryState.CONFLICT, RegistryState.REJECTED}
                or row.canonical_id != str(alias["api_football_team_id"])
                for row in existing_edges
            ):
                negative.append("TEAM_REGISTRY_NEGATIVE_EVIDENCE")
        if not event_evidence or not event_evidence["opponent"]["punctuation_exact"]:
            negative.append("OPPONENT_NOT_EXACT")
        if event_evidence and event_evidence["kickoff_delta_seconds"] > 300:
            negative.append("KICKOFF_DELTA_EXCEEDS_FIVE_MINUTES")
        if event_evidence and not (
            event_evidence["competition"]["league_compatible"] is not False
            and event_evidence["competition"]["country_compatible"] is not False
            and (
                event_evidence["competition"]["league_compatible"] is True
                or event_evidence["competition"]["country_compatible"] is True
            )
        ):
            negative.append("COMPETITION_CONTEXT_NOT_ALIGNED")
        competition_target = verified_competitions.get(str(result.event.source_champ_id))
        if (
            competition_target is not None and fixture is not None
            and str(fixture.api_league_id) != str(competition_target)
        ):
            negative.append("VERIFIED_COMPETITION_CONFLICT")
        if not fixture or not detail.get("home", None) or not detail.get("away", None):
            negative.append("MISSING_STRUCTURAL_EVIDENCE")
        elif not detail["home"].structural_compatible or not detail["away"].structural_compatible:
            negative.append("STRUCTURAL_MISMATCH")
        if negative:
            rejected.append({"beton_event_id": event_id, "reasons": sorted(set(negative))})
            continue
        competitor_id = aliases_used[0]
        recovered.append({
            "beton_event_id": event_id,
            "api_fixture_id": fixture.api_football_fixture_id,
            "api_match_id": fixture.match_id,
            "kickoff": result.event.kickoff.isoformat(),
            "beton_teams": [result.event.home_name, result.event.away_name],
            "api_teams": [fixture.home_name, fixture.away_name],
            "beton_competitor_id": competitor_id,
            "api_team_id": alias["api_football_team_id"],
            "mapping_scope": "FIXTURE_SCOPED_ONLY",
            "global_team_mapping_promoted": False,
            "provenance": [
                "FROZEN_V1_REVIEW_COHORT",
                "EXACT_KICKOFF_OR_WITHIN_5_MINUTES",
                "EXACT_OPPONENT_ANCHOR",
                "STRUCTURAL_LABELS_COMPATIBLE",
                "COMPETITION_CONTEXT_ALIGNED",
                "SOURCE_COMPETITOR_ID_TO_API_TEAM_ID",
                "NEGATIVE_EVIDENCE_CLEAR",
                "MANUALLY_INSPECTED_ALLOWLIST",
            ],
            "verified_competition_mapping": competition_target,
            "side_rules": list(detail["side_rules"]),
            "inspection_status": "PASS",
            "inspection_note": "Names and ordered sides agree with the frozen fixture context.",
        })
    recovered.sort(key=lambda row: (row["kickoff"], row["beton_event_id"]))
    return recovered, rejected


def build_team_evidence_graph(
    registry: EvidenceRegistry,
    run: SafeFixtureResolutionRun,
    recovered: list[dict],
) -> dict:
    """Expose distinct-fixture support and fixture-scoped recovery edges."""
    recovered_by_competitor = {
        row["beton_competitor_id"]: row for row in recovered
    }
    edges = []
    for relation in sorted(
        registry.relations.values(), key=lambda row: (row.provider_id, row.canonical_id)
    ):
        edges.append({
            "beton_competitor_id": relation.provider_id,
            "api_team_id": relation.canonical_id,
            "state": relation.state.value,
            "snapshot_observation_count": relation.support_count,
            "distinct_fixture_support": len(relation.supporting_fixture_ids),
            "distinct_opponent_support": len(relation.opponents),
            "fixture_ids": sorted(relation.supporting_fixture_ids),
            "opponent_ids": sorted(relation.opponents),
            "conflict_count": relation.conflict_count,
            "fixture_scoped_recovery": relation.provider_id in recovered_by_competitor,
        })
    existing = {(row["beton_competitor_id"], row["api_team_id"]) for row in edges}
    for row in recovered:
        key = row["beton_competitor_id"], row["api_team_id"]
        if key in existing:
            continue
        edges.append({
            "beton_competitor_id": key[0],
            "api_team_id": key[1],
            "state": "FIXTURE_SCOPED_VERIFIED",
            "snapshot_observation_count": 1,
            "distinct_fixture_support": 1,
            "distinct_opponent_support": 1,
            "fixture_ids": [row["api_fixture_id"]],
            "opponent_ids": [],
            "conflict_count": 0,
            "fixture_scoped_recovery": True,
        })
    edges.sort(key=lambda row: (row["beton_competitor_id"], row["api_team_id"]))
    return {
        "schema_version": "beton_identity_resolution_v1_1",
        "support_unit": "DISTINCT_FIXTURE",
        "repeated_snapshot_policy": "ONE_FIXTURE_COUNTS_ONCE",
        "global_verified_edges": sum(row["state"] == "VERIFIED" for row in edges),
        "fixture_scoped_verified_edges": sum(
            row["state"] == "FIXTURE_SCOPED_VERIFIED" for row in edges
        ),
        "edges": edges,
    }


def normalization_collision_audit(events: list[NormalizedEvent]) -> dict:
    """Collision-audit the existing representations; v1.1 adds no generic rule."""
    stages = ("punctuation_normalized", "designator_normalized", "diacritic_insensitive")
    results = {}
    for stage in stages:
        values = defaultdict(set)
        raw_names = defaultdict(set)
        for event in events:
            for competitor_id, name in (
                (event.home_source_competitor_id, event.home_name),
                (event.away_source_competitor_id, event.away_name),
            ):
                if not competitor_id or not name:
                    continue
                key = getattr(represent_team_name(name), stage)
                values[key].add(str(competitor_id))
                raw_names[key].add(name)
        collisions = [
            {"normalized": key, "competitor_ids": sorted(ids), "names": sorted(raw_names[key])}
            for key, ids in values.items() if key and len(ids) > 1
        ]
        collisions.sort(key=lambda row: row["normalized"])
        results[stage] = {
            "unique_keys": len(values),
            "collision_count": len(collisions),
            "collisions": collisions,
        }
    return {
        "schema_version": "beton_identity_resolution_v1_1",
        "new_generic_normalization_rules": [],
        "rule_change": "NONE",
        "note": "Recoveries are source-ID and fixture scoped, not inferred from a normalized string.",
        "existing_stage_diagnostics": results,
    }


def cutoff_availability_and_freshness(snapshots, safe_rows: list) -> dict:
    observations = defaultdict(list)
    for snapshot, events in snapshots:
        for event in events:
            observations[event.source_event_id].append(snapshot.captured_at)
    definitions = {"T24": 24, "T12": 12, "T6": 6, "T3": 3, "T1": 1}
    output = {}
    for label, hours in definitions.items():
        ages = []
        for row in safe_rows:
            cutoff = row.kickoff - timedelta(hours=hours)
            eligible = [value for value in observations[row.source_event_id] if value <= cutoff]
            if eligible:
                ages.append(int((cutoff - max(eligible)).total_seconds()))
        output[label] = _freshness_row(len(safe_rows), ages)
    close_ages = []
    for row in safe_rows:
        eligible = [
            value for value in observations[row.source_event_id] if value < row.kickoff
        ]
        if eligible:
            close_ages.append(int((row.kickoff - max(eligible)).total_seconds()))
    output["CLOSE"] = _freshness_row(len(safe_rows), close_ages)
    return {
        "schema_version": "beton_identity_resolution_v1_1",
        "availability_definition": "at least one capture at or before cutoff; CLOSE is strictly pre-kickoff",
        "freshness_definition": "seconds from cutoff to latest eligible capture",
        "cutoffs": output,
    }


def _freshness_row(total: int, ages: list[int]) -> dict:
    return {
        "safe_fixtures": total,
        "available_fixtures": len(ages),
        "availability_percentage": round(100 * len(ages) / total, 2) if total else 0.0,
        "freshness_available_only": {
            "median_age_seconds": int(median(ages)) if ages else None,
            "maximum_age_seconds": max(ages) if ages else None,
            "within_1h": sum(value <= 3600 for value in ages),
            "within_3h": sum(value <= 10800 for value in ages),
            "within_6h": sum(value <= 21600 for value in ages),
        },
    }
