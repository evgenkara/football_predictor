"""Run research-only M17 Market Residual Meta Router Phase 2."""

from pathlib import Path

from django.core.management.base import BaseCommand, CommandError

from predictions.services.model_arena.meta_controller_m17_v2 import render_report, run_phase2


DEFAULT_PHASE1 = Path("artifacts/model_arena/meta_controller_m17_v1")
DEFAULT_OUTPUT = Path("artifacts/model_arena/meta_controller_m17_v2")


class Command(BaseCommand):
    help = "Run leakage-safe M17 Phase 2 market-residual research."

    def add_arguments(self, parser):
        parser.add_argument("--phase1-root", default=str(DEFAULT_PHASE1))
        parser.add_argument("--output-dir", default=str(DEFAULT_OUTPUT))

    def handle(self, *args, **options):
        phase1 = Path(options["phase1_root"]).expanduser().resolve()
        output = Path(options["output_dir"]).expanduser().resolve()
        if not (phase1 / "manifest.json").is_file():
            raise CommandError(f"Frozen M17 Phase 1 artifacts missing: {phase1}")
        if output.exists():
            raise CommandError(f"Refusing to overwrite M17 Phase 2 artifact root: {output}")
        self.stdout.write("Verifying frozen M17 Phase 1 input...")
        self.stdout.write("Fitting TRAIN-only market-logit residual correction...")
        try:
            report, _manifest = run_phase2(phase1, output)
        except Exception as exc:
            raise CommandError(f"M17 Phase 2 failed: {exc}") from exc
        self.stdout.write(render_report(report))
        self.stdout.write(self.style.SUCCESS(f"Artifacts: {output}"))
