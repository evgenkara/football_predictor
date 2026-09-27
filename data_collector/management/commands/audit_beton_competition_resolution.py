"""Offline competition-resolution audit for cached BETON en-GB TODAY data."""

from __future__ import annotations

import json

from collections import Counter

from django.core.management.base import BaseCommand, CommandError

from data_collector.beton_altenar.competition_resolution import CompetitionResolutionAuditor
from data_collector.beton_altenar.entity_resolution import EntityResolutionAuditor
from data_collector.beton_altenar.matcher import BetonFixtureMatcher
from data_collector.beton_altenar.parser import BetonAltenarParser
from data_collector.management.commands.audit_beton_altenar import Command as BetonAuditCommand
from data_collector.management.commands.audit_beton_entity_resolution import Command as EntityAuditCommand


class Command(BaseCommand):
    help = "Offline-only competition mapping and gated rematching audit"

    def add_arguments(self, parser):
        parser.add_argument("--culture", default="en-GB")
        parser.add_argument("--cache-dir", default="cache/beton_altenar")
        parser.add_argument("--examples", type=int, default=20)

    def handle(self, *args, **options):
        if not 0 <= options["examples"] <= 100:
            raise CommandError("--examples must be between 0 and 100")
        cache_path, payload = EntityAuditCommand()._cached_payload(
            options["culture"], options["cache_dir"]
        )
        events = list(BetonAltenarParser().normalize_response(payload).events)
        fixtures = BetonAuditCommand()._load_api_fixtures(events)
        baseline = BetonFixtureMatcher().match_all(events, fixtures)
        entity_report = EntityResolutionAuditor(fixtures).audit(events, baseline)
        report = CompetitionResolutionAuditor(fixtures).audit(
            events, baseline, entity_report
        )

        self.stdout.write("=" * 70)
        self.stdout.write("COMPETITION RESOLUTION AUDIT")
        self.stdout.write("=" * 70)
        self.stdout.write("\nINPUT")
        self.stdout.write("mode: STRICTLY OFFLINE CACHE ONLY")
        self.stdout.write(f"cache: {cache_path}")
        self.stdout.write(f"BETON events: {report['event_count']}")
        self.stdout.write(f"baseline matched: {report['baseline_matched']}")
        self.stdout.write(f"baseline unmatched: {report['baseline_unmatched']}")

        self.stdout.write("\nSTRICT HIGH-CONFIDENCE RULE")
        self.stdout.write("one API league target; support >= 2 independent events; zero target conflict;")
        self.stdout.write("no country/competition-structure conflict; at least one baseline match;")
        self.stdout.write("league-name similarity alone is never identity evidence; support=1 is REVIEW.")

        self.stdout.write("\nCOMPETITION MAPS")
        counts = report["competition_map_counts"]
        for classification in (
            "HIGH_CONFIDENCE_COMPETITION_MAP",
            "REVIEW_COMPETITION_MAP",
            "CONFLICTING_COMPETITION_MAP",
            "INSUFFICIENT_EVIDENCE",
        ):
            self.stdout.write(f"{classification}: {counts.get(classification, 0)}")

        self.stdout.write("\nMULTIPLE-TIME-CANDIDATE ANALYSIS")
        for key, value in report["multiple_candidate_analysis"].items():
            self.stdout.write(f"{key}: {value}")

        self.stdout.write("\nLEAGUE/COUNTRY-MISMATCH ANALYSIS")
        for key, value in report["mismatch_analysis"]["counts"].items():
            self.stdout.write(f"{key}: {value}")
        for category, examples in sorted(report["mismatch_analysis"]["examples"].items()):
            for example in examples[:3]:
                self.stdout.write(f"{category}: {json.dumps(example, ensure_ascii=False, sort_keys=True)}")

        for key, title in (
            ("baseline", "SIMULATION A — BASELINE"),
            ("country_gate", "COUNTRY GATE — SEPARATE DIAGNOSTIC"),
            ("competition_gate", "SIMULATION B — HIGH-CONFIDENCE COMPETITION GATE"),
            (
                "competition_gate_team_aliases",
                "SIMULATION C — COMPETITION GATE + SAFE TEAM ALIASES",
            ),
        ):
            self.stdout.write(f"\n{title}")
            simulation = report["simulations"][key]
            for field in (
                "matched", "additional_matched", "ambiguous", "became_ambiguous",
                "unmatched", "coverage_pct", "mapped_events", "candidates_removed",
                "rejected_due_to_competition_mismatch", "aliases_required",
            ):
                if field in simulation:
                    value = simulation[field]
                    self.stdout.write(
                        f"{field}: {value:.2f}%" if field == "coverage_pct" else f"{field}: {value}"
                    )

        self.stdout.write("\nTOP COMPETITION MAPPINGS")
        for row in report["competition_maps"][:30]:
            if row["classification"] == "INSUFFICIENT_EVIDENCE":
                continue
            self.stdout.write(json.dumps(row, ensure_ascii=False, sort_keys=True))

        self.stdout.write("\nCONFLICTS")
        for row in report["conflicts"][:30]:
            self.stdout.write(json.dumps(row, ensure_ascii=False, sort_keys=True))
        if not report["conflicts"]:
            self.stdout.write("none")

        limit = options["examples"]
        self.stdout.write("\nNEWLY RESOLVED EXAMPLES")
        for row in report["newly_resolved_examples"][:limit]:
            self.stdout.write(json.dumps(row, ensure_ascii=False, sort_keys=True))
        if not report["newly_resolved_examples"] or not limit:
            self.stdout.write("none")

        self.stdout.write("\nSTILL UNRESOLVED EXAMPLES")
        for row in report["still_unresolved_examples"][:limit]:
            self.stdout.write(json.dumps(row, ensure_ascii=False, sort_keys=True))
        if not report["still_unresolved_examples"] or not limit:
            self.stdout.write("none")

        self.stdout.write("\nFUTURE REGISTRY ASSESSMENT")
        high_count = counts.get("HIGH_CONFIDENCE_COMPETITION_MAP", 0)
        self.stdout.write(
            "A proposed/verified/rejected source competition registry is justified for review."
            if high_count
            else "Evidence is not yet sufficient to justify a verified competition registry."
        )
        self.stdout.write(
            "Suggested fields: source, source_competition_id, source_category_id, source_name, "
            "target_provider, target_league_id, confidence, support_count, conflict_count, "
            "first_seen, last_verified, status(PROPOSED/VERIFIED/REJECTED)."
        )

        self.stdout.write("\nSAFETY")
        self.stdout.write("external HTTP requests: 0")
        self.stdout.write("database writes: 0")
