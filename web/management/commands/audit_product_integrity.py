import json
from pathlib import Path

from django.core.management.base import BaseCommand, CommandError
from django.utils.dateparse import parse_datetime

from web.services.product_integrity import collect_product_integrity_metrics


class Command(BaseCommand):
    help = "Read-only Team Center fixture and logo integrity metrics."

    def add_arguments(self, parser):
        parser.add_argument("--future-days", type=int, default=60)
        parser.add_argument("--output")
        parser.add_argument(
            "--as-of",
            help="Fixed timezone-aware ISO-8601 cutoff for reproducible comparisons.",
        )
        parser.add_argument(
            "--full",
            action="store_true",
            help="Include wider historical standings/lineup/result aggregates.",
        )

    def handle(self, *args, **options):
        future_days = options["future_days"]
        if future_days < 1 or future_days > 366:
            raise CommandError("--future-days must be between 1 and 366")
        as_of = None
        if options.get("as_of"):
            as_of = parse_datetime(options["as_of"])
            if as_of is None or as_of.utcoffset() is None:
                raise CommandError("--as-of must be a timezone-aware ISO-8601 datetime")

        metrics = collect_product_integrity_metrics(
            now=as_of,
            future_days=future_days,
            include_wider=options["full"],
        )
        rendered = json.dumps(metrics, indent=2, sort_keys=True)
        if options.get("output"):
            output = Path(options["output"])
            output.parent.mkdir(parents=True, exist_ok=True)
            output.write_text(rendered + "\n", encoding="utf-8")
        self.stdout.write(rendered)
