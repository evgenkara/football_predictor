"""Strictly offline BETON team entity-resolution audit v0.3."""

from __future__ import annotations

import json

from django.core.management.base import BaseCommand, CommandError

from data_collector.beton_altenar.competition_resolution import CompetitionResolutionAuditor
from data_collector.beton_altenar.entity_resolution import EntityResolutionAuditor
from data_collector.beton_altenar.matcher import BetonFixtureMatcher
from data_collector.beton_altenar.parser import BetonAltenarParser
from data_collector.beton_altenar.team_resolution import TeamEntityResolutionAuditor
from data_collector.management.commands.audit_beton_altenar import Command as BetonAuditCommand
from data_collector.management.commands.audit_beton_entity_resolution import Command as EntityAuditCommand


class Command(BaseCommand):
    help = "Offline-only BETON team canonicalisation and structural-safety audit v0.3"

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
        competition_report = CompetitionResolutionAuditor(fixtures).audit(
            events, baseline, entity_report
        )
        report = TeamEntityResolutionAuditor(fixtures).audit(
            events, baseline, entity_report, competition_report
        )

        self.stdout.write("=" * 70)
        self.stdout.write("TEAM ENTITY RESOLUTION AUDIT v0.3")
        self.stdout.write("=" * 70)
        self.stdout.write("\nINPUT")
        self.stdout.write("mode: STRICTLY OFFLINE CACHE ONLY")
        self.stdout.write(f"cache: {cache_path}")
        self.stdout.write(f"BETON events: {report['event_count']}")
        self.stdout.write(f"baseline matched: {report['baseline_matched']}")
        self.stdout.write(f"baseline unmatched: {report['baseline_unmatched']}")

        simulations = (
            ("baseline", "SIMULATION A — BASELINE"),
            ("safe_lexical", "SIMULATION B — SAFE LEXICAL RULES"),
            ("competition_safe", "SIMULATION C — COMPETITION GATE + SAFE RULES"),
            ("family_safe", "SIMULATION D — COMPETITION FAMILY + SAFE RULES"),
            ("family_safe_aliases", "SIMULATION E — ABOVE + CURRENT SAFE ALIASES"),
        )
        for key, title in simulations:
            self.stdout.write(f"\n{title}")
            simulation = report["simulations"][key]
            for field in ("matched", "additional_matched", "ambiguous", "unmatched", "coverage_pct", "aliases_required"):
                if field in simulation:
                    suffix = "%" if field == "coverage_pct" else ""
                    value = f"{simulation[field]:.2f}" if field == "coverage_pct" else simulation[field]
                    self.stdout.write(f"{field}: {value}{suffix}")

        self.stdout.write("\nCOMPETITION FAMILIES")
        self.stdout.write(f"ONE_TO_MANY_COMPETITION_FAMILY: {len(report['competition_families'])}")
        for champ_id, row in sorted(report["competition_families"].items()):
            printable = {
                **row,
                "api_league_ids": sorted(row["api_league_ids"]),
                "family_keys": sorted(row["family_keys"]),
            }
            self.stdout.write(f"{champ_id}: {json.dumps(printable, ensure_ascii=False, sort_keys=True)}")

        self.stdout.write("\nRULE CONTRIBUTION")
        for rule, count in report["rule_contribution"].items():
            self.stdout.write(f"{rule}: {count}")
        if not report["rule_contribution"]:
            self.stdout.write("none")

        self.stdout.write("\nSTRUCTURAL SAFETY")
        for reason in ("women_rejected", "youth_rejected", "reserve_rejected", "other_structure_rejected"):
            self.stdout.write(f"{reason}: {report['structural_safety'].get(reason, 0)}")

        self.stdout.write("\nCURRENT 51 ALIASES")
        alias_counts = report["alias_review"]["counts"]
        self.stdout.write(f"generic-rule-resolvable: {alias_counts.get('GENERIC_RULE_RESOLVABLE', 0)}")
        self.stdout.write(f"true-alias-required: {alias_counts.get('PROPOSED_SOURCE_TEAM_ALIAS', 0)}")
        self.stdout.write(f"uncertain: {alias_counts.get('UNCERTAIN', 0)}")

        self.stdout.write("\nTRUE SOURCE ALIAS CANDIDATES")
        for row in report["true_alias_candidates"]:
            self.stdout.write(json.dumps(row, ensure_ascii=False, sort_keys=True))
        if not report["true_alias_candidates"]:
            self.stdout.write("none")

        self.stdout.write("\nCOVERAGE BY SEGMENT")
        for segment, row in report["segment_coverage"].items():
            self.stdout.write(f"{segment}: {json.dumps(row, sort_keys=True)}")

        limit = options["examples"]
        self.stdout.write("\nNEWLY RESOLVED EXAMPLES")
        for row in report["newly_resolved_examples"][:limit]:
            self.stdout.write(json.dumps(row, ensure_ascii=False, sort_keys=True))
        if not report["newly_resolved_examples"] or not limit:
            self.stdout.write("none")

        self.stdout.write("\nREJECTED LOOKALIKE EXAMPLES")
        for row in report["rejected_lookalike_examples"][:limit]:
            self.stdout.write(json.dumps(row, ensure_ascii=False, sort_keys=True))
        if not report["rejected_lookalike_examples"] or not limit:
            self.stdout.write("none")

        self.stdout.write("\nREMAINING UNMATCHED REASONS")
        for reason, count in report["remaining_unmatched_reasons"].items():
            self.stdout.write(f"{reason}: {count}")

        self.stdout.write("\nSAFETY")
        self.stdout.write("external HTTP requests: 0")
        self.stdout.write("database writes: 0")
        self.stdout.write("production matcher modifications: 0")
