"""Refuse to expose prospective performance before both cohort gates pass."""

from django.core.management.base import BaseCommand, CommandError

from predictions.services.magicscore_v092.recency_shadow import (
    DEFAULT_ARTIFACT_DIR, DEFAULT_EXPERIMENT_FILE,
)
from predictions.services.magicscore_v092.recency_shadow_evaluation import evaluate_shadow


class Command(BaseCommand):
    help = "Evaluate the sealed paired cohort only after 1000 settled and 75 stale pairs"

    def add_arguments(self, parser):
        parser.add_argument("--artifact-dir", default=DEFAULT_ARTIFACT_DIR)
        parser.add_argument("--experiment-file", default=DEFAULT_EXPERIMENT_FILE)
        parser.add_argument("--output-json", default="artifacts/magicscore_v092_recency_shadow_final.json")

    def handle(self, *args, **options):
        try:
            result = evaluate_shadow(artifact_dir=options["artifact_dir"],
                                     experiment_file=options["experiment_file"],
                                     output_json=options["output_json"])
        except (FileNotFoundError, OSError, ValueError, KeyError) as exc:
            raise CommandError(str(exc)) from exc
        gate = result["gate"]
        if result["report"] is None:
            self.stdout.write("Validation gate not reached.")
            self.stdout.write(f"Settled paired: {gate['settled']} / {gate['required_settled']}")
            self.stdout.write(f"Stale >90d: {gate['stale_over_90d']} / {gate['required_stale_over_90d']}")
            self.stdout.write("No performance metrics emitted.")
            return
        self.stdout.write(self.style.SUCCESS(
            f"Wrote sealed final evaluation for {gate['settled']} paired matches"))
