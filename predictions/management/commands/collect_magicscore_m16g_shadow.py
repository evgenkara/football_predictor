from pathlib import Path

from django.core.management.base import BaseCommand

from predictions.services.model_arena.m16g_fragility_shadow import (
    ROOT,
    collect,
)


class Command(BaseCommand):
    help = "Collect immutable prospective M16G 1X2 fragility candidates."

    def add_arguments(self, parser):
        parser.add_argument(
            "--root",
            default=str(ROOT),
        )

    def handle(self, *args, **options):
        result = collect(
            root=Path(
                options["root"]
            )
        )

        self.stdout.write(
            "MAGICSCORE M16G PROSPECTIVE COLLECT"
        )
        self.stdout.write(
            f"V091 future H/A: {result['v091_future_predictions']}"
        )
        self.stdout.write(
            f"T24 available: {result['t24_available']}"
        )
        self.stdout.write(
            f"New candidates: {result['new_candidates']}"
        )
        self.stdout.write(
            f"Candidate total: {result['candidate_total']}"
        )
        self.stdout.write(
            f"Reasons: {result['reasons']}"
        )
