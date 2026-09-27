from django.core.management.base import BaseCommand

from predictions.services.telegram_selector_arena_v1 import (
    settle_candidates,
)


class Command(BaseCommand):
    help = (
        "Settle prospective Telegram "
        "Selector Arena v1 candidates."
    )

    def handle(self, *args, **options):
        result = settle_candidates()

        self.stdout.write(
            "MAGICSCORE TELEGRAM SELECTOR ARENA v1 SETTLE"
        )
        self.stdout.write(
            f"Candidates: {result['candidates']}"
        )
        self.stdout.write(
            "New settlements: "
            f"{result['new_settlements']}"
        )
        self.stdout.write(
            "Settled total: "
            f"{result['settled_total']}"
        )
        self.stdout.write(
            f"Pending: {result['pending']}"
        )
