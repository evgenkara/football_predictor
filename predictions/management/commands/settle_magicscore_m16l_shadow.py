from django.core.management.base import BaseCommand

from predictions.services.model_arena.m16l_temporal_movement_shadow import (
    settle_candidates,
)


class Command(BaseCommand):
    help = "Append settlements for frozen M16L prospective candidates."

    def handle(self, *args, **options):
        result = settle_candidates()

        self.stdout.write(
            "MAGICSCORE M16L PROSPECTIVE SETTLE"
        )

        self.stdout.write(
            f"Candidates: {result['candidates']}"
        )

        self.stdout.write(
            f"New settlements: {result['new_settlements']}"
        )

        self.stdout.write(
            f"Settled total: {result['settled_total']}"
        )

        self.stdout.write(
            f"Pending/reasons: {result['reasons']}"
        )
