"""Freeze new, still-future BTTS candidates and completed Kyiv daily policies."""

from collections import Counter
from datetime import datetime, timezone
from pathlib import Path
from time import perf_counter

from django.core.management.base import BaseCommand, CommandError

from predictions.models import ApiFootballOddsSnapshot
from predictions.services.model_arena.btts_m13_shadow import (
    CANDIDATES, DAYS, SELECTIONS, SETTLEMENTS, ROOT, append_jsonl, checked_candidates, extract_future_market,
    finalize_days, load_models, prospective_rows, read_jsonl,
)


class Command(BaseCommand):
    help = "Collect immutable prospective M13U BTTS scores; finalize completed local days."

    def add_arguments(self, parser):
        parser.add_argument("--root", default=str(ROOT))

    def handle(self, *args, **options):
        started=perf_counter(); now=datetime.now(timezone.utc)
        root=Path(options["root"]).expanduser().resolve()
        freeze,digest,m13,m2b=load_models(root)
        if now<=datetime.fromisoformat(freeze["frozen_at"]):
            raise CommandError("Scoring time must be after M13U freeze")
        for filename in (CANDIDATES,SETTLEMENTS,SELECTIONS,DAYS):
            (root/filename).touch(exist_ok=True)
        existing=read_jsonl(root/CANDIDATES)
        keys=checked_candidates(existing,digest,freeze["frozen_at"])
        snapshots=(ApiFootballOddsSnapshot.objects.select_related("match")
                   .filter(snapshot_label="T24", kickoff__gt=now).order_by("kickoff","match_id","id"))
        markets,reasons=extract_future_market(snapshots,now)
        new,history_n,feature_n=prospective_rows(markets,keys,freeze,digest,m13,m2b,now)
        append_jsonl(root/CANDIDATES,new)
        all_rows=existing+new
        checked_candidates(all_rows,digest,freeze["frozen_at"])
        live,added,days,selections=finalize_days(root,all_rows,freeze,digest,now)
        bands=Counter(r["band"] for r in new); outcomes=Counter(r["outcome"] for r in all_rows)
        self.stdout.write("MAGICSCORE M13U BTTS PROSPECTIVE COLLECTOR")
        self.stdout.write(f"Freeze {freeze['frozen_at']} {digest}")
        self.stdout.write(f"Future snapshots scanned {reasons.get('snapshots_scanned',0)}; complete BTTS markets {len(markets)}")
        self.stdout.write(f"New PRIMARY {bands['PRIMARY_140_250']}; SHADOW {bands['SHADOW_250_300']}; already frozen {len(keys)}")
        self.stdout.write(f"All candidates YES {outcomes['YES']} NO {outcomes['NO']}")
        self.stdout.write(f"Finished history {history_n}; future target features {feature_n}; M13U scored rows {len(new)}")
        self.stdout.write(f"Scan reasons {dict(reasons)}")
        self.stdout.write(f"Live {live['local_date']} PRIMARY matches {live['primary_matches']} policies {live['policy_counts']}")
        self.stdout.write(f"Finalized new days {added}; total days {len(days)} selection rows {len(selections)}")
        self.stdout.write(f"Runtime {perf_counter()-started:.2f}s")
