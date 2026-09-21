"""Run the research-only M17 Meta Controller Phase 1 experiment."""

from pathlib import Path

from django.core.management.base import BaseCommand, CommandError

from predictions.services.model_arena.meta_controller_m17 import (
    render_report,
    run_phase1,
)


DEFAULT_HIST1 = Path(
    "research/output/hist1/full_20260913_final/cohort.jsonl.gz"
)
DEFAULT_HIST2 = Path(
    "research/output/hist2/freeze_20260913_v1/"
    "universe_a_feature_matrix.jsonl.gz"
)
DEFAULT_OUTPUT = Path(
    "artifacts/model_arena/meta_controller_m17_v1"
)


class Command(BaseCommand):
    help = "Run leakage-safe M17 Phase 1 meta-controller research."

    def add_arguments(self, parser):
        parser.add_argument("--hist1-source", default=str(DEFAULT_HIST1))
        parser.add_argument("--hist2-source", default=str(DEFAULT_HIST2))
        parser.add_argument("--output-dir", default=str(DEFAULT_OUTPUT))

    def handle(self, *args, **options):
        hist1 = Path(options["hist1_source"]).expanduser().resolve()
        hist2 = Path(options["hist2_source"]).expanduser().resolve()
        output = Path(options["output_dir"]).expanduser().resolve()

        for source in (hist1, hist2):
            if not source.is_file():
                raise CommandError(f"M17 frozen source missing: {source}")
        if output.exists():
            raise CommandError(
                "Refusing to overwrite M17 artifact root; use a new --output-dir: "
                + str(output)
            )

        self.stdout.write("Loading and verifying frozen HIST1/HIST2 sources...")
        self.stdout.write("Building annual out-of-time source probabilities...")
        try:
            report, _manifest = run_phase1(hist1, hist2, output)
        except Exception as exc:
            raise CommandError(f"M17 Phase 1 failed: {exc}") from exc

        self.stdout.write(render_report(report))
        self.stdout.write(self.style.SUCCESS(f"Artifacts: {output}"))
