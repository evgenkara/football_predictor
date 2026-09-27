from django.core.management.base import BaseCommand

from predictions.services.telegram_selector_arena_v1 import (
    build_report,
)


class Command(BaseCommand):
    help = (
        "Report prospective Telegram "
        "Selector Arena v1."
    )

    def handle(self, *args, **options):
        _, text = build_report()

        self.stdout.write(
            text.rstrip()
        )
