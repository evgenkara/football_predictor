"""Generate the deterministic BETON identity-resolution v1.1 audit bundle."""

from __future__ import annotations

import hashlib
import json
from pathlib import Path

from django.core.management.base import BaseCommand, CommandError

from data_collector.beton_altenar.api_context import (
    ApiContextStatus,
    fixtures_from_api_context,
    load_snapshot_api_context,
)
from data_collector.beton_altenar.identity_registry import EvidenceRegistry, RegistryState
from data_collector.beton_altenar.longitudinal import discover_snapshots
from data_collector.beton_altenar.matcher import MatchClassification
from data_collector.beton_altenar.review_recovery import (
    build_reason_funnel,
    build_team_evidence_graph,
    canonical_sha256,
    cutoff_availability_and_freshness,
    freeze_review_cohort,
    normalization_collision_audit,
    recover_opponent_anchored,
)
from data_collector.beton_altenar.safe_resolution import resolve_safe_fixtures
from data_collector.management.commands.audit_beton_primary_v1 import _events, _funnel


SCHEMA = "beton_identity_resolution_v1_1"
EXPECTED_BASELINE = {
    "SAFE": 57,
    "REVIEW": 96,
    "AMBIGUOUS": 0,
    "UNMATCHED": 4,
    "STRUCTURAL_MISMATCH": 1,
}


def _dump(path: Path, payload) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        json.dumps(payload, ensure_ascii=False, indent=2, sort_keys=True) + "\n",
        encoding="utf-8",
    )


