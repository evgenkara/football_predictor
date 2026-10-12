from django.core.management.base import BaseCommand

from predictions.services.model_arena.m15_double_chance_shadow import (
    collect,
)


class Command(BaseCommand):
    help = "Collect frozen prospective M15 Double Chance candidates."

    def handle(self, *args, **options):
        result = collect()

        self.stdout.write(
            "MAGICSCORE M15 DOUBLE CHANCE SHADOW COLLECT"
        )
        self.stdout.write(
            f"Snapshots scanned: {result['snapshots_scanned']}"
        )
        self.stdout.write(
            f"Matches scored: {result['matches_scored']}"
        )
        self.stdout.write(
            f"New candidates: {result['new_candidates']}"
        )
        self.stdout.write(
            f"Finished history replay: {result['history_n']}"
        )
        self.stdout.write(
            f"Reasons: {result['reasons']}"
        )
