from __future__ import annotations

import json
from datetime import timezone as dt_timezone
from pathlib import Path

from django.core.management.base import BaseCommand, CommandError
from django.db import transaction
from django.utils import timezone
from django.utils.dateparse import parse_datetime

from provider_data.models import Provider, SemanticStatus
from provider_data.services.goal_quota import (
    GOAL_DAILY_LIMIT,
    GoalQuotaCoordinator,
    GoalQuotaDuplicate,
)


class Command(BaseCommand):
    help = "Import an existing sanitized GOAL research request ledger into shared quota accounting."

    def add_arguments(self, parser):
        parser.add_argument("ledger", type=Path)
        parser.add_argument("--date", required=True, help="Expected UTC date (YYYY-MM-DD).")
        parser.add_argument("--expected-count", type=int, default=1000)
        parser.add_argument("--commit", action="store_true")

    def handle(self, *args, **options):
        path = options["ledger"]
        expected_date = options["date"]
        expected_count = options["expected_count"]
        if not path.is_file():
            raise CommandError(f"ledger not found: {path}")
        records = []
        for line_no, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
            if not line.strip():
                continue
            try:
                record = json.loads(line)
                fetched_at = parse_datetime(str(record["fetched_at"]))
            except (KeyError, TypeError, ValueError, json.JSONDecodeError) as exc:
                raise CommandError(f"invalid ledger row {line_no}") from exc
            if (
                fetched_at is None
                or timezone.is_naive(fetched_at)
                or fetched_at.astimezone(dt_timezone.utc).date().isoformat()
                != expected_date
            ):
                raise CommandError(f"ledger row {line_no} is outside UTC date {expected_date}")
            if record.get("provider") != "goal_api":
                raise CommandError(f"ledger row {line_no} is not goal_api")
            records.append((record, fetched_at))
        if len(records) != expected_count:
            raise CommandError(
                f"ledger count mismatch: expected {expected_count}, found {len(records)}"
            )
        if len(records) > GOAL_DAILY_LIMIT:
            raise CommandError("ledger exceeds confirmed GOAL daily limit")
        self.stdout.write(f"validated {len(records)} GOAL attempts for {expected_date}")
        if not options["commit"]:
            self.stdout.write("DRY RUN")
            return

        try:
            provider = Provider.objects.get(slug="goal_api", is_enabled=True)
        except Provider.DoesNotExist as exc:
            raise CommandError("goal_api provider is not registered/enabled") from exc
        quota = GoalQuotaCoordinator(provider)
        imported = duplicates = 0
        with transaction.atomic():
            for record, fetched_at in records:
                try:
                    receipt = quota.reserve(
                        record["endpoint"],
                        params=record.get("params") or {},
                        source="daily_source_campaign_2026_10_09_import",
                        metadata={
                            "historical_ledger_import": True,
                            "raw_path": record.get("raw_path", ""),
                            "content_sha256": record.get("content_sha256", ""),
                            "external_match_id": record.get("external_match_id", ""),
                            "external_tournament_id": record.get(
                                "external_tournament_id", "",
                            ),
                        },
                        now=fetched_at,
                        is_critical=True,
                        require_complete_ledger=False,
                    )
                except GoalQuotaDuplicate:
                    duplicates += 1
                    continue
                status = int(record.get("http_status") or 0)
                semantic = (
                    SemanticStatus.RATE_LIMITED
                    if status == 429
                    else (
                        SemanticStatus.SUCCESS
                        if 200 <= status < 300
                        else SemanticStatus.ERROR
                    )
                )
                quota.manager.record_response(
                    receipt.reservation,
                    http_status=status or None,
                    semantic_status=semantic,
                    response_size_bytes=record.get("payload_size_bytes"),
                    response_headers=record.get("response_headers") or {},
                    now=fetched_at,
                )
                imported += 1
        self.stdout.write(self.style.SUCCESS(
            f"imported={imported} duplicates={duplicates} date={expected_date}"
        ))
