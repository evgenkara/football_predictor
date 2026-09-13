"""Build or report frozen EXP2R1 validation diagnostics; no test access exists."""
import json

from django.core.management.base import BaseCommand, CommandError

from football.research.exp2r1 import load_report, run


class Command(BaseCommand):
    help = __doc__

    def add_arguments(self, parser):
        modes = parser.add_mutually_exclusive_group(required=True)
        modes.add_argument("--build", action="store_true")
        modes.add_argument("--report", action="store_true")
        parser.add_argument("--matrix", default=(
            "research/output/hist2/freeze_20260913_v1/universe_a_feature_matrix.jsonl.gz"))
        parser.add_argument("--predictions", default=(
            "research/output/exp1r1/validation_predictions.csv.gz"))
        parser.add_argument("--spec", default="research/output/exp1r1/gb_v2_estimator_spec.json")
        parser.add_argument("--sealed-manifest", default=(
            "research/output/exp2/sealed_historical_test_manifest.json"))
        parser.add_argument("--output", default="research/output/exp2r1")

    def handle(self, *args, **options):
        try:
            result = load_report(options["output"]) if options["report"] else run(
                options["matrix"], options["predictions"], options["spec"],
                options["sealed_manifest"], options["output"])
        except (ValueError, OSError, KeyError, AssertionError) as exc:
            raise CommandError(str(exc)) from exc
        self.stdout.write(json.dumps({
            "status": result["status"], "counts": result["counts"],
            "selected_football_candidate": result["selection"]["selected_football_candidate"],
            "historical_test": result["historical_test"],
            "prospective_b2": result["prospective_b2"],
        }, indent=2))
