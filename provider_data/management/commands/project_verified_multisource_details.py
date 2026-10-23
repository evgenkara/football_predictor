"""Offline projection of normalized verified independent Match Center data."""
import json

from django.core.management.base import BaseCommand
from provider_data.services.multisource_match_center import (
    project_multisource_details,
)


class Command(BaseCommand):
    help = "Project verified multi-provider team stats and lineups; no HTTP."

    def add_arguments(self, parser):
        parser.add_argument("--apply", action="store_true")
        parser.add_argument("--limit", type=int, default=200)
        parser.add_argument("--historical-days", type=int, default=0,
                            help="Replay missing verified finished BSD/GOAL data (0..3 days)")

    def handle(self, *args, **opts):
        counts = project_multisource_details(
            limit=opts["limit"], apply=opts["apply"],
            historical_days=opts["historical_days"],
        )
        self.stdout.write(
            "VERIFIED MULTISOURCE: mode=%s HTTP=0 %s" % (
                "APPLY" if opts["apply"] else "PREVIEW",
                json.dumps(counts, sort_keys=True),
            )
        )
