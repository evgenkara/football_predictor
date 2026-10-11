from django.core.management.base import BaseCommand

from predictions.services.model_arena.unified_market_research_dataset_v1 import (
    REPORT_TXT,
    run,
)


class Command(BaseCommand):
    help = (
        "Build leakage-safe unified "
        "1X2/OU25/BTTS research dataset v1"
    )

    def handle(self, *args, **options):
        run()

        self.stdout.write(
            REPORT_TXT.read_text(
                encoding="utf-8"
            )
        )
