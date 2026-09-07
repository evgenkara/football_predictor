from pathlib import Path

from django.core.management.base import BaseCommand, CommandError

from predictions.services.core_vs_stats import BOUNDS, compare, console_report
from predictions.services.global_1x2_baseline import write_report


class Command(BaseCommand):
    help = "ML-004A CSV-only fixed CORE vs CORE+STATS comparison; 2025 locked"
    requires_system_checks = []
    requires_migrations_checks = False

    def add_arguments(self, parser):
        parser.add_argument("--dataset", required=True)
        for name, value in BOUNDS.items():
            parser.add_argument("--" + name.replace("_", "-"), default=value, help="Fixed inclusive UTC date")
        parser.add_argument("--output", default="artifacts/ml/ml004a_core_vs_stats_validation.json")

    def handle(self, *args, **options):
        output = Path(options["output"])
        try:
            if output.suffix != ".json" or output.exists():
                raise ValueError("Output must be a new .json file; existing reports are not overwritten")
            report = compare(options["dataset"], **{n: options[n] for n in BOUNDS}, progress=self.stdout.write)
            write_report(report, output)
        except (ValueError, OSError) as exc:
            raise CommandError(str(exc)) from exc
        self.stdout.write(console_report(report))
        self.stdout.write(f"Report: {output}")
