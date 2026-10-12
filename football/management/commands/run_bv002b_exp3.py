"""Run or report the one-time authorized BV-002B historical-test evaluation."""
import json

from django.core.management.base import BaseCommand, CommandError

from football.research.exp3 import load_report, run_authorized


class Command(BaseCommand):
    help = __doc__

    def add_arguments(self, parser):
        parser.add_argument("--authorize-historical-test", action="store_true")
        parser.add_argument("--report", action="store_true")
        parser.add_argument("--matrix", default=(
            "research/output/hist2/freeze_20260913_v1/universe_a_feature_matrix.jsonl.gz"))
        parser.add_argument("--candidate", default="research/output/exp2r1/frozen_candidate_spec.json")
        parser.add_argument("--protocol", default=(
            "research/output/exp2r1/sealed_historical_test_protocol.json"))
        parser.add_argument("--sealed-manifest", default=(
            "research/output/exp2/sealed_historical_test_manifest.json"))
        parser.add_argument("--output", default="research/output/exp3")

    def handle(self, *args, **options):
        if options["report"]:
            try:
                result = load_report(options["output"])
            except (ValueError, OSError, KeyError, AssertionError) as exc:
                raise CommandError(str(exc)) from exc
        else:
            if not options["authorize_historical_test"]:
                raise CommandError("Refusing HISTORICAL_TEST access: exact authorization flag required")
            try:
                result = run_authorized(options["matrix"], options["candidate"],
                                        options["protocol"], options["sealed_manifest"],
                                        options["output"])
            except (ValueError, OSError, KeyError, AssertionError) as exc:
                raise CommandError(str(exc)) from exc
        self.stdout.write(json.dumps({
            "status": result["status"], "opening_timestamp": result["opening_timestamp"],
            "historical_test": result["historical_test"],
            "prospective_b2": result["prospective_b2"],
        }, indent=2))
