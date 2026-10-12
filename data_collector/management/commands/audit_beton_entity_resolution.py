"""Offline entity-resolution diagnostic for a cached BETON snapshot."""

from __future__ import annotations

import json

from collections import Counter
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

from django.conf import settings
from django.core.management.base import BaseCommand, CommandError

from data_collector.beton_altenar.client import BetonAltenarClient
from data_collector.beton_altenar.entity_resolution import EntityResolutionAuditor
from data_collector.beton_altenar.matcher import BetonFixtureMatcher
from data_collector.beton_altenar.parser import BetonAltenarParser
from data_collector.beton_altenar.provider import BetonAltenarOddsProvider
from data_collector.management.commands.audit_beton_altenar import Command as BetonAuditCommand


class Command(BaseCommand):
    help = "Offline-only entity-resolution audit for a cached BETON TODAY coupon"

    def add_arguments(self, parser):
        parser.add_argument("--culture", default="en-GB")
        parser.add_argument("--cache-dir", default="cache/beton_altenar")
        parser.add_argument("--examples", type=int, default=20)

    def _cached_payload(self, culture: str, cache_dir: str | Path):
        client = BetonAltenarClient(request_budget=1, cache_dir=cache_dir)
        provider = BetonAltenarOddsProvider(
            client,
            timezone_name=settings.TIME_ZONE,
            culture=culture,
        )
        target_date = datetime.now(ZoneInfo(settings.TIME_ZONE)).date()
        path = client._cache_path(provider.ENDPOINT, provider._params(1, target_date))
        try:
            envelope = json.loads(path.read_text(encoding="utf-8"))
            payload = envelope["payload"]
        except (OSError, json.JSONDecodeError, KeyError, TypeError) as exc:
            raise CommandError(
                f"Cached {culture} TODAY response is unavailable or invalid: {path}. "
                "This offline command will not fetch it."
            ) from exc
        if not isinstance(payload, dict):
            raise CommandError(f"Cached response payload is not an object: {path}")
        return path, payload

    def handle(self, *args, **options):
        if not 0 <= options["examples"] <= 100:
            raise CommandError("--examples must be between 0 and 100")
        cache_path, payload = self._cached_payload(options["culture"], options["cache_dir"])
        events = list(BetonAltenarParser().normalize_response(payload).events)
        fixtures = BetonAuditCommand()._load_api_fixtures(events)
        baseline = BetonFixtureMatcher().match_all(events, fixtures)
        report = EntityResolutionAuditor(fixtures).audit(events, baseline)

        self.stdout.write("=" * 70)
        self.stdout.write("ENTITY RESOLUTION AUDIT")
        self.stdout.write("=" * 70)
        self.stdout.write("\nINPUT")
        self.stdout.write(f"mode: OFFLINE CACHE ONLY")
        self.stdout.write(f"cache: {cache_path}")
        self.stdout.write(f"culture: {options['culture']}")
        self.stdout.write(f"BETON events: {report['event_count']}")
        self.stdout.write(f"baseline matched: {report['baseline_matched']}")
        self.stdout.write(f"baseline ambiguous: {report['baseline_ambiguous']}")
        self.stdout.write(f"baseline unmatched: {report['baseline_unmatched']}")

        self.stdout.write("\nUNMATCHED REASON BUCKETS")
        for bucket, count in report["reason_buckets"].items():
            self.stdout.write(f"{bucket}: {count}")

        team_counts = Counter(row["confidence_class"] for row in report["team_aliases"])
        self.stdout.write("\nTEAM ALIAS CANDIDATES")
        for classification in (
            "HIGH_CONFIDENCE_ALIAS_CANDIDATE", "NEEDS_REVIEW", "CONFLICTING"
        ):
            self.stdout.write(f"{classification}: {team_counts[classification]}")

        league_counts = Counter(row["confidence_class"] for row in report["league_aliases"])
        self.stdout.write("\nLEAGUE ALIAS CANDIDATES")
        for classification in (
            "HIGH_CONFIDENCE_ALIAS_CANDIDATE", "NEEDS_REVIEW", "CONFLICTING"
        ):
            self.stdout.write(f"{classification}: {league_counts[classification]}")
        for row in report["league_aliases"][:20]:
            self.stdout.write(json.dumps(row, ensure_ascii=False, sort_keys=True))

        self.stdout.write("\nTOP REPEATED MAPPINGS")
        repeated = [row for row in report["team_aliases"] if row["support_count"] > 1]
        for row in repeated[:20]:
            self.stdout.write(json.dumps(row, ensure_ascii=False, sort_keys=True))
        if not repeated:
            self.stdout.write("none in this single-day snapshot")
            self.stdout.write("single-support candidates (first 20):")
            for row in report["team_aliases"][:20]:
                self.stdout.write(json.dumps(row, ensure_ascii=False, sort_keys=True))

        simulation = report["simulation"]
        baseline_pct = 100 * report["baseline_matched"] / report["event_count"] if report["event_count"] else 0
        self.stdout.write("\nSIMULATION")
        self.stdout.write(f"baseline matched: {report['baseline_matched']}")
        self.stdout.write(f"baseline coverage: {baseline_pct:.2f}%")
        self.stdout.write(f"additional simulated matched: {simulation['additional_matched']}")
        self.stdout.write(f"remaining unmatched: {simulation['remaining_unmatched']}")
        self.stdout.write(f"simulated safe-alias coverage: {simulation['coverage_pct']:.2f}%")
        self.stdout.write(f"aliases required: {simulation['aliases_required']}")

        self.stdout.write("\nREPRESENTATIVE EXAMPLES")
        for row in report["examples"][:options["examples"]]:
            self.stdout.write(json.dumps(row, ensure_ascii=False, sort_keys=True))
        if not report["examples"] or not options["examples"]:
            self.stdout.write("none")

        self.stdout.write("\nSAFETY")
        self.stdout.write("external HTTP requests: 0")
        self.stdout.write("database writes: 0")
