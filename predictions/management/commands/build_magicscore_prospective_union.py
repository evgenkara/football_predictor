"""Build consolidated real prospective Model Arena evidence without database/API."""
from pathlib import Path

from django.core.management.base import BaseCommand
from predictions.services.model_arena.prospective_union_v1 import run


class Command(BaseCommand):
    help = "UNION all Arena prospective ledgers into causally timestamped, separated evidence/targets"

    def add_arguments(self, parser):
        parser.add_argument("--root", type=Path, default=Path("artifacts/model_arena"))
        parser.add_argument("--output", type=Path,
                            default=Path("artifacts/model_arena/prospective_union_v1"))

    def handle(self, *args, **options):
        report = run(options["root"], options["output"])
        self.stdout.write(
            f"PROSPECTIVE UNION: sources={report['source_count']} "
            f"real_snapshots={report['prospective_observations']} "
            f"unique_matches={report['unique_matches']} "
            f"settled_matches={report['settled_matches']} "
            f"pending={report['pending_or_unconfirmed']}"
        )
        for source, entry in sorted(report["sources"].items()):
            self.stdout.write(
                f"  {source}: role={entry['role']} "
                f"candidates={entry['candidate_rows']} accepted={entry['accepted_rows']} "
                f"settlements={entry['settlement_rows']}"
            )
        self.stdout.write(f"Written: {options['output']}/prematch_states.jsonl.gz")
        self.stdout.write(f"Targets: {options['output']}/targets.jsonl.gz")
        self.stdout.write("NO TRAINING / NO MODEL PROMOTION / NO DATABASE OR API")
