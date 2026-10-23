"""Offline rebuild of API-Football fixture detail projections from saved RAW.

The archive already contains immutable gzip responses. Earlier versions only
indexed /fixtures (listing) rows, not /fixtures/{events,statistics,lineups,players}
responses whose fixture ID lives in receipt.params.

This command does NOT call providers or change any canonical football data.
"""
from django.core.management.base import BaseCommand, CommandError
from pathlib import Path
import json
import os
import tempfile
from django.db.models import Exists, Max, OuterRef

from provider_data.archive_models import (
    ProviderArchiveEntityObservation, ProviderArchiveReceipt,
)
from provider_data.archive_projection import (
    API_FIXTURE_DETAIL_KINDS, project_archive_entities,
)


def _read_checkpoint(path):
    if path.is_symlink():
        raise CommandError("Archive checkpoint must not be a symlink")
    if not path.exists():
        return 0
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise CommandError("Invalid archive checkpoint") from exc
    if (not isinstance(data, dict) or data.get("version") != 1
            or type(data.get("after_id")) is not int
            or data["after_id"] < 0):
        raise CommandError("Invalid archive checkpoint cursor")
    return data["after_id"]


def _write_checkpoint(path, cursor):
    if path.is_symlink():
        raise CommandError("Archive checkpoint must not be a symlink")
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    fd, name = tempfile.mkstemp(prefix=path.name + ".", dir=path.parent)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as stream:
            json.dump({"version": 1, "after_id": cursor}, stream)
            stream.write("\n")
            stream.flush()
            os.fsync(stream.fileno())
        os.chmod(name, 0o600)
        os.replace(name, path)
    finally:
        if os.path.exists(name):
            os.unlink(name)


class Command(BaseCommand):
    help = "Offline, idempotent fixture details archive reindex; HTTP=0."

    def add_arguments(self, parser):
        parser.add_argument("--apply", action="store_true")
        parser.add_argument("--after-id", type=int, default=0)
        parser.add_argument("--max-receipts", type=int, default=0,
                            help="0 = all saved eligible receipts up to startup high watermark")
        parser.add_argument("--checkpoint-file", default=None,
                            help="Durable archive receipt cursor, advanced only on successful apply")

    def handle(self, *args, **opts):
        after = opts["after_id"]
        maximum = opts["max_receipts"]
        if after < 0 or maximum < 0:
            raise CommandError("Invalid archive cursor/limit")
        checkpoint = None
        if opts["checkpoint_file"] is not None:
            checkpoint = Path(opts["checkpoint_file"])
            if not checkpoint.is_absolute():
                raise CommandError("Archive checkpoint must be an absolute path")
            after = max(after, _read_checkpoint(checkpoint))

        query = ProviderArchiveReceipt.objects.filter(
            provider__slug="api_football",
            endpoint__in=API_FIXTURE_DETAIL_KINDS,
            http_status__gte=200, http_status__lt=300,
            payload_json_valid=True,
        )
        upper = query.aggregate(high=Max("pk"))["high"] or 0
        pending = query.filter(pk__gt=after, pk__lte=upper).annotate(
            indexed=Exists(
                ProviderArchiveEntityObservation.objects.filter(
                    receipt_id=OuterRef("pk"), source_pointer="/response",
                    entity_type__in=tuple(API_FIXTURE_DETAIL_KINDS.values()),
                )
            )
        ).filter(indexed=False)

        if not opts["apply"]:
            self.stdout.write(
                f"DRY RUN: eligible_missing={pending.count()} "
                f"after_id={after} high_watermark={upper} "
                "HTTP=0 DB_WRITES=0; pass --apply to reindex."
            )
            return

        processed = projected = invalid = 0
        cursor = after
        while True:
            batch = list(
                pending.filter(pk__gt=cursor)
                .order_by("pk")[:min(100, maximum - processed) if maximum else 100]
            )
            if not batch:
                break
            for receipt in batch:
                cursor = receipt.pk
                processed += 1
                try:
                    payload = receipt.json()
                except (ValueError, UnicodeError, OSError) as exc:
                    # Do not silently claim that an unreadable original
                    # has been delivered; leave the receipt for repair.
                    raise CommandError(
                        f"RAW decode failure receipt={receipt.pk}: {type(exc).__name__}"
                    ) from exc
                projected += project_archive_entities(receipt, payload)
                if not isinstance(payload, dict) or not payload.get("response"):
                    invalid += 1
            if processed % 5000 == 0:
                self.stdout.write(f"REINDEX progress={processed} cursor={cursor} projected={projected}")
            if maximum and processed >= maximum:
                break

        # Only a completed bounded batch may advance this cursor. Any
        # timeout/error before this point leaves the last durable cursor
        # unchanged; partially inserted observations are idempotent.
        if checkpoint is not None and cursor > after:
            _write_checkpoint(checkpoint, cursor)

        self.stdout.write(self.style.SUCCESS(
            f"ARCHIVE DETAILS REINDEX: processed={processed} "
            f"projected={projected} empty_or_malformed={invalid} "
            f"cursor={cursor} high_watermark={upper} HTTP=0"
        ))
