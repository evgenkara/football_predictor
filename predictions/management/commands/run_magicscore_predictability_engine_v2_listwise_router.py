from django.core.management.base import BaseCommand

from predictions.services.model_arena.predictability_engine_v2_listwise_router import (
    REPORT_TXT,
    run,
)


class Command(BaseCommand):
    help = (
        "Run Predictability Engine v2 "
        "Listwise Router v1 OOF"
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
