"""Record genuinely prospective PRO corner/yellow forecasts on existing data only.

Example: python manage.py record_pro_set_pieces --max-hours-ahead 48 --apply
No provider HTTP, DB writes, fixture results, odds, or schema migrations.
One immutable file per canonical match ID + kickoff + model version.
"""
from __future__ import annotations

from datetime import timedelta, timezone as dt_timezone
import json
import os
from pathlib import Path
import tempfile

from django.core.management.base import BaseCommand, CommandError
from django.utils import timezone

from football.models import Match
from predictions.services.pro_set_piece_counts import MODEL_VERSION
from web.services.pro_set_piece_preview import set_piece_preview

UPCOMING = ("NS", "TBD", "SCHEDULED", "not_started", "scheduled", "upcoming")


def _filename(match):
    stamp = match.start_timestamp.astimezone(dt_timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    return f"match-{match.pk}-kickoff-{stamp}-{MODEL_VERSION}.json"


def _persist_immutable(path: Path, data: dict) -> bool:
    """Atomic, exclusive final path publication (never overwrite older predictions)."""
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = None
    try:
        with tempfile.NamedTemporaryFile(
            mode="w", encoding="utf-8", dir=str(path.parent),
            prefix=".prospective-", suffix=".tmp", delete=False,
        ) as handle:
            tmp = Path(handle.name)
            json.dump(data, handle, ensure_ascii=False, sort_keys=True, indent=2)
            handle.write("\n")
            handle.flush()
            os.fsync(handle.fileno())
        try:
            os.link(tmp, path)
        except FileExistsError:
            return False
        return True
    finally:
        if tmp is not None:
            tmp.unlink(missing_ok=True)


class Command(BaseCommand):
    help = "Write immutable *genuinely before-kickoff* corner/card shadow forecasts."

    def add_arguments(self, parser):
        parser.add_argument("--output-dir", default="artifacts/pro_set_piece_prospective_v1")
        parser.add_argument("--max-hours-ahead", type=float, default=48)
        parser.add_argument("--min-hours-ahead", type=float, default=1)
        parser.add_argument("--limit", type=int, default=100)
        parser.add_argument("--apply", action="store_true",
                            help="Without this flag preview only; no file writes.")

    def handle(self, *args, **opts):
        horizon = opts["max_hours_ahead"]
        min_hours = opts["min_hours_ahead"]
        if not (1 <= horizon <= 168 and 0.25 <= min_hours < horizon):
            raise CommandError("Invalid hour bounds")
        if not 1 <= opts["limit"] <= 500:
            raise CommandError("Invalid bounded limit")
        destination = Path(opts["output_dir"]).expanduser().resolve()
        as_of = timezone.now()
        matches = list(
            Match.objects.filter(
                status__in=UPCOMING,
                start_timestamp__gte=as_of + timedelta(hours=min_hours),
                start_timestamp__lt=as_of + timedelta(hours=horizon),
            ).order_by("start_timestamp", "pk")
            .only("id", "start_timestamp", "tournament_id",
                  "home_team_id", "away_team_id")[:opts["limit"]]
        )
        counts = {"scanned": len(matches), "already": 0, "insufficient": 0,
                  "ready": 0, "written": 0}
        for match in matches:
            final = destination / _filename(match)
            if final.exists():
                counts["already"] += 1
                continue
            candidate = set_piece_preview(match, as_of=as_of)
            if candidate is None or not (candidate["corners"] or candidate["yellow_cards"]):
                counts["insufficient"] += 1
                continue
            counts["ready"] += 1
            if not opts["apply"]:
                continue
            payload = {
                "schema_version": 1,
                "model_version": MODEL_VERSION,
                "match_id": match.pk,
                "home_team_id": match.home_team_id,
                "away_team_id": match.away_team_id,
                "tournament_id": match.tournament_id,
                "kickoff": match.start_timestamp.isoformat(),
                "generated_at": as_of.isoformat(),
                "data_cutoff": candidate["history_cutoff"].isoformat(),
                "status": "SHADOW_NOT_QUALIFIED",
                "auto_publish": False,
                "predictions": {
                    metric: candidate[metric]
                    for metric in ("corners", "yellow_cards")
                },
            }
            if _persist_immutable(final, payload):
                counts["written"] += 1
            else:
                counts["already"] += 1
        self.stdout.write(json.dumps({
            **counts, "as_of": as_of.isoformat(),
            "mode": "APPLY_IMMUTABLE" if opts["apply"] else "READ_ONLY_PREVIEW",
            "output_dir": str(destination),
            "provider_http": 0, "db_writes": 0,
        }, ensure_ascii=False, sort_keys=True))
