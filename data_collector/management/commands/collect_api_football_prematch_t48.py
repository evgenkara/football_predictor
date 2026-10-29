import json
import os

from django.core.management.base import BaseCommand, CommandError
from django.db.models import Max

from data_collector.api_football.client import ApiFootballClient
from data_collector.api_football.prematch_t48 import PrematchT48Collector
from predictions.models import ApiFootballOddsSnapshot
from predictions.services.odds_foundation.canonical_ledger import materialize_api_football


class Command(BaseCommand):
    help = "Capture quota-safe API-Football prematch T-48/T-24/T-6 snapshots."

    def add_arguments(self, parser):
        parser.add_argument(
            "--kinds",
            nargs="+",
            choices=("predictions", "injuries", "odds"),
            default=("predictions", "injuries", "odds"),
            help="Explicit endpoint owners to run (duplicates are rejected).",
        )
        parser.add_argument("--max-requests-per-kind", type=int, default=100)
        parser.add_argument("--request-interval", type=float, default=0.25)
        parser.add_argument("--daily-reserve", type=int, default=1000)

    def handle(self, *args, **options):
        if options["max_requests_per_kind"] < 2:
            raise CommandError("--max-requests-per-kind must be >= 2")
        kinds = tuple(options["kinds"])
        if len(kinds) != len(set(kinds)):
            raise CommandError("--kinds must not contain duplicates")
        results = []
        for kind in kinds:
            odds_after_pk = None
            if kind == "odds":
                odds_after_pk = (
                    ApiFootballOddsSnapshot.objects.aggregate(value=Max("pk"))["value"]
                    or 0
                )
            os.environ["API_FOOTBALL_QUOTA_CONSUMER"] = kind
            client = ApiFootballClient(
                min_request_interval=options["request_interval"],
                max_retries=0,
            )
            client.daily_reserve = options["daily_reserve"]
            result = PrematchT48Collector(
                kind=kind,
                client=client,
                max_requests=options["max_requests_per_kind"],
            ).run()
            if kind == "odds" and result["captured"]:
                materialized = materialize_api_football(after_pk=odds_after_pk)
                result["canonical_quotes"] = materialized["quotes_attempted"]
                result["delivery_eligible"] = materialized["quotes_attempted"]
            results.append(result)
        totals = {
            key: sum(int(row.get(key) or 0) for row in results)
            for key in ("due", "missing", "fresh", "empty", "unavailable", "failed",
                        "api_calls", "captured", "useful", "delivery_eligible")
        }
        totals["quota_hold"] = {
            row["kind"]: row["quota_hold"] for row in results if row["quota_hold"]
        }
        totals["import_ack"] = "not_invoked"
        self.stdout.write(json.dumps({"prematch_t48": totals, "kinds": results}, sort_keys=True))
