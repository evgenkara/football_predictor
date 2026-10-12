from django.core.management.base import BaseCommand

from predictions.services.telegram_selector_arena_v1 import (
    collect_candidates,
)


class Command(BaseCommand):
    help = (
        "Collect prospective Telegram "
        "Selector Arena v1 candidates."
    )

    def handle(self, *args, **options):
        result = collect_candidates()

        self.stdout.write(
            "MAGICSCORE TELEGRAM SELECTOR ARENA v1 COLLECT"
        )
        self.stdout.write(
            f"New candidates: {result['new']}"
        )
        self.stdout.write(
            f"Candidate total: {result['total']}"
        )
        self.stdout.write(
            f"Reasons: {result['reasons']}"
        )
