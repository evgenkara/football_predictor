"""No-HTTP exact Promiedos match identity verification for real LIVE rescue."""
from collections import Counter

from django.core.management.base import BaseCommand
from django.utils import timezone

from provider_data.services.promiedos_live_identity import (
    apply_promiedos_identity, evaluate_promiedos_identity,
)


class Command(BaseCommand):
    help = (
        "Preview or promote repeatably exact Promiedos fixture IDs. "
        "No HTTP. Defaults to preview. --apply updates only is_verified/evidence."
    )

    def add_arguments(self, parser):
        parser.add_argument("--apply", action="store_true")

    def handle(self, *args, **options):
        now = timezone.now()
        decisions = evaluate_promiedos_identity(now=now)
        counts = Counter(d.status for d in decisions)
        applied = (
            apply_promiedos_identity(decisions, now=timezone.now())
            if options["apply"]
            else 0
        )
        self.stdout.write(
            "PROMIEDOS IDENTITY: mode=%s candidates=%d verifiable=%d "
            "verified=%d reasons=%s" % (
                "APPLY" if options["apply"] else "PREVIEW",
                len(decisions), counts["VERIFIABLE"], applied,
                dict(sorted(counts.items())),
            )
        )
