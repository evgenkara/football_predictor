from django.core.management.base import BaseCommand, CommandError
from django.utils.dateparse import parse_datetime

from predictions.services.product_sync import (
    build_provider_history_payload,
    write_product_payload,
)


class Command(BaseCommand):
    help = "Export compact historical provider projections without RAW."

    def add_arguments(self, parser):
        parser.add_argument("--output", required=True)
        parser.add_argument("--start", required=True)
        parser.add_argument("--end", required=True)

    def handle(self, *args, **options):
        start = parse_datetime(options["start"])
        end = parse_datetime(options["end"])
        if start is None or end is None or start >= end:
            raise CommandError("--start/--end must be ordered ISO-8601 datetimes")
        payload = build_provider_history_payload(start=start, end=end)
        write_product_payload(payload, options["output"])
        self.stdout.write(self.style.SUCCESS(f"Provider history export: {options['output']}"))
        for label, section in payload["sections"].items():
            self.stdout.write(f"{label}: {len(section['rows'])}")
