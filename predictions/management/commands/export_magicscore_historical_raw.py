"""Bounded historical RAW export using existing idempotent Product Sync v5."""
from __future__ import annotations

import hashlib
import json
from datetime import timedelta
from pathlib import Path

from django.core.management.base import BaseCommand, CommandError
from django.db import connection, transaction
from django.utils import timezone

from football.models import Match, RawMatchData
from predictions.services.historical_raw_delivery import (
    MAX_MATCHES, MAX_SCAN, MAX_PACKET_BYTES, guard_packet,
    only_nonempty_response, take_prefix,
)
from predictions.services.product_sync import (
    _records, build_live_delta_payload, write_product_payload,
)


class Command(BaseCommand):
    help = "Read-only, API-free historical Match Center RAW queue export."

    def add_arguments(self, parser):
        parser.add_argument("--lane", required=True, choices=("recent", "archive"))
        parser.add_argument("--after-id", type=int, required=True)
        parser.add_argument("--limit", type=int, default=12)
        parser.add_argument("--output", required=True)
        parser.add_argument("--meta", required=True)

    def handle(self, *args, **options):
        lane, after, limit = options["lane"], options["after_id"], options["limit"]
        if type(after) is not int or after < 0 or not 1 <= limit <= MAX_MATCHES:
            raise CommandError("Invalid cursor or limit")
        out, meta_file = Path(options["output"]), Path(options["meta"])
        if out.exists() or meta_file.exists():
            raise CommandError("Refusing to overwrite queue output")
        if out.suffix != ".gz":
            raise CommandError("Output must be .gz")
        now = timezone.now()
        cutoff = now - timedelta(hours=72)
        with transaction.atomic():
            if connection.vendor == "postgresql":
                with connection.cursor() as c:
                    c.execute("SET TRANSACTION READ ONLY")
            query = RawMatchData.objects.filter(
                pk__gt=after, provider="api_football",
                data_type__in=("fixture", "event", "statistics", "lineups", "players"),
                match__status="finished", match__start_timestamp__lt=cutoff,
                data__response__0__isnull=False,
            )
            if lane == "recent":
                query = query.filter(match__start_timestamp__gte=now - timedelta(days=45))
            rows = list(query.order_by("pk").values_list("pk", "match_id")[:MAX_SCAN])
            ids, through, scanned = take_prefix(rows, after, limit)
            # If the selector encountered no eligible rows, the caller marks
            # end-of-pass; no database rows or VPS data are modified.
            if not ids:
                meta = {"version": 1, "lane": lane, "from": after, "through": after,
                        "ids": [], "raw_rows": 0, "packet_sha256": "", "eof": True}
            else:
                # If the compressed result breaches the cap, halve the number
                # of matches and RETREAT through to the selected prefix.
                packet = None
                while ids:
                    packet = build_live_delta_payload(
                        since=now, now=now, explicit_match_ids=ids,
                        max_matches=MAX_MATCHES,
                    )
                    players = _records(
                        "football.RawMatchData", RawMatchData,
                        RawMatchData.objects.filter(match_id__in=ids,
                                                    provider="api_football", data_type="players"),
                    )["rows"]
                    raw = packet["sections"]["football.RawMatchData"]["rows"]
                    raw.extend(players)
                    raw.sort(key=lambda r: r["id"])
                    packet["sections"]["football.RawMatchData"]["rows"] = only_nonempty_response(raw)
                    # Manual live delta is a transport envelope, not permission
                    # to mutate unrelated standings or LIVE clock state.
                    # Explicitly neutralize these volatile sections, even if
                    # another sync updated them during this export.
                    for label in ("football.TournamentStandings", "web.LiveClock"):
                        section = packet["sections"].get(label)
                        if not isinstance(section, dict) or not isinstance(section.get("rows"), list):
                            raise CommandError("Missing or malformed safety section: " + label)
                        section["rows"] = []
                    guard_packet(packet, ids)
                    write_product_payload(packet, out)
                    if out.stat().st_size <= MAX_PACKET_BYTES:
                        break
                    out.unlink()
                    if len(ids) == 1:
                        raise CommandError("One match exceeds the 8 MiB transfer limit")
                    ids = ids[:max(1, len(ids) // 2)]
                    _, through, scanned = take_prefix(rows, after, len(ids))
                source_match_ids = set(Match.objects.filter(
                    pk__in=ids, status="finished", start_timestamp__lt=cutoff,
                ).values_list("pk", flat=True))
                if source_match_ids != set(ids):
                    raise CommandError("Historical eligibility changed during export")
                meta = {"version": 1, "lane": lane, "from": after, "through": through,
                        "ids": ids,
                        "raw_rows": len(packet["sections"]["football.RawMatchData"]["rows"]),
                        "packet_sha256": hashlib.sha256(out.read_bytes()).hexdigest(),
                        "packet_bytes": out.stat().st_size, "eof": False}
        # Preserve the output on successful commit of READ ONLY transaction.
        meta_file.parent.mkdir(parents=True, exist_ok=True)
        meta_file.write_text(json.dumps(meta, sort_keys=True) + "\n", encoding="utf-8")
        self.stdout.write("HISTORY_EXPORT " + json.dumps(meta, sort_keys=True))
