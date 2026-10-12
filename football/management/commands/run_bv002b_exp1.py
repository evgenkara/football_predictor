"""Run or report the sealed BV-002B-EXP1 validation-only baselines."""
import json

from django.core.management.base import BaseCommand, CommandError

from football.research.exp1 import load_report, run


class Command(BaseCommand):
    help = __doc__

    def add_arguments(self, parser):
        modes = parser.add_mutually_exclusive_group(required=True)
        modes.add_argument("--build", action="store_true", help="Fit on TRAIN and evaluate VALIDATION")
        modes.add_argument("--evaluate-validation", action="store_true",
                           help="Alias for a fresh frozen build and validation evaluation")
        modes.add_argument("--report", action="store_true", help="Verify and print an existing report")
        parser.add_argument("--input", default=(
            "research/output/hist2/freeze_20260913_v1/universe_a_feature_matrix.jsonl.gz"))
        parser.add_argument("--output", default="research/output/exp1")

    def handle(self, *args, **options):
        try:
            result = load_report(options["output"]) if options["report"] else run(
                options["input"], options["output"])
        except (ValueError, OSError, KeyError, AssertionError) as exc:
            raise CommandError(str(exc)) from exc
        self.stdout.write(json.dumps({
            "status": result["status"], "counts": result["counts"],
            "selected_football_baseline": result["selected_football_baseline"],
            "historical_test": result["historical_test"], "prospective_b2": result["prospective_b2"],
        }, indent=2))
