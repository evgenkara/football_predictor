"""Settle only finished frozen M13U BTTS observations."""

from datetime import datetime, timezone
from pathlib import Path

from django.core.management.base import BaseCommand

from football.models import Match
from predictions.services.model_arena.btts_m13_shadow import (
    CANDIDATES, ROOT, SETTLEMENTS, append_jsonl, checked_candidates,
    load_freeze, read_jsonl, settle_rows,
)


class Command(BaseCommand):
    help = "Append immutable YES/NO settlements to the M13U shadow ledger."

    def add_arguments(self, parser):
        parser.add_argument("--root", default=str(ROOT))

    def handle(self, *args, **options):
        root=Path(options["root"]).expanduser().resolve(); now=datetime.now(timezone.utc)
        freeze,digest=load_freeze(root)
        candidates=read_jsonl(root/CANDIDATES); checked_candidates(candidates,digest,freeze["frozen_at"])
        settlements=read_jsonl(root/SETTLEMENTS)
        matches={m.id:m for m in Match.objects.filter(id__in={r["match_id"] for r in candidates},
            status="finished",home_score__isnull=False,away_score__isnull=False).only(
                "id","start_timestamp","home_score","away_score")}
        new,reasons=settle_rows(candidates,settlements,matches,now,digest)
        append_jsonl(root/SETTLEMENTS,new)
        self.stdout.write("MAGICSCORE M13U BTTS SETTLEMENT")
        self.stdout.write(f"Candidates {len(candidates)}; new settlements {len(new)}; settled total {len(settlements)+len(new)}")
        self.stdout.write(f"Pending/reasons {reasons}")
