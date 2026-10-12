"""Strictly offline cross-snapshot BETON team-identity evidence audit."""

from __future__ import annotations

import json
from collections import Counter
from zoneinfo import ZoneInfo

from django.conf import settings
from django.core.management.base import BaseCommand, CommandError

from data_collector.beton_altenar.longitudinal import (
    discover_snapshots,
)
from data_collector.beton_altenar.api_context import (
    ApiContextStatus,
    fixtures_from_api_context,
    load_snapshot_api_context,
)
from data_collector.beton_altenar.longitudinal_entity import (
    aggregate_team_mapping_evidence,
    evidence_summary,
    proposed_alias_observations,
    safe_mapping_observations,
)
from data_collector.beton_altenar.matcher import MatchClassification
from data_collector.beton_altenar.parser import BetonAltenarParser
from data_collector.beton_altenar.safe_resolution import resolve_safe_fixtures
from data_collector.beton_altenar.target_coverage import (
    local_day_bounds,
)
from data_collector.management.commands.audit_beton_altenar import (
    Command as BetonAuditCommand,
)


class Command(BaseCommand):
    help = (
        "Offline longitudinal BETON competitorId -> API-Football team_id "
        "evidence audit"
    )

    def add_arguments(self, parser):
        parser.add_argument(
            "--history-root",
            default="cache/beton_altenar/history",
        )
        parser.add_argument(
            "--examples",
            type=int,
            default=30,
        )
        parser.add_argument(
            "--allow-legacy-current-db",
            action="store_true",
            help="Explicitly permit non-reproducible current-DB reconstruction for legacy snapshots",
        )

    def handle(self, *args, **options):
        if not 0 <= options["examples"] <= 500:
            raise CommandError(
                "--examples must be between 0 and 500"
            )

        try:
            snapshots = discover_snapshots(
                options["history_root"]
            )
        except (
            OSError,
            ValueError,
            KeyError,
            TypeError,
        ) as exc:
            raise CommandError(
                f"Cannot load BETON history: {exc}"
            ) from exc

        self.stdout.write("=" * 70)
        self.stdout.write(
            "BETON LONGITUDINAL TEAM EVIDENCE v0.5"
        )
        self.stdout.write("=" * 70)
        self.stdout.write("mode: STRICTLY OFFLINE")
        self.stdout.write("external HTTP requests: 0")
        self.stdout.write("database writes: 0")
        self.stdout.write(
            f"snapshots: {len(snapshots)}"
        )

        if not snapshots:
            self.stdout.write("No snapshots found.")
            return

        parser = BetonAltenarParser()
        fixture_loader = BetonAuditCommand()
        zone = ZoneInfo(settings.TIME_ZONE)

        observations = []

        self.stdout.write("")
        self.stdout.write("SNAPSHOT RESOLUTION")

        for index, snapshot in enumerate(
            snapshots,
            start=1,
        ):
            if snapshot.culture != "en-GB":
                raise CommandError(
                    "Longitudinal canonical history must use "
                    f"en-GB; got {snapshot.culture!r} in "
                    f"{snapshot.metadata_path}"
                )

            parsed = parser.normalize_response(
                snapshot.payload
            )

            events = [
                event
                for event in parsed.events
                if (
                    event.kickoff is None
                    or event.kickoff.astimezone(zone).date()
                    == snapshot.local_date
                )
            ]

            context = load_snapshot_api_context(snapshot)
            self.stdout.write("\nAPI CONTEXT")
            if context.status == ApiContextStatus.AVAILABLE_VALID:
                manifest = context.manifest or {}
                fixtures = fixtures_from_api_context(context)
                self.stdout.write("status: AVAILABLE_VALID")
                self.stdout.write(f"schema: {manifest['schema_version']}")
                self.stdout.write(f"manifest captured_at: {manifest['manifest_captured_at']}")
                self.stdout.write(f"BETON captured_at: {manifest['beton_snapshot_captured_at']}")
                self.stdout.write(f"capture delta seconds: {manifest['capture_delta_seconds']}")
                self.stdout.write(f"fixtures frozen: {manifest['fixture_count']}")
                self.stdout.write(f"manifest sha256: {manifest['manifest_sha256']}")
                self.stdout.write(f"BETON snapshot sha256: {manifest['beton_snapshot_sha256']}")
                self.stdout.write("reconstruction: IMMUTABLE_CAPTURE_TIME_CONTEXT")
            elif context.status == ApiContextStatus.MISSING_LEGACY:
                self.stdout.write("status: LEGACY_CONTEXT_MISSING")
                self.stdout.write("reconstruction: NOT_AVAILABLE")
                if not options["allow_legacy_current_db"]:
                    self.stdout.write("entity resolution: NOT_REPRODUCIBLE; snapshot skipped")
                    continue
                self.stdout.write(self.style.WARNING("NON_REPRODUCIBLE_CURRENT_DB_FALLBACK"))
                day_start, day_end = local_day_bounds(snapshot.local_date, settings.TIME_ZONE)
                fixtures = fixture_loader._load_api_fixtures(events, start=day_start, end=day_end)
            else:
                raise CommandError(f"API context {context.status}: {context.reason}")

            resolution = resolve_safe_fixtures(
                events,
                fixtures,
            )
            safe_results = resolution.safe_results

            safe_observations = (
                safe_mapping_observations(
                    snapshot,
                    safe_results,
                )
            )

            alias_observations = (
                proposed_alias_observations(
                    snapshot,
                    resolution.team_report[
                        "true_alias_candidates"
                    ],
                )
            )

            observations.extend(safe_observations)
            observations.extend(alias_observations)

            safe_matches = sum(
                result.classification
                == MatchClassification.MATCHED_HIGH_CONFIDENCE
                for result in safe_results
            )

            self.stdout.write(
                f"{index:03d} "
                f"date={snapshot.local_date.isoformat()} "
                f"events={len(events)} "
                f"api_fixtures={len(fixtures)} "
                f"safe_matches={safe_matches} "
                f"safe_team_observations="
                f"{len(safe_observations)} "
                f"proposed_alias_observations="
                f"{len(alias_observations)}"
            )

        rows = aggregate_team_mapping_evidence(
            observations
        )
        summary = evidence_summary(rows)

        self.stdout.write("")
        self.stdout.write("EVIDENCE SUMMARY")
        self.stdout.write(
            f"mapping pairs: {summary['mapping_pairs']}"
        )
        self.stdout.write(
            f"BETON competitorIds: "
            f"{summary['competitor_ids']}"
        )
        self.stdout.write(
            f"safe-supported pairs: "
            f"{summary['safe_supported_pairs']}"
        )
        self.stdout.write(
            f"proposed-only pairs: "
            f"{summary['proposed_only_pairs']}"
        )
        self.stdout.write(
            f"conflicting pairs: "
            f"{summary['conflicting_pairs']}"
        )

        self.stdout.write("")
        self.stdout.write("CLASSIFICATIONS")

        counts = Counter(
            row["classification"]
            for row in rows
        )

        for classification in (
            "CONFLICTING",
            "STRONG_REPEATED_CANDIDATE",
            "REPEATED_CONSISTENT",
            "REPEATED_SAME_FIXTURE",
            "SINGLE_OBSERVATION",
            "PROPOSED_ONLY",
        ):
            self.stdout.write(
                f"{classification}: "
                f"{counts.get(classification, 0)}"
            )

        priority_rows = [
            row
            for row in rows
            if row["classification"]
            in {
                "CONFLICTING",
                "STRONG_REPEATED_CANDIDATE",
                "REPEATED_CONSISTENT",
                "REPEATED_SAME_FIXTURE",
            }
        ]

        self.stdout.write("")
        self.stdout.write("REPEATED / CONFLICTING EVIDENCE")

        if priority_rows:
            for row in priority_rows[
                : options["examples"]
            ]:
                self.stdout.write(
                    json.dumps(
                        row,
                        ensure_ascii=False,
                        sort_keys=True,
                    )
                )
        else:
            self.stdout.write(
                "none — expected while only one independent "
                "snapshot/date exists"
            )

        singles = [
            row
            for row in rows
            if row["classification"]
            == "SINGLE_OBSERVATION"
        ]

        self.stdout.write("")
        self.stdout.write("SINGLE OBSERVATION EXAMPLES")

        for row in singles[: options["examples"]]:
            self.stdout.write(
                json.dumps(
                    row,
                    ensure_ascii=False,
                    sort_keys=True,
                )
            )

        if not singles:
            self.stdout.write("none")

        proposed = [
            row
            for row in rows
            if row["classification"]
            == "PROPOSED_ONLY"
        ]

        self.stdout.write("")
        self.stdout.write("PROPOSED-ONLY ALIAS EVIDENCE")

        for row in proposed[: options["examples"]]:
            self.stdout.write(
                json.dumps(
                    row,
                    ensure_ascii=False,
                    sort_keys=True,
                )
            )

        if not proposed:
            self.stdout.write("none")

        self.stdout.write("")
        self.stdout.write("SAFETY")
        self.stdout.write("external HTTP requests: 0")
        self.stdout.write("database writes: 0")
        self.stdout.write("aliases persisted: 0")
        self.stdout.write(
            "production matcher modifications: 0"
        )
