from pathlib import Path

from django.core.management.base import BaseCommand, CommandError

from predictions.services.global_1x2_baseline import write_report
from predictions.services.stats_value_decomposition import compare, console_report


class Command(BaseCommand):
    help = "ML-004B CSV-only statistics ablation; fixed 0.75 policy, 2025 locked"
    requires_system_checks = []
    requires_migrations_checks = False

    def add_arguments(self, parser):
        parser.add_argument("--dataset", required=True)
        parser.add_argument("--output", default="artifacts/ml/ml004b_stats_value_decomposition.json")

    def handle(self, *args, **options):
        output = Path(options["output"])
        try:
            if output.suffix != ".json" or output.exists():
                raise ValueError("Output must be a new .json file; existing reports are not overwritten")
            report = compare(options["dataset"], progress=self.stdout.write)
            write_report(report, output)
        except (ValueError, OSError) as exc:
            raise CommandError(str(exc)) from exc
        self.stdout.write(console_report(report))
        self.stdout.write(f"Report: {output}")
