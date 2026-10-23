"""Restore published player career facts from existing API-Football RAW receipts.

No provider HTTP. Uses the established source-native projection and Product Sync
cursor; never modifies canonical matches, existing receipts or quota ledgers.
Saved /players/teams and /players/seasons responses also recover the *queued*
season requests for the exact native player ID. The ordinary archive worker
will execute those tasks only when its existing quota guard permits.
"""
from types import SimpleNamespace
from pathlib import Path

from provider_data.management.commands.reindex_fixture_archive_details import (
    _read_checkpoint, _write_checkpoint,
)

from django.core.management.base import BaseCommand, CommandError
from django.db import transaction
from django.db.models import Exists, Max, OuterRef, Q

from provider_data.archive_models import (
    ProviderArchiveEntityObservation, ProviderArchiveReceipt,
)
from provider_data.archive_plan import expand
from provider_data.archive_projection import project_archive_entities


# The normal projector already handles these endpoints. Reuse it verbatim
# rather than attempting new identity resolution or inventing statistics.
PROJECTABLE = (
    "/players", "/players/profiles",
    "/players/topscorers", "/players/topassists",
    "/players/topyellowcards", "/players/topredcards",
    "/players/teams", "/transfers", "/injuries",
    "/sidelined", "/trophies",
)
DISCOVERY = ("/players/teams", "/players/seasons")
KINDS = (
    "player", "player_team_history", "transfer_history",
    "injury", "sidelined", "player_trophies",
)


class Command(BaseCommand):
    help = "Recover complete player career facts from saved API-Football RAW; HTTP=0."

    def add_arguments(self, parser):
        parser.add_argument("--apply", action="store_true")
        parser.add_argument("--after-id", type=int, default=0)
        parser.add_argument("--max-receipts", type=int, default=0,
                            help="0 = entire eligible backlog at startup")
        parser.add_argument("--checkpoint-file", default=None,
                            help="Durable resume cursor after successful batch")
        parser.add_argument("--skip-discovery", action="store_true",
                            help="Offline M2: index only saved facts; do not enqueue new API tasks")

    def handle(self, *args, **options):
        after = options["after_id"]
        maximum = options["max_receipts"]
        if after < 0 or maximum < 0:
            raise CommandError("Archive cursor and limit must be nonnegative")
        checkpoint = None
        if options["checkpoint_file"] is not None:
            checkpoint = Path(options["checkpoint_file"])
            if not checkpoint.is_absolute():
                raise CommandError("Archive checkpoint must be absolute")
            after = max(after, _read_checkpoint(checkpoint))

        permitted_endpoints = (
            PROJECTABLE if options["skip_discovery"]
            else (*PROJECTABLE, "/players/seasons")
        )
        base = ProviderArchiveReceipt.objects.filter(
            provider__slug="api_football",
            endpoint__in=permitted_endpoints,
            http_status__gte=200, http_status__lt=300,
            payload_json_valid=True,
        )
        high = base.aggregate(high=Max("pk"))["high"] or 0

        already_indexed = ProviderArchiveEntityObservation.objects.filter(
            receipt_id=OuterRef("pk"), entity_type__in=KINDS,
        )
        # When requested, avoid scheduling future paid tasks. Discovery
        # receipts themselves are not projection candidates, except for
        # /players/teams, whose saved history is a useful typed fact.
        replay_discovery = (
            () if options["skip_discovery"] else DISCOVERY
        )
        remaining = (base.filter(pk__gt=after, pk__lte=high)
                     .annotate(indexed=Exists(already_indexed))
                     .filter(Q(indexed=False) | Q(endpoint__in=replay_discovery))
                     .order_by("pk"))

        if not options["apply"]:
            count = remaining.count()
            self.stdout.write(
                f"PLAYER CAREER RAW: eligible={count} after_id={after} "
                f"high_watermark={high} HTTP=0 DB_WRITES=0 "
                "(pass --apply to recover)"
            )
            return

        receipts = remaining[:maximum] if maximum else remaining
        processed = candidates = scheduled = 0
        cursor = after

        for receipt in receipts.select_related("provider", "task").iterator(
            chunk_size=32,
        ):
            try:
                payload = receipt.json()
            except (ValueError, UnicodeError, OSError, EOFError) as exc:
                raise CommandError(
                    f"Unreadable saved RAW receipt={receipt.pk}: "
                    f"{type(exc).__name__}; resume after last printed cursor"
                ) from exc

            with transaction.atomic():
                if receipt.endpoint in PROJECTABLE:
                    candidates += project_archive_entities(receipt, payload)
                if receipt.endpoint in DISCOVERY and not options["skip_discovery"]:
                    # Use the recorded request, not IDs guessed from player
                    # names or potentially modified task metadata.
                    source = SimpleNamespace(
                        endpoint=receipt.endpoint,
                        params=receipt.params,
                        priority=receipt.task.priority,
                        resource_kind=receipt.task.resource_kind,
                        source_since=receipt.source_date_from,
                    )
                    scheduled += expand(receipt.provider, source, payload)
            cursor = receipt.pk
            processed += 1
            if processed % 500 == 0:
                self.stdout.write(
                    f"PLAYER CAREER RAW progress={processed} cursor={cursor} "
                    f"projected_candidates={candidates} queued_seasons={scheduled}"
                )

        # Never acknowledge a failed/aborted batch. Already projected
        # observations are idempotent and will be checked again upon retry.
        if checkpoint is not None and cursor > after:
            _write_checkpoint(checkpoint, cursor)

        self.stdout.write(self.style.SUCCESS(
            f"PLAYER CAREER RAW: processed={processed} "
            f"projected_candidates={candidates} "
            f"new_season_tasks={scheduled} cursor={cursor} "
            f"high_watermark={high} HTTP=0"
        ))
