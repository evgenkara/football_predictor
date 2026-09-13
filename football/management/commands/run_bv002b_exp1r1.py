"""Build or report the sealed BV-002B-EXP1R1 corrected baselines."""
import json

from django.core.management.base import BaseCommand, CommandError

from football.research.exp1r1 import load_report, run


class Command(BaseCommand):
    help = __doc__

    def add_arguments(self, parser):
        modes = parser.add_mutually_exclusive_group(required=True)
        modes.add_argument("--build", action="store_true")
        modes.add_argument("--report", action="store_true")
        parser.add_argument("--input", default=(
            "research/output/hist2/freeze_20260913_v1/universe_a_feature_matrix.jsonl.gz"))
        parser.add_argument("--output", default="research/output/exp1r1")

    def handle(self, *args, **options):
        try:
            result = load_report(options["output"]) if options["report"] else run(
                options["input"], options["output"])
        except (ValueError, OSError, KeyError, AssertionError) as exc:
            raise CommandError(str(exc)) from exc
        self.stdout.write(json.dumps({
            "status": result["status"], "counts": result["counts"],
            "selected_football_candidate": result["selected_football_candidate"],
            "historical_test": result["historical_test"],
            "prospective_b2": result["prospective_b2"],
        }, indent=2))
