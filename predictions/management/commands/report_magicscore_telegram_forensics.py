from django.core.management.base import BaseCommand

from predictions.services.telegram_selector_dataset import (
    build_and_write_forensics,
)


class Command(BaseCommand):
    help = (
        "Report retrospective Telegram Performance "
        "Forensics from Selector Dataset v1."
    )

    def handle(
        self,
        *args,
        **options,
    ):
        _, text = (
            build_and_write_forensics()
        )

        self.stdout.write(
            text.rstrip()
        )
