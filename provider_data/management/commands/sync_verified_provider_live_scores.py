"""Offline, identity-safe score rescue from already collected LIVE provider RAW."""
from collections import Counter

from django.core.management.base import BaseCommand
from django.utils import timezone

from provider_data.services.verified_live_scores import (
    apply_live_scores,
    evaluate_live_scores,
)


class Command(BaseCommand):
    help = (
        "Fill stale LIVE scores from fresh verified Promiedos/PFL observations. "
        "No provider HTTP. Default preview; --apply updates only canonical scores."
    )

    def add_arguments(self, parser):
        parser.add_argument("--apply", action="store_true")

    def handle(self, *args, **options):
        now = timezone.now()
        decisions = evaluate_live_scores(now=now)
        counts = Counter(item.status for item in decisions)
        for item in decisions:
            if item.status == "ELIGIBLE":
                self.stdout.write(
                    "LIVE RESCUE: match=%d provider=%s score=%s snapshot=%d" % (
                        item.match_id, item.provider, item.score, item.snapshot_id
                    )
                )

        updated = (
            apply_live_scores(decisions, now=timezone.now())
            if options["apply"]
            else 0
        )
        self.stdout.write(
            "MULTI SOURCE LIVE: mode=%s eligible=%d applied=%d statuses=%s" % (
                "APPLY" if options["apply"] else "PREVIEW",
                counts["ELIGIBLE"],
                updated,
                dict(sorted(counts.items())),
            )
        )
