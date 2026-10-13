"""Export research-grade T24 score history for Model Arena; no HTTP/DB writes."""
import json
import os
from pathlib import Path

from django.core.management.base import BaseCommand, CommandError

from predictions.services.causal_multisource_training import (
    VERSION, build_training_rows,
)


class Command(BaseCommand):
    help = "Export cutoff-safe T24 historical outcome rows for offline Model Arena."

    def add_arguments(self, parser):
        parser.add_argument("--limit", type=int, default=1000)
        parser.add_argument("--output", default="")
        parser.add_argument("--horizon-hours", type=int, default=24)

    def handle(self, *args, **options):
        limit = options["limit"]
        horizon = options["horizon_hours"]
        if not 1 <= limit <= 5000 or not 1 <= horizon <= 168:
            raise CommandError("invalid limit or horizon")
        rows = build_training_rows(limit=limit, horizon_hours=horizon)
        summary={
            "version":VERSION, "rows":len(rows),
            "with_both_history":sum(
                int(row["features"]["home_all"]["n"]>0
                    and row["features"]["away_all"]["n"]>0)
                for row in rows),
            "http":0,"promoted_to_models":0,
        }
        output=options["output"]
        if output:
            path=Path(output)
            path.parent.mkdir(parents=True,exist_ok=True)
            temp=path.with_name(path.name+".tmp")
            with temp.open("w",encoding="utf-8") as fh:
                for row in rows:
                    fh.write(json.dumps(row,ensure_ascii=False,
                                        separators=(",",":"))+"\n")
                fh.flush()
                os.fsync(fh.fileno())
            os.replace(temp,path)
            summary["output"]=str(path)
        self.stdout.write("MODEL ARENA CAUSAL FEATURE STORE: "+repr(summary))
