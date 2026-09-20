"""Fit a research-only v0.9.2 artifact at an explicit historical cutoff."""

from django.core.management.base import BaseCommand, CommandError

from predictions.management.commands.fit_magicscore_v091 import parse_aware_timestamp
from predictions.services.magicscore_v092.training import fit_and_save


class Command(BaseCommand):
    help = "Fit immutable research-only Magicscore v0.9.2 artifacts"

    def add_arguments(self, parser):
        parser.add_argument("--cutoff", required=True)
        parser.add_argument("--output-dir", required=True)
        parser.add_argument("--form-half-life", type=float, default=60.0)
        parser.add_argument("--elo-half-life", type=float, default=180.0)
        parser.add_argument("--ad-half-life", type=float, default=180.0)

    def handle(self, *args, **options):
        cutoff = parse_aware_timestamp(options["cutoff"], "--cutoff")
        try:
            manifest = fit_and_save(
                cutoff, options["output_dir"],
                form_half_life=options["form_half_life"],
                elo_half_life=options["elo_half_life"],
                ad_half_life=options["ad_half_life"],
            )
        except (FileExistsError, ValueError) as exc:
            raise CommandError(str(exc)) from exc
        self.stdout.write(self.style.SUCCESS(
            f"Created {manifest['model_version']} research artifacts: "
            f"{manifest['training_sample_count']} samples, cutoff={manifest['fit_cutoff']}"
        ))
