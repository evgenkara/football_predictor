from django.core.management.base import BaseCommand

from predictions.services.model_arena.m16l_temporal_movement_shadow import (
    collect_candidates,
)


class Command(BaseCommand):
    help = "Append new prospective M16L temporal-movement candidates."

    def handle(self, *args, **options):
        result = collect_candidates()

        self.stdout.write(
            "MAGICSCORE M16L PROSPECTIVE COLLECT"
        )

        self.stdout.write(
            f"V091 future H/A: {result['future_v091_ha']}"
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
