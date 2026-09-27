"""Offline audit of immutable BETON/Altenar historical snapshots."""

from __future__ import annotations

from pathlib import Path

from django.core.management.base import BaseCommand, CommandError

from data_collector.beton_altenar.longitudinal import (
    discover_snapshots,
    duplicate_groups,
    history_summary,
)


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
            self.stdout.write(
                f"{index:03d} "
                f"captured={snapshot.captured_at.isoformat()} "
                f"date={snapshot.local_date.isoformat()} "
                f"scope={snapshot.scope} "
                f"culture={snapshot.culture} "
                f"events={snapshot.event_count} "
                f"markets={snapshot.market_count} "
                f"odds={snapshot.odd_count} "
                f"sha256={snapshot.sha256[:12]}..."
            )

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
