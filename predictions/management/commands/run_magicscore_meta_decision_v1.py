"""Offline coherent mixture benchmark; never touches DB, LIVE, or serving."""
from pathlib import Path
import json
from django.core.management.base import BaseCommand

from predictions.services.model_arena.meta_controller_m17_v2 import load_phase1_dataset
from predictions.services.model_arena.meta_decision_v1 import run_experiment


class Command(BaseCommand):
    help = "Train historical market/source trust gate (read-only, not production)"

    def add_arguments(self, parser):
        parser.add_argument("--input", type=Path,
                            default=Path("artifacts/model_arena/meta_controller_m17_v1"))
        parser.add_argument("--output", type=Path,
                            default=Path("artifacts/model_arena/meta_decision_v1/report.json"))

    def handle(self, *args, **options):
        rows, phase1 = load_phase1_dataset(options["input"])
        report = run_experiment(rows)
        report["source_manifest_sha256"] = phase1["manifest_sha256"]
        output = options["output"]
        output.parent.mkdir(parents=True, exist_ok=True)
        # No DB writes or provider requests. Deterministic model and report.
        output.write_text(json.dumps(report, sort_keys=True, indent=2, allow_nan=False) + "\n")
        self.stdout.write(f"Saved research-only meta decision report: {output}")
        for family, policy in sorted(report["selection_policy"].items()):
            block = report["evaluation"][family]
            self.stdout.write(
                f"{family}: {policy}; VAL market={block['VALIDATION']['market']['log_loss']:.5f} "
                f"gate={block['VALIDATION']['gated']['log_loss']:.5f}; "
                f"EXPOSED archive market={block['ARCHIVE_HOLDOUT']['market']['log_loss']:.5f} "
                f"selected={block['ARCHIVE_HOLDOUT']['selected']['log_loss']:.5f}"
            )
