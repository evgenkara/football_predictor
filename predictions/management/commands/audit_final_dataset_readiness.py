"""Blind, read-only ML-006B gate; production environment must be supplied externally."""
import json
from pathlib import Path

from django.conf import settings
from django.core.management.base import BaseCommand, CommandError
from django.core.serializers.json import DjangoJSONEncoder

from predictions.services.final_dataset_readiness import CURSOR_KEY, FinalDatasetReadinessAudit


class Command(BaseCommand):
    help = 'Audit frozen final dataset readiness without building data or evaluating 2025'
    requires_system_checks = []
    requires_migrations_checks = False

    def add_arguments(self, parser):
        parser.add_argument('--cursor-key', default=CURSOR_KEY)
        parser.add_argument('--output', default='artifacts/ml/ml006b_final_dataset_readiness.json')

    def handle(self, *args, **options):
        try:
            report = FinalDatasetReadinessAudit(cursor_key=options['cursor_key']).run()
        except ValueError:
            raise CommandError('Audit requires an independent read-only PostgreSQL connection or test settings') from None
        path = Path(options['output'])
        if not path.is_absolute():
            path = Path(settings.BASE_DIR) / path
        path = path.resolve()
        root = (Path(settings.BASE_DIR) / 'artifacts/ml').resolve()
        if not path.is_relative_to(root) or path.suffix != '.json' or path == root:
            raise CommandError('Report output must be a JSON file under artifacts/ml')
        # Do not allow the report option to overwrite a freeze/evidence/other artifact.
        if path.name != 'ml006b_final_dataset_readiness.json':
            raise CommandError('Report filename must be ml006b_final_dataset_readiness.json')
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(report, cls=DjangoJSONEncoder, indent=2, allow_nan=False) + '\n', encoding='utf-8')
        dump = lambda value: json.dumps(value, cls=DjangoJSONEncoder, sort_keys=True)
        self.stdout.write('MAGICSCORE FINAL DATASET READINESS')
        self.stdout.write('PROTOCOL: ' + ('verified' if report['protocol']['verified'] else 'drift'))
        for name, title in (('historical_backfill', 'HISTORICAL BACKFILL'), ('database_inventory', 'DATABASE'),
                            ('train_inventory', 'TRAIN INVENTORY 2020-2024'),
                            ('final_holdout_inventory', '2025 BLIND INVENTORY')):
            self.stdout.write(title + ': ' + dump(report.get(name, {'unavailable': True})))
        self.stdout.write('NORMALIZATION: ' + dump(report.get('normalization', {}).get('normalization', {})))
        self.stdout.write('DATA QUALITY: ' + dump(dict(blockers=report['blockers'], warnings=report['warnings'], unavailable=report['unavailable'])))
        self.stdout.write('SNAPSHOT MUTATION RISK: ' + dump(report['snapshot_mutation_risk']))
        self.stdout.write('VERDICT: ' + report['verdict'])
        self.stdout.write('Report: ' + str(path))
