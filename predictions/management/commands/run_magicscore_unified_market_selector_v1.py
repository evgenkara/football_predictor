from django.core.management.base import BaseCommand

from predictions.services.model_arena.unified_market_selector_v1 import (
    REPORT_TXT,
    run,
)


class Command(BaseCommand):
    help = (
        "Run chronological OOF + holdout "
        "Unified Market Selector v1"
    )

    def handle(self, *args, **options):
        run()

        self.stdout.write(
            REPORT_TXT.read_text(
                encoding="utf-8"
            )
        )
