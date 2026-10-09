import json
from pathlib import Path

from django.core.management.base import BaseCommand

from provider_data.services.coverage_audit import build_quality_coverage_report


class Command(BaseCommand):
    help = "Read-only usable provider coverage audit; never performs transport."

    def add_arguments(self, parser):
        parser.add_argument("--output", help="Optional JSON output path")

    def handle(self, *args, **options):
        report = build_quality_coverage_report()
        rendered = json.dumps(report, indent=2, sort_keys=True)
        if options["output"]:
            output = Path(options["output"])
            output.parent.mkdir(parents=True, exist_ok=True)
            output.write_text(rendered + "\n", encoding="utf-8")
            self.stdout.write(str(output))
        else:
            self.stdout.write(rendered)
