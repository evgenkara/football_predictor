from django.utils import timezone
from django.core.management.base import BaseCommand

from predictions.services.product_sync import (
    build_product_payload,
    select_seasonal_match_batch,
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
        parser.add_argument(
            "--seasonal-after-id", type=int, default=0,
            help="ACK-gated cursor for distant fixtures; applied only with --seasonal-max-rows.",
        )
        parser.add_argument(
            "--seasonal-max-rows", type=int, default=0,
            help="Up to 4000 distant fixture rows, rotating across every league.",
        )
        parser.add_argument(
            "--seasonal-horizon-days", type=int, default=460,
        )

    def handle(self, *args, **options):
        now = timezone.now()
        limit = options["seasonal_max_rows"]
        selected, through, has_more = [], 0, False
        if limit:
            if options["archive_after_id"] is not None:
                raise ValueError("Seasonal fixture pages are schema-v5 only")
            selected, through, has_more = select_seasonal_match_batch(
                now=now,
                after_id=options["seasonal_after_id"],
                limit=limit,
                horizon_days=options["seasonal_horizon_days"],
            )
        payload = build_product_payload(
            past_days=options["past_days"],
            future_days=options["future_days"],
            future_calendar_timezone=options["future_calendar_timezone"],
            archive_after_id=options["archive_after_id"],
            now=now, seasonal_match_ids=selected,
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
        if limit:
            self.stdout.write(
                f"SEASONAL_CALENDAR_EXPORT after={options['seasonal_after_id']} "
                f"through={through} rows={len(selected)} has_more={int(has_more)}"
            )
