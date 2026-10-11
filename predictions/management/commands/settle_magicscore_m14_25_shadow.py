from django.core.management.base import BaseCommand

from predictions.services.model_arena.m14_25_shadow import (
    settle,
)


class Command(BaseCommand):
    help = "Settle frozen prospective M14 O/U 2.5 shadow candidates."

    def handle(self, *args, **options):
        result = settle()

        self.stdout.write(
            "MAGICSCORE M14_25 SHADOW SETTLE"
        )

        self.stdout.write(
            f"New settlements: "
            f"{result['new_settlements']}"
        )

        self.stdout.write(
            f"Pending: "
            f"{result['pending']}"
        )
