"""Prepare fixed-cutoff real prospective training evidence (no API/DB)."""
from pathlib import Path
from django.core.management.base import BaseCommand
from predictions.services.model_arena.prospective_training_v1 import run


class Command(BaseCommand):
    help = "Build Meta-Decision compatible frozen prospective examples by T1/T6/T24"

    def add_arguments(self, parser):
        parser.add_argument("--horizon", choices=("T1", "T6", "T24"), default="T1")
        parser.add_argument(
            "--union",
            type=Path,
            default=Path("artifacts/model_arena/prospective_union_v1"),
        )

        parser.add_argument("--output", type=Path, default=None,
                            help="New experiment directory; preserve previous frozen training sets")

    def handle(self, *args, **options):
        report = run(union_root=options["union"], output=options["output"],
                     horizon=options["horizon"])
        self.stdout.write(f"PROSPECTIVE TRAINING {report['horizon']}: matches={report['matches']}")
        for name, count in sorted(report["coverage"].items()):
            self.stdout.write(f"  {name}={count}")
        self.stdout.write("FROZEN INPUTS ONLY / NO MODEL PROMOTION")
