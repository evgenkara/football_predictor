"""Fit the frozen Magicscore v0.9.1 estimators."""

from datetime import timezone as datetime_timezone

from django.core.management.base import BaseCommand, CommandError
from django.utils.dateparse import parse_datetime

from predictions.services.magicscore_v091.training import fit_and_save


def parse_aware_timestamp(value, option_name):
    parsed = parse_datetime(value)
    if parsed is None or parsed.tzinfo is None:
        raise CommandError(f"{option_name} must be an ISO timezone-aware timestamp")
    return parsed.astimezone(datetime_timezone.utc)


class Command(BaseCommand):
    help = "Fit immutable Magicscore 1X2 v0.9.1 artifacts"

    def add_arguments(self, parser):
        parser.add_argument("--cutoff", required=True)
        parser.add_argument("--output-dir", required=True)

    def handle(self, *args, **options):
        cutoff = parse_aware_timestamp(options["cutoff"], "--cutoff")
        try:
            manifest = fit_and_save(cutoff, options["output_dir"])
        except (FileExistsError, ValueError) as exc:
            raise CommandError(str(exc)) from exc
        self.stdout.write(
            self.style.SUCCESS(
                f"Created {manifest['model_version']} artifacts with "
                f"{manifest['training_sample_count']} samples; cutoff={manifest['fit_cutoff']}"
            )
        )
