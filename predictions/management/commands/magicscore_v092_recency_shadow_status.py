"""Operational status only; never expose prospective performance early."""

from django.core.management.base import BaseCommand, CommandError

from predictions.services.magicscore_v092.recency_shadow import (
    DEFAULT_ARTIFACT_DIR, DEFAULT_EXPERIMENT_FILE, operational_status,
)


class Command(BaseCommand):
    help = "Show only collection counts for the sealed Recency A experiment"

    def add_arguments(self, parser):
        parser.add_argument("--artifact-dir", default=DEFAULT_ARTIFACT_DIR)
        parser.add_argument("--experiment-file", default=DEFAULT_EXPERIMENT_FILE)

    def handle(self, *args, **options):
        try:
            status = operational_status(artifact_dir=options["artifact_dir"],
                                        experiment_file=options["experiment_file"])
        except (FileNotFoundError, OSError, ValueError, KeyError) as exc:
            raise CommandError(str(exc)) from exc
        self.stdout.write(f"Experiment: {status['experiment']}")
        self.stdout.write(f"Started: {status['started'] or 'NOT STARTED'}")
        self.stdout.write(f"Eligible baseline snapshots: {status['eligible_baseline_snapshots']}")
        self.stdout.write(f"Paired predictions: {status['paired_predictions']}")
        self.stdout.write(f"Pending: {status['pending']}")
        self.stdout.write(f"Settled: {status['settled']}")
        self.stdout.write(f"Worst-team inactivity >90d: {status['stale_over_90d']}")