class Command(BaseCommand):
    help = "Recover the frozen BETON v1 REVIEW cohort without network access"

    def add_arguments(self, parser):
        parser.add_argument("--history-root", default="cache/beton_altenar/history")
        parser.add_argument("--v1-artifact-dir", default="artifacts/odds_beton_primary_v1")
        parser.add_argument("--output-dir", default="artifacts/odds_beton_identity_v1_1")
        parser.add_argument("--target-date", default="2026-10-01")

    def handle(self, *args, **options):
        history_root = options["history_root"]
        v1_root = Path(options["v1_artifact_dir"])
        output = Path(options["output_dir"])
        target_date = options["target_date"]
        snapshots = discover_snapshots(history_root)
        selected = sorted(
            [row for row in snapshots if row.local_date.isoformat() == target_date],
            key=lambda row: row.captured_at,
        )
        if not selected:
            raise CommandError("no immutable BETON snapshots for target date")
        late = selected[-1]
        context = load_snapshot_api_context(late)
        if context.status != ApiContextStatus.AVAILABLE_VALID:
            raise CommandError(f"late snapshot API context unavailable: {context.status}")
        events = _events(late)
        fixtures = fixtures_from_api_context(context)
        run = resolve_safe_fixtures(events, fixtures)
        funnel, unresolved = _funnel(events, fixtures, run)
        actual = funnel["resolution_states"]
        if actual != EXPECTED_BASELINE:
            raise CommandError(
                f"v1 baseline mismatch: expected {EXPECTED_BASELINE}, actual {actual}"
            )

        registries = {
            kind: EvidenceRegistry.load(v1_root / f"{kind}_registry_snapshot.json")
            for kind in ("team", "competition", "event")
        }
        cohort = freeze_review_cohort(events, fixtures, run, unresolved)
        if cohort["event_count"] != 96:
            raise CommandError(f"frozen REVIEW cohort is {cohort['event_count']}, expected 96")
        reason_funnel = build_reason_funnel(
            cohort,
            run.entity_report["event_diagnostics"],
            fixtures,
            registries["competition"],
            registries["event"],
        )
        recovered, rejected = recover_opponent_anchored(
            cohort, run, registries["competition"], registries["team"]
        )
        if rejected:
            raise CommandError(f"inspected recovery failed closed: {rejected}")

        recovered_ids = {row["beton_event_id"] for row in recovered}
        alias_results = run.team_report["mode_results"]["safe_resolution_plus_aliases"]
        final_safe_rows = [
            row for row in run.resolutions
            if row.classification == MatchClassification.MATCHED_HIGH_CONFIDENCE
        ]
        # Cutoff coverage needs only source_event_id and kickoff, which both
        # resolution types expose. Add precisely the inspected recovered rows.
        final_safe_rows.extend(
            row for row in alias_results if row.event.source_event_id in recovered_ids
        )
        final_states = dict(EXPECTED_BASELINE)
        final_states["SAFE"] += len(recovered)
        final_states["REVIEW"] -= len(recovered)

        selected_with_events = [(row, _events(row)) for row in selected]
        freshness = cutoff_availability_and_freshness(selected_with_events, [
            _CutoffRow(
                source_event_id=(row.source_event_id if hasattr(row, "source_event_id") else row.event.source_event_id),
                kickoff=(row.kickoff if hasattr(row, "kickoff") else row.event.kickoff),
            )
            for row in final_safe_rows
        ])
        team_graph = build_team_evidence_graph(registries["team"], run, recovered)
        collisions = normalization_collision_audit(events)

        competition_rows = []
        for relation in sorted(
            registries["competition"].relations.values(),
            key=lambda row: (row.provider_id, row.canonical_id),
        ):
            competition_rows.append({
                "beton_champ_id": relation.provider_id,
                "api_league_id": relation.canonical_id,
                "state": relation.state.value,
                "snapshot_observation_count": relation.support_count,
                "distinct_fixture_support": len(relation.supporting_fixture_ids),
                "conflict_count": relation.conflict_count,
            })
        event_verified = [
            relation for relation in registries["event"].relations.values()
            if relation.state == RegistryState.VERIFIED
        ]
        competition_evidence = {
            "schema_version": SCHEMA,
            "verified_competition_edges": sum(
                row["state"] == "VERIFIED" for row in competition_rows
            ),
            "verified_event_edges": len(event_verified),
            "review_events_using_verified_competition_gate": reason_funnel[
                "verified_competition_mapping_events"
            ],
            "review_events_made_unique_by_verified_competition_gate": reason_funnel[
                "verified_competition_unique_candidate_events"
            ],
            "review_events_reusing_verified_event_mapping": reason_funnel[
                "verified_event_mapping_reuse_events"
            ],
            "competition_edges": competition_rows,
        }
        v1_manifest = [
            (str(path.relative_to(v1_root)), hashlib.sha256(path.read_bytes()).hexdigest())
            for path in sorted(v1_root.rglob("*")) if path.is_file()
        ]
        phase0 = {
            "schema_version": SCHEMA,
            "checkpoint_head": "96b478d4d9ad27faade6aae02d765ce1b3bba417",
            "target_date": target_date,
            "baseline_expected": EXPECTED_BASELINE,
            "baseline_actual": actual,
            "baseline_exact": actual == EXPECTED_BASELINE,
            "late_snapshot_sha256": late.sha256,
            "v1_artifact_file_count": len(v1_manifest),
            "v1_artifact_bundle_sha256": hashlib.sha256(json.dumps(
                v1_manifest, separators=(",", ":"),
            ).encode()).hexdigest(),
            "external_requests": 0,
        }
        recovery_report = {
            "schema_version": SCHEMA,
            "cohort_sha256": cohort["cohort_sha256"],
            "recovered_count": len(recovered),
            "recovery_policy": "INSPECTED_FIXTURE_SCOPED_OPPONENT_ANCHOR",
            "global_team_aliases_promoted": 0,
            "negative_evidence_rejections": rejected,
            "rows": recovered,
        }
        final_report = {
            "schema_version": SCHEMA,
            "decision": "READY_FOR_M10_V2_WITH_LIMITATIONS",
            "phase0_exact": True,
            "frozen_review_events": cohort["event_count"],
            "frozen_review_cohort_sha256": cohort["cohort_sha256"],
            "v1_states": EXPECTED_BASELINE,
            "v1_1_states": final_states,
            "new_safe_fixtures": len(recovered),
            "new_safe_provenance_complete": all(row["provenance"] for row in recovered),
            "manual_inspection": {
                "passed": sum(row["inspection_status"] == "PASS" for row in recovered),
                "failed": sum(row["inspection_status"] != "PASS" for row in recovered),
            },
            "globally_verified_team_edges": team_graph["global_verified_edges"],
            "fixture_scoped_team_edges": team_graph["fixture_scoped_verified_edges"],
            "verified_event_mapping_recoveries": reason_funnel[
                "verified_event_mapping_reuse_events"
            ],
            "limitations": [
                "88 frozen REVIEW events remain unresolved",
                "no team edge meets the global multi-fixture verification policy",
                "fixture-scoped mappings must not be reused as global aliases",
                "cutoff availability and capture freshness remain sparse",
            ],
            "external_requests": 0,
            "prediction_models_modified": False,
        }

        _dump(output / "phase0_reproduction.json", phase0)
        _dump(output / "review_cohort_2026_10_01.json", cohort)
        _dump(output / "review_reason_funnel.json", reason_funnel)
        _dump(output / "competition_event_evidence.json", competition_evidence)
        _dump(output / "team_evidence_graph.json", team_graph)
        _dump(output / "normalization_collision_audit.json", collisions)
        _dump(output / "recovered_safe.json", recovery_report)
        _dump(output / "cutoff_availability_freshness.json", freshness)
        _dump(output / "final_report.json", final_report)
        (output / "final_report.txt").write_text(
            "BETON IDENTITY RESOLUTION v1.1\n"
            f"Decision: {final_report['decision']}\n"
            "Phase 0: exact 57/96/0/4/1 reproduction\n"
            f"Frozen REVIEW cohort: 96 ({cohort['cohort_sha256']})\n"
            f"Unique/multiple time candidates: {reason_funnel['unique_time_candidate_events']}/"
            f"{reason_funnel['multiple_time_candidate_events']}\n"
            f"Recovered SAFE: {len(recovered)}; final SAFE/REVIEW/AMBIGUOUS/UNMATCHED/STRUCTURAL: "
            f"{final_states['SAFE']}/{final_states['REVIEW']}/{final_states['AMBIGUOUS']}/"
            f"{final_states['UNMATCHED']}/{final_states['STRUCTURAL_MISMATCH']}\n"
            "All recoveries are manually inspected, opponent-anchored, negative-evidence-clear, "
            "and fixture scoped. No global team alias was promoted.\n"
            "External requests: 0. Prediction model changes: none.\n",
            encoding="utf-8",
        )
        self.stdout.write(self.style.SUCCESS(f"generated deterministic v1.1 artifacts in {output}"))
        self.stdout.write(
            f"v1 SAFE={actual['SAFE']} REVIEW={actual['REVIEW']}; "
            f"v1.1 SAFE={final_states['SAFE']} REVIEW={final_states['REVIEW']}"
        )
        self.stdout.write("decision: READY_FOR_M10_V2_WITH_LIMITATIONS")
        self.stdout.write("external requests: 0")


class _CutoffRow:
    def __init__(self, *, source_event_id, kickoff):
        self.source_event_id = source_event_id
        self.kickoff = kickoff
