"""Offline audit of immutable BETON/Altenar historical snapshots."""

from __future__ import annotations

from pathlib import Path

from django.core.management.base import BaseCommand, CommandError

from data_collector.beton_altenar.longitudinal import (
    discover_snapshots,
    duplicate_groups,
    history_summary,
)
from data_collector.beton_altenar.api_context import ApiContextStatus, load_snapshot_api_context


class Command(BaseCommand):
    help = "Audit local BETON longitudinal snapshots with zero HTTP"

    def add_arguments(self, parser):
        parser.add_argument(
            "--history-root",
            default="cache/beton_altenar/history",
            help="Local immutable BETON snapshot history root",
        )

    def handle(self, *args, **options):
        root = Path(options["history_root"])

        self.stdout.write("=" * 70)
        self.stdout.write("BETON LONGITUDINAL AUDIT v0.5")
        self.stdout.write("=" * 70)
        self.stdout.write("mode: OFFLINE")
        self.stdout.write("external HTTP requests: 0")
        self.stdout.write(f"history_root: {root}")

        try:
            snapshots = discover_snapshots(root)
        except (
            OSError,
            ValueError,
            KeyError,
            TypeError,
        ) as exc:
            raise CommandError(
                f"Cannot load BETON history: {exc}"
            ) from exc

        summary = history_summary(snapshots)
        duplicates = duplicate_groups(snapshots)

        self.stdout.write("")
        self.stdout.write("SUMMARY")
        self.stdout.write(f"snapshots: {summary['snapshots']}")
        self.stdout.write(
            f"distinct local dates: {summary['distinct_dates']}"
        )
        self.stdout.write(
            f"distinct payloads: {summary['distinct_payloads']}"
        )
        self.stdout.write(
            f"events observed: {summary['events_observed']}"
        )
        self.stdout.write(
            f"markets observed: {summary['markets_observed']}"
        )
        self.stdout.write(
            f"odds observed: {summary['odds_observed']}"
        )
        self.stdout.write(
            f"duplicate payload groups: {len(duplicates)}"
        )

        self.stdout.write("")
        self.stdout.write("SNAPSHOTS")

        if not snapshots:
            self.stdout.write("No snapshots found.")
            return

        for index, snapshot in enumerate(snapshots, start=1):
            context = load_snapshot_api_context(snapshot)
            context_label = (
                "LEGACY_CONTEXT_MISSING"
                if context.status == ApiContextStatus.MISSING_LEGACY
                else context.status.value
            )
            self.stdout.write(
                f"{index:03d} "
                f"captured={snapshot.captured_at.isoformat()} "
                f"date={snapshot.local_date.isoformat()} "
                f"scope={snapshot.scope} "
                f"culture={snapshot.culture} "
                f"events={snapshot.event_count} "
                f"markets={snapshot.market_count} "
                f"odds={snapshot.odd_count} "
                f"sha256={snapshot.sha256[:12]}... "
                f"context_status={context_label}"
            )
            self.stdout.write("  API CONTEXT")
            if context.status == ApiContextStatus.AVAILABLE_VALID:
                manifest = context.manifest or {}
                self.stdout.write("  status: AVAILABLE_VALID")
                self.stdout.write(f"  schema: {manifest['schema_version']}")
                self.stdout.write(f"  manifest captured_at: {manifest['manifest_captured_at']}")
                self.stdout.write(f"  BETON captured_at: {manifest['beton_snapshot_captured_at']}")
                self.stdout.write(f"  capture delta seconds: {manifest['capture_delta_seconds']}")
                self.stdout.write(f"  fixtures frozen: {manifest['fixture_count']}")
                self.stdout.write(f"  manifest sha256: {manifest['manifest_sha256']}")
                self.stdout.write(f"  BETON snapshot sha256: {manifest['beton_snapshot_sha256']}")
                self.stdout.write("  reconstruction: IMMUTABLE_CAPTURE_TIME_CONTEXT")
            elif context.status == ApiContextStatus.MISSING_LEGACY:
                self.stdout.write("  status: LEGACY_CONTEXT_MISSING")
                self.stdout.write("  reconstruction: NOT_AVAILABLE")
            else:
                self.stdout.write(f"  status: {context.status.value}")
                self.stdout.write("  reconstruction: NOT_AVAILABLE")
                self.stdout.write(f"  reason: {context.reason}")

        if duplicates:
            self.stdout.write("")
            self.stdout.write("DUPLICATE PAYLOADS")
            for sha256, items in sorted(duplicates.items()):
                self.stdout.write(
                    f"{sha256} snapshots={len(items)}"
                )
                for snapshot in items:
                    self.stdout.write(
                        f"  {snapshot.metadata_path}"
                    )
