"""Reconstruct the frozen v0.9.1 and original A training target universes."""

from django.core.management.base import BaseCommand

from predictions.management.commands.fit_magicscore_v091 import parse_aware_timestamp
from predictions.services.magicscore_v092.training_universe_audit import audit_training_universe


class Command(BaseCommand):
    help = "Audit training target IDs at the frozen v0.9.1 fit cutoff"

    def add_arguments(self, parser):
        parser.add_argument("--cutoff", required=True)
        parser.add_argument("--baseline-manifest", required=True)
        parser.add_argument("--output-json", required=True)

    def handle(self, *args, **options):
        report = audit_training_universe(
            parse_aware_timestamp(options["cutoff"], "--cutoff"),
            options["baseline_manifest"], options["output_json"], self.stdout.write)
        self.stdout.write("; ".join(
            f"{name}={entry['count']:,}" for name, entry in report["universes"].items()))
