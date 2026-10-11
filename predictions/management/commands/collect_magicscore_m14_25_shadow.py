from django.core.management.base import BaseCommand

from predictions.services.model_arena.m14_25_shadow import (
    collect,
)


class Command(BaseCommand):
    help = "Collect prospective frozen O/U 2.5 M14 shadow candidates."

    def handle(self, *args, **options):
        result = collect()

        self.stdout.write(
            "MAGICSCORE M14_25 SHADOW COLLECT"
        )

        self.stdout.write(
            f"Snapshots scanned: "
            f"{result['snapshots_scanned']}"
        )

        self.stdout.write(
            f"Matches scored: "
            f"{result['matches_scored']}"
        )

        self.stdout.write(
            f"New candidates: "
            f"{result['new_candidates']}"
        )

        self.stdout.write(
            f"Finished history replay: "
            f"{result['history_n']}"
        )

        self.stdout.write(
            f"Reasons: "
            f"{result['reasons']}"
        )
