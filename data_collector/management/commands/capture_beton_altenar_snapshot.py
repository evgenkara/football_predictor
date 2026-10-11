"""Capture one immutable BETON/Altenar research snapshot."""

from __future__ import annotations

from datetime import date, datetime, timedelta, timezone
from pathlib import Path

from django.conf import settings
from django.core.management.base import BaseCommand, CommandError

from data_collector.beton_altenar.client import (
    BetonAccessStopped,
    BetonAltenarClient,
    BetonClientError,
)
from data_collector.beton_altenar.provider import BetonAltenarOddsProvider
from data_collector.beton_altenar.snapshot_store import BetonSnapshotStore
from data_collector.beton_altenar.api_context import build_snapshot_api_context


CANONICAL_CULTURE = "en-GB"
DEFAULT_HISTORY_ROOT = Path("cache/beton_altenar/history")


def parse_date(value: str) -> date:
    try:
        return date.fromisoformat(value)
    except ValueError as exc:
        raise CommandError(
            f"Invalid --date value: {value}; expected YYYY-MM-DD"
        ) from exc


class Command(BaseCommand):
    help = (
        "Capture exactly one immutable BETON/Altenar research snapshot. "
        "Live HTTP requires --live-http explicitly."
    )

    def add_arguments(self, parser):
        parser.add_argument(
            "--live-http",
            action="store_true",
            help="Explicitly permit exactly one anonymous BETON HTTP request",
        )

        scope = parser.add_mutually_exclusive_group(required=True)
        scope.add_argument(
            "--today",
            action="store_true",
            help="Capture today's prematch coupon",
        )
        scope.add_argument(
            "--tomorrow",
            action="store_true",
            help="Capture tomorrow's prematch coupon",
        )
        scope.add_argument(
            "--date",
            type=parse_date,
            metavar="YYYY-MM-DD",
            help="Capture one explicit future local calendar date",
        )

        parser.add_argument(
            "--output-dir",
            default=str(DEFAULT_HISTORY_ROOT),
            help=(
                "Immutable snapshot history root "
                "(default: cache/beton_altenar/history)"
            ),
        )

    def handle(self, *args, **options):
        self.stdout.write("=" * 70)
        self.stdout.write("BETON ALTENAR ONE-SHOT SNAPSHOT")
        self.stdout.write("=" * 70)
        self.stdout.write(f"culture: {CANONICAL_CULTURE}")
        self.stdout.write(f"timezone: {settings.TIME_ZONE}")
        self.stdout.write("hard request budget: 1")
        self.stdout.write("HTTP cache: disabled")
        self.stdout.write("retries: 0")

        if not options["live_http"]:
            self.stdout.write(
                self.style.WARNING(
                    "Live HTTP is disabled. "
                    "No BETON request performed and no snapshot written."
                )
            )
            return

        client = BetonAltenarClient(
            request_budget=1,
            max_retries=0,
            emit=self.stdout.write,
        )
        provider = BetonAltenarOddsProvider(
            client,
            timezone_name=settings.TIME_ZONE,
            culture=CANONICAL_CULTURE,
        )

        now_local = datetime.now(provider.zone)

        if options["today"]:
            target_date = now_local.date()
            coupon_type = 1
            endpoint_type = "today"
            scope = "today"
            params = provider.coupon_params(coupon_type, target_date)

        elif options["tomorrow"]:
            target_date = now_local.date() + timedelta(days=1)
            coupon_type = 2
            endpoint_type = "tomorrow"
            scope = "tomorrow"
            params = provider.coupon_params(coupon_type, target_date)

        else:
            target_date = options["date"]
            endpoint_type = f"date:{target_date.isoformat()}"
            scope = endpoint_type
            params = provider.date_params(target_date)

        self.stdout.write(f"scope: {scope}")
        self.stdout.write(f"local_date: {target_date.isoformat()}")

        # Freeze database context before the one and only external request.  No
        # transaction is held while HTTP is in progress.
        manifest_captured_at = datetime.now(timezone.utc)
        api_context = build_snapshot_api_context(
            local_date=target_date,
            scope=scope,
            culture=CANONICAL_CULTURE,
            timezone_name=settings.TIME_ZONE,
            manifest_captured_at=manifest_captured_at,
        )

        try:
            fetched = client.get_json(
                provider.ENDPOINT,
                params,
                endpoint_type=endpoint_type,
                use_cache=False,
            )
        except BetonAccessStopped as exc:
            raise CommandError(str(exc)) from exc
        except BetonClientError as exc:
            raise CommandError(
                f"BETON capture stopped safely: {exc}"
            ) from exc

        if fetched.http_status != 200:
            raise CommandError(
                f"Unexpected successful fetch status: {fetched.http_status}"
            )

        captured_at = datetime.now(timezone.utc)

        store = BetonSnapshotStore(options["output_dir"])
        snapshot = store.store(
            fetched.payload,
            captured_at=captured_at,
            local_date=target_date,
            scope=scope,
            culture=CANONICAL_CULTURE,
            timezone_name=settings.TIME_ZONE,
            http_status=fetched.http_status,
            request_params=params,
            endpoint_type=endpoint_type,
            api_context=api_context,
        )

        events = len(fetched.payload.get("events") or [])
        markets = len(fetched.payload.get("markets") or [])
        odds = len(fetched.payload.get("odds") or [])

        self.stdout.write("")
        self.stdout.write(self.style.SUCCESS("SNAPSHOT SAVED"))
        self.stdout.write(f"requests performed: {client.request_count}")
        self.stdout.write(f"events: {events}")
        self.stdout.write(f"markets: {markets}")
        self.stdout.write(f"odds: {odds}")
        self.stdout.write(f"sha256: {snapshot.sha256}")
        self.stdout.write(f"payload: {snapshot.payload_path}")
        self.stdout.write(f"metadata: {snapshot.metadata_path}")
        self.stdout.write(f"api context: {snapshot.api_context_path}")
        self.stdout.write(f"api context sha256: {snapshot.api_context_sha256}")
