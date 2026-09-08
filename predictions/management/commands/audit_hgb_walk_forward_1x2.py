from pathlib import Path

from django.core.management.base import BaseCommand, CommandError

from predictions.services.global_1x2_baseline import write_report
from predictions.services.hgb_walk_forward_robustness import compare, console_report


class Command(BaseCommand):
    help = 'ML-005B frozen HGB COMPACT walk-forward robustness, CSV only, 2025 locked'
    requires_system_checks = []
    requires_migrations_checks = False

    def add_arguments(self, parser):
        parser.add_argument('--dataset', required=True)
        parser.add_argument('--output', default='artifacts/ml/ml005b_hgb_walk_forward_robustness.json')

    def handle(self, *args, **options):
        output = Path(options['output'])
        def progress(message):
            self.stdout.write(message)
            self.stdout.flush()
        try:
            if output.suffix != '.json' or output.exists():
                raise ValueError('Output must be a new .json file; existing reports are not overwritten')
            report = compare(options['dataset'], progress=progress)
            write_report(report, output)
        except (ValueError, OSError) as exc:
            raise CommandError(str(exc)) from exc
        self.stdout.write(console_report(report))
        self.stdout.write(f'Report: {output}')
