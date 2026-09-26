from django.core.management.base import BaseCommand

from predictions.services.telegram_selector_dataset import (
    build_and_write_dataset,
)


class Command(BaseCommand):
    help = (
        "Build read-only Telegram Selector Dataset v1 "
        "from persisted successful customer deliveries."
    )

    def handle(
        self,
        *args,
        **options,
    ):
        rows, manifest = (
            build_and_write_dataset()
        )

        self.stdout.write(
            "MAGICSCORE TELEGRAM SELECTOR DATASET v1"
        )

        self.stdout.write(
            f"Deliveries: {manifest['deliveries']}"
        )

        self.stdout.write(
            f"Unique predictions: {len(rows)}"
        )

        self.stdout.write(
            f"First send: {manifest['first_send_at']}"
        )

        self.stdout.write(
            f"Last send: {manifest['last_send_at']}"
        )

        self.stdout.write(
            f"Research sources: {manifest['research_sources']}"
        )

        self.stdout.write(
            "Product policy changed: NO"
        )
