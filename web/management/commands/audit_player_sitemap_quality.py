"""Conservative, resumable shadow audit of the LIVE page composition.

Read-only SQL; no provider HTTP; writes only /var/lib/.../quality-shadow-run-*.json.
Does NOT update a published sitemap, database, or the page view.
"""
from __future__ import annotations

import hashlib
import json
import os
import tempfile
import time
from bisect import bisect_left, bisect_right
from pathlib import Path

from django.core.management.base import BaseCommand, CommandError
from django.db import connection, transaction

from web.services.native_player_sections import player_profile
from web.services.player_sitemap_quality import classify_rendered_profile, summarize
from web.services.sitemap_players_snapshot import SNAPSHOT_PATH, read_player_ids_snapshot


DEFAULT_DIRECTORY = Path("/var/lib/magicscore/sitemap/quality-shadow-runs")


def _atomic_write_json(path, document):
    path.parent.mkdir(mode=0o750, parents=True, exist_ok=True)
    fd, temp = tempfile.mkstemp(prefix=".quality-", suffix=".tmp", dir=path.parent)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as stream:
            json.dump(document, stream, ensure_ascii=False, indent=2, sort_keys=True)
            stream.write("\n")
            stream.flush()
            os.fsync(stream.fileno())
        os.chmod(temp, 0o640)
        os.replace(temp, path)
    finally:
        if os.path.exists(temp):
            os.unlink(temp)


def _baseline_fingerprint(ids):
    digester = hashlib.sha256()
    for value in ids:
        digester.update(str(value).encode("ascii"))
        digester.update(b"\n")
    return digester.hexdigest()


class Command(BaseCommand):
    help = "Classify a bounded batch of already-published player URLs, shadow only."

    def add_arguments(self, parser):
        parser.add_argument("--ids", default="",\n                            help="Comma-separated exact published native IDs (max 64)")\n        parser.add_argument("--after-id", type=int, default=0,
                            help="Exclusive numeric native ID cursor (default: 0)")
        parser.add_argument("--limit", type=int, default=16,
                            help="At most 64 profiles per invocation")
        parser.add_argument("--max-seconds", type=float, default=20,
                            help="Stop between profiles after this wall-clock budget")
        parser.add_argument("--pause-ms", type=int, default=80,
                            help="Sleep between profiles to protect the VPS")
        parser.add_argument("--output-dir", default=str(DEFAULT_DIRECTORY))

    def handle(self, *args, **options):
        limit = options["limit"]
        after = options["after_id"]
        pause = options["pause_ms"]
        budget = options["max_seconds"]
        if not 1 <= limit <= 64 or after < 0 or not 0 <= pause <= 1000 or not 1 <= budget <= 120:
            raise CommandError("Limits: limit 1..64, after-id >=0, pause-ms 0..1000, max-seconds 1..120")
        if connection.vendor != "postgresql":
            raise CommandError("Requires the deployed PostgreSQL product database")
        ids = read_player_ids_snapshot()
        if not ids:
            raise CommandError("Published player snapshot missing; refusing full product table scan")
        destination = Path(options["output_dir"]).resolve()
        if destination == SNAPSHOT_PATH.resolve() or SNAPSHOT_PATH.resolve() in destination.parents:
            raise CommandError("Shadow output must never overwrite or contain published snapshot")

        explicit = options["ids"].strip()
        if explicit:
            if after:
                raise CommandError("--ids cannot be combined with --after-id")
            try:
                selected = [int(value.strip()) for value in explicit.split(",")]
            except (TypeError, ValueError) as exc:
                raise CommandError("--ids must contain positive integers") from exc
            if not 1 <= len(selected) <= 64 or len(selected) != len(set(selected)):
                raise CommandError("--ids must contain 1..64 unique native IDs")
            batch = sorted(selected)
            for pid in batch:
                position = bisect_left(ids, pid)
                if pid <= 0 or position >= len(ids) or ids[position] != pid:
                    raise CommandError(f"ID {pid} is not present in published snapshot")
            start = None
        else:
            start = bisect_right(ids, after)
            batch = ids[start:start + limit]
        if not batch:
            self.stdout.write(json.dumps({"mode": "SHADOW_ONLY", "complete": True,
                                          "public_total": len(ids), "next_after_id": after}))
            return

        start_clock = time.monotonic()
        rows = []
        try:
            with transaction.atomic():
                with connection.cursor() as cursor:
                    cursor.execute("SET TRANSACTION READ ONLY")
                    cursor.execute("SET LOCAL statement_timeout = '3000ms'")
                for pid in batch:
                    if rows and time.monotonic() - start_clock >= budget:
                        break
                    # Existing page renderer merges stored profiles, seasons,
                    # membership, transfers, and offline Wikidata evidence.
                    context = player_profile(pid)
                    row = classify_rendered_profile(context)
                    rows.append({"id": pid, **row})
                    if pause:
                        time.sleep(pause / 1000)
        except Exception as exc:
            raise CommandError(f"Shadow batch aborted, no output published: {type(exc).__name__}: {exc}") from exc

        fingerprint = _baseline_fingerprint(ids)
        first_id, last_id = rows[0]["id"], rows[-1]["id"]
        run = {
            "version": 1, "mode": "SHADOW_ONLY", "source": "rendered_player_profile",
            "published_sitemap_modified": False, "provider_http": 0, "db_writes": 0,
            "public_snapshot_sha256": fingerprint, "public_total": len(ids),
            "selection_mode": "exact_ids" if explicit else "cursor",\n            "after_id": after, "first_id": first_id, "last_id": last_id,
            "processed": len(rows), "next_after_id": last_id,
            "completed_public_snapshot": (start is not None and start + len(rows) == len(ids)),
            "grades": summarize(rows), "rows": rows,
            "elapsed_seconds": round(time.monotonic() - start_clock, 3),
        }
        batch_hash = hashlib.sha256(",".join(str(i) for i in batch).encode("ascii")).hexdigest()[:8]
        target = destination / f"{fingerprint[:12]}-{first_id:09d}-{last_id:09d}-{batch_hash}.json"
        if target.exists():
            raise CommandError(f"Refusing to overwrite existing evidence: {target}")
        _atomic_write_json(target, run)
        self.stdout.write(json.dumps({key: value for key, value in run.items() if key != "rows"},
                                     ensure_ascii=False, sort_keys=True))
        self.stdout.write(f"SHADOW_REPORT={target}")
