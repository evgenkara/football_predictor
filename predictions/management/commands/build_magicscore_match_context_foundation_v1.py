from django.core.management.base import BaseCommand

from predictions.services.model_arena.match_context_foundation_v1 import (
    REPORT_TXT,
    run,
)


class Command(BaseCommand):
    help = (
        "Build causal Match Context "
        "Foundation v1"
    )

    def handle(
        self,
        *args,
        **options,
    ):
        run()

        self.stdout.write(
            REPORT_TXT.read_text(
                encoding="utf-8"
            )
        )
