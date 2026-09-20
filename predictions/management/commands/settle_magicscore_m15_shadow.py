from django.core.management.base import BaseCommand

from predictions.services.model_arena.m15_double_chance_shadow import (
    settle,
)


class Command(BaseCommand):
    help = "Settle prospective M15 Double Chance candidates."

    def handle(self, *args, **options):
        result = settle()

        self.stdout.write(
            "MAGICSCORE M15 DOUBLE CHANCE SHADOW SETTLE"
        )
        self.stdout.write(
            f"New settlements: {result['new_settlements']}"
        )
        self.stdout.write(
            f"Pending: {result['pending']}"
        )
