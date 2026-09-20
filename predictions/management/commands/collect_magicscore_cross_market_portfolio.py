"""Observe future frozen M10R/M13U candidates and finalize completed Kyiv days."""

from collections import Counter
from datetime import datetime, timezone
from pathlib import Path
from time import perf_counter

from django.core.management.base import BaseCommand, CommandError

from predictions.services.model_arena.cross_market_portfolio import (
    CANDIDATES, DAYS, LIVE, M10_ROOT, M12_ROOT, M13_ROOT, CANDIDATE_ROOT,
    ROOT, SELECTIONS, check_observed, finalize, load_freeze, observe, read_jsonl, source_rows,
)


class Command(BaseCommand):
    help="Collect cheap, score-free prospective 1X2 + BTTS portfolio shadow."

    def add_arguments(self,parser):
        parser.add_argument("--root",default=str(ROOT))

    def handle(self,*args,**options):
        started=perf_counter(); now=datetime.now(timezone.utc)
        root=Path(options["root"]).expanduser().resolve()
        freeze,digest,sources=load_freeze(root)
        if now<=datetime.fromisoformat(freeze["created_at"]):
            raise CommandError("Portfolio collector ran before freeze")
        for filename in (CANDIDATES,SELECTIONS,DAYS):
            (root/filename).touch(exist_ok=True)
        existing=read_jsonl(root/CANDIDATES); check_observed(existing,freeze,digest)
        m10=read_jsonl(M10_ROOT/"prospective_shadow.jsonl")
        m13=read_jsonl(M13_ROOT/"prospective_candidates.jsonl")
        numbers={0:"H",1:"D",2:"A"}
        settled={('1X2',int(r['match_id']),numbers[int(r['outcome'])])
                 for r in read_jsonl(CANDIDATE_ROOT/"settlements.jsonl")}
        settled.update({('BTTS',int(r['match_id']),r['outcome'])
                        for r in read_jsonl(M13_ROOT/"prospective_settlements.jsonl")})
        eligible,reasons=source_rows(m10,m13,sources,freeze,now,settled)
        all_rows,new=observe(root,existing,eligible,freeze,digest,now)
        live,new_days,days,selections=finalize(root,all_rows,freeze,digest,now)
        counts=Counter(r["market"] for r in new)
        self.stdout.write("MAGICSCORE CROSS-MARKET DAILY PORTFOLIO COLLECTOR")
        self.stdout.write(f"Freeze {freeze['created_at']} ({digest})")
        self.stdout.write(f"Source rows M10R={len(m10)} M13U={len(m13)}; future eligible source rows={len(eligible)}")
        self.stdout.write(f"New observed 1X2={counts['1X2']} BTTS={counts['BTTS']}; total observed={len(all_rows)}; reasons={reasons}")
        self.stdout.write(f"LIVE {live['local_date']}: 1X2={live['eligible_1x2_matches']} BTTS={live['eligible_btts_matches']} overlap={live['overlap_matches']} union={live['union_matches']}")
        self.stdout.write("Live policies: "+" ".join(f"{p}={live['policy_counts'][p]}" for p in live["policy_counts"]))
        self.stdout.write(f"New finalized days={new_days}; total days={len(days)} selection rows={len(selections)}")
        self.stdout.write(f"Runtime {perf_counter()-started:.2f}s")
