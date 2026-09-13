"""Build the read-only BV-002B-HIST2 feature-availability freeze from local data."""
import json

from django.core.management.base import BaseCommand, CommandError

from football.research.historical_markets.hist2_audit import build


class Command(BaseCommand):
    help = __doc__

    def add_arguments(self, parser):
        parser.add_argument("--cohort", default="research/output/hist1/full_20260913_final/cohort.jsonl.gz")
        parser.add_argument("--identities", default="research/output/hist1/identities.jsonl")
        parser.add_argument("--output", required=True)

    def handle(self, *args, **options):
        try:
            report = build(options["cohort"], options["identities"], options["output"])
        except (ValueError, OSError, KeyError, AssertionError) as exc:
            raise CommandError(str(exc)) from exc
        self.stdout.write(json.dumps({"readiness": report["readiness"],
            "primary_universe": report["primary_universe"],
            "primary_rows": report["candidate_universes"][report["primary_universe"]]["matches"],
            "performance": report["performance"]}, indent=2))
