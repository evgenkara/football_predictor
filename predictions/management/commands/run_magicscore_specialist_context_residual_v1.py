from django.core.management.base import BaseCommand

from predictions.services.model_arena.specialist_context_residual_v1 import (
    REPORT_TXT,
    run,
)


class Command(BaseCommand):
    help = (
        "Run Specialist Context Residual v1 "
        "walk-forward OOF"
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
