"""Build or report the BV-002B-EXP2 fail-closed protocol audit."""
import json

from django.core.management.base import BaseCommand, CommandError

from football.research.exp2 import load_report, run


class Command(BaseCommand):
    help = __doc__

    def add_arguments(self, parser):
        modes = parser.add_mutually_exclusive_group(required=True)
        modes.add_argument("--build", action="store_true")
        modes.add_argument("--report", action="store_true")
        parser.add_argument("--matrix", default=(
            "research/output/hist2/freeze_20260913_v1/universe_a_feature_matrix.jsonl.gz"))
        parser.add_argument("--exp1-predictions", default=(
            "research/output/exp1/validation_predictions.csv.gz"))
        parser.add_argument("--output", default="research/output/exp2")

    def handle(self, *args, **options):
        try:
            result = load_report(options["output"]) if options["report"] else run(
                options["matrix"], options["exp1_predictions"], options["output"])
        except (ValueError, OSError, KeyError, AssertionError) as exc:
            raise CommandError(str(exc)) from exc
        self.stdout.write(json.dumps({
            "status": result["status"], "validation_rows": result["validation_rows"],
            "candidate_frozen": result["candidate_frozen"],
            "blocking_defect": result["blocking_defect"],
            "historical_test": result["historical_test"],
            "prospective_b2_accessed": result["prospective_b2_accessed"],
        }, indent=2))
