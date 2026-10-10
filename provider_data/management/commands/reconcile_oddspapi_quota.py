from __future__ import annotations

import hashlib
from datetime import date as date_type, datetime, time, timezone as dt_timezone
from pathlib import Path

from django.core.management.base import BaseCommand, CommandError
from django.db import transaction

from provider_data.models import CollectionLane, Provider, SemanticStatus
from provider_data.services.oddspapi_quota import (
    ODDSPAPI_DAILY_LIMIT,
    OddsPapiQuotaCoordinator,
    confirm_oddspapi_window,
)


def request_artifacts(root: Path, day: date_type) -> list[Path]:
    start = datetime.combine(day, time.min, tzinfo=dt_timezone.utc).timestamp()
    end = datetime.combine(day, time.max, tzinfo=dt_timezone.utc).timestamp()
    result = []
    for path in root.glob("**/*"):
        if not path.is_file() or not (start <= path.stat().st_mtime <= end):
            continue
        if path.name == "fixture_board.json" or (
            path.name.startswith("batch_") and path.suffix == ".json"
        ) or "missing_fixture_probe" in path.parts:
            result.append(path)
    return sorted(result)


class Command(BaseCommand):
    help = "Import legacy OddsPapi spend and confirm remaining/reset without HTTP."

    def add_arguments(self, parser):
        parser.add_argument("legacy_root", type=Path)
        parser.add_argument("--date", required=True, type=date_type.fromisoformat)
        parser.add_argument("--expected-count", required=True, type=int)
        parser.add_argument("--confirmed-remaining", required=True, type=int)
        parser.add_argument("--confirmed-reset", required=True)
        parser.add_argument("--evidence", required=True)
        parser.add_argument("--commit", action="store_true")

    def handle(self, *args, **options):
        day = options["date"]
        paths = request_artifacts(options["legacy_root"].resolve(), day)
        if len(paths) != options["expected_count"]:
            raise CommandError(
                f"legacy artifact count mismatch: expected={options['expected_count']} found={len(paths)}"
            )
        reset = datetime.fromisoformat(options["confirmed_reset"].replace("Z", "+00:00"))
        if reset.tzinfo is None:
            raise CommandError("--confirmed-reset must be timezone-aware")
        if not 0 <= options["confirmed_remaining"] <= ODDSPAPI_DAILY_LIMIT:
            raise CommandError("--confirmed-remaining must be in 0..250")
        self.stdout.write(
            f"date={day} legacy_requests={len(paths)} remaining={options['confirmed_remaining']} reset={reset.isoformat()}"
        )
        if not options["commit"]:
            self.stdout.write("dry-run: add --commit after reviewing provider dashboard evidence")
            return
        provider = Provider.objects.get(slug="oddspapi", is_enabled=True)
        coordinator = OddsPapiQuotaCoordinator(provider)
        now = datetime.combine(day, time(hour=12), tzinfo=dt_timezone.utc)
        with transaction.atomic():
            for path in paths:
                relative = str(path.relative_to(options["legacy_root"].resolve()))
                identity = hashlib.sha256(relative.encode("utf-8")).hexdigest()
                result = coordinator.manager.reserve(
                    coordinator.endpoint(), lane=CollectionLane.HISTORICAL,
                    idempotency_key=f"oddspapi:{day}:legacy:{identity}",
                    metadata={"collector": "legacy_artifact_import", "artifact": relative},
                    now=now,
                )
                if result.created:
                    coordinator.manager.record_response(
                        result.reservation, http_status=200,
                        semantic_status=SemanticStatus.SUCCESS,
                        response_size_bytes=path.stat().st_size, response_headers={}, now=now,
                    )
            policy = coordinator._policy()
            window = confirm_oddspapi_window(
                policy, now=now,
                confirmed_remaining=options["confirmed_remaining"],
                confirmed_reset=reset,
                evidence=options["evidence"],
            )
        self.stdout.write(self.style.SUCCESS(
            f"reconciled used={window.used_units} remaining={window.observed_remaining}; staging may inspect quota"
        ))
