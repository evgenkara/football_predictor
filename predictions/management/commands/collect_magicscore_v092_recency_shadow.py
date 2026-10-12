"""Collect paired, research-only Recency A prospective snapshots."""

from django.core.management.base import BaseCommand, CommandError

from predictions.services.magicscore_v092.recency_shadow import (
    DEFAULT_ARTIFACT_DIR, DEFAULT_EXPERIMENT_FILE, collect_shadow,
)


class Command(BaseCommand):
    help = "Pair selected Recency A with new frozen v0.9.1 prospective snapshots"

    def add_arguments(self, parser):
        mode = parser.add_mutually_exclusive_group(required=True)
        mode.add_argument("--dry-run", action="store_true")
        mode.add_argument("--commit", action="store_true")
        parser.add_argument("--artifact-dir", default=DEFAULT_ARTIFACT_DIR)
        parser.add_argument("--experiment-file", default=DEFAULT_EXPERIMENT_FILE)
        parser.add_argument("--limit", type=int)

    def handle(self, *args, **options):
        if options["limit"] is not None and options["limit"] < 1:
            raise CommandError("--limit must be positive")
        try:
            result = collect_shadow(
                artifact_dir=options["artifact_dir"],
                experiment_file=options["experiment_file"],
                commit=options["commit"], limit=options["limit"],
                progress=self.stdout.write)
        except (FileNotFoundError, OSError, ValueError, KeyError) as exc:
            raise CommandError(str(exc)) from exc
        self.stdout.write(" ".join(f"{key}={value}" for key, value in result.items()))
