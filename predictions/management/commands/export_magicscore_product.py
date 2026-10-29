from django.core.management.base import BaseCommand

from predictions.services.product_sync import (
    build_product_payload,
    write_product_payload,
)


class Command(BaseCommand):
    help = "Export public Magicscore product data."

    def add_arguments(self, parser):
        parser.add_argument(
            "--output",
            required=True,
        )
        parser.add_argument(
            "--past-days",
            type=int,
            default=3,
        )
        parser.add_argument(
            "--future-days",
            type=int,
            default=14,
        )
        parser.add_argument(
            "--future-calendar-timezone",
            help=(
                "End the future window after the final complete local date "
                "instead of future-days * 24 hours from export time."
            ),
        )
        parser.add_argument(
            "--archive-after-id", type=int, default=None,
            help="Optional receipt-index cursor for bounded provider-native JSON delivery.",
        )

    def handle(self, *args, **options):
        payload = build_product_payload(
            past_days=options["past_days"],
            future_days=options["future_days"],
            future_calendar_timezone=options["future_calendar_timezone"],
            archive_after_id=options["archive_after_id"],
        )

        write_product_payload(
            payload,
            options["output"],
        )

        self.stdout.write(
            self.style.SUCCESS(
                f"Product export: {options['output']}"
            )
        )

        for label, section in payload["sections"].items():
            self.stdout.write(
                f"{label}: {len(section['rows'])}"
            )
