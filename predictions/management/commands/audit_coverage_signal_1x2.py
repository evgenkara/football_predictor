from pathlib import Path

from django.core.management.base import BaseCommand, CommandError

from predictions.services.coverage_signal_audit import compare
from predictions.services.global_1x2_baseline import write_report


class Command(BaseCommand):
    help = 'ML-004C CSV-only coverage audit; fixed Logistic protocol, 2025 locked'
    requires_system_checks = []
    requires_migrations_checks = False

    def add_arguments(self, parser):
        parser.add_argument('--dataset', required=True)
        parser.add_argument('--output', default='artifacts/ml/ml004c_coverage_signal_audit.json')

    def handle(self, *args, **options):
        output = Path(options['output'])
        try:
            if output.suffix != '.json' or output.exists():
                raise ValueError('Output must be a new .json file; existing reports are not overwritten')
            report = compare(options['dataset'], progress=self.stdout.write)
            write_report(report, output)
        except (ValueError, OSError) as exc:
            raise CommandError(str(exc)) from exc
        self.stdout.write(report['status'])
        for name, model in report['models'].items():
            self.stdout.write(f'{name}: features={model["feature_count"]}, accuracy={model["accuracy"]:.6f}, fixed075={report["fixed_075"][name]}')
        self.stdout.write(f'Report: {output}')
