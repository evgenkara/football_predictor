"""Read-only registry inspection; no database or provider queries."""
import csv
import json

from django.core.management.base import BaseCommand, CommandError

from predictions.services.feature_registry import describe_profile, validate_csv_header


class Command(BaseCommand):
    help = "Describe a versioned feature profile and optionally validate a CSV header"
    requires_system_checks = []
    requires_migrations_checks = False

    def add_arguments(self, parser):
        parser.add_argument("profile", nargs="?", default="core_v1")
        parser.add_argument("--json", action="store_true", dest="as_json")
        parser.add_argument("--csv-header")
        parser.add_argument("--strict", action="store_true",
                            help="Require the complete ML-002 header in original order")

    def handle(self, *args, **options):
        try:
            report = describe_profile(options["profile"])
            if options["strict"] and not options["csv_header"]:
                raise ValueError("--strict requires --csv-header")
            if options["csv_header"]:
                report["schema_validation"] = validate_csv_header(
                    options["csv_header"], options["profile"], strict=options["strict"])
        except (ValueError, OSError, UnicodeError, csv.Error) as exc:
            raise CommandError(str(exc)) from exc
        if options["as_json"]:
            self.stdout.write(json.dumps(report, indent=2))
            return
        self.stdout.write("MAGICSCORE FEATURE PROFILE")
        self.stdout.write(f"Dataset schema: {report['dataset_schema']}")
        self.stdout.write(f"Registry: {report['registry_version']}")
        self.stdout.write(f"Profile: {report['profile']}")
        self.stdout.write(f"Feature count: {report['feature_count']}")
        self.stdout.write("Groups:")
        for group, count in report["groups"].items():
            self.stdout.write(f"  {group}: {count}")
        self.stdout.write(f"Statistics features: {report['statistics_features']}")
        self.stdout.write(f"xG features: {report['xg_features']}")
        self.stdout.write(f"Targets included: {report['targets_included']}")
        if "schema_validation" in report:
            result = report["schema_validation"]
            self.stdout.write(f"CSV header: valid ({result['column_count']} columns; strict={result['strict']})")
