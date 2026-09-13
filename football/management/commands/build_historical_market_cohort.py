"""Build a separate Football-Data historical cohort from local source/identity freezes."""
import json
from pathlib import Path
from django.core.management.base import BaseCommand, CommandError
from football.research.historical_markets.audit import build
from football.research.historical_markets.source import write_json


class Command(BaseCommand):
    help = __doc__

    def add_arguments(self, parser):
        parser.add_argument('--source-root', default='research/sources/football_data')
        parser.add_argument('--identities', default='research/output/hist1/identities.jsonl')
        parser.add_argument('--output', help='New immutable output directory (not required for --report-only)')
        parser.add_argument('--report-only', action='store_true', help='Read-only replay, no artifact writes')
        parser.add_argument('--only-files', nargs='+', help='Official discovery-relative paths for a bounded pilot')
        parser.add_argument('--measurements', help='Optional compact report destination outside the raw cache')

    def handle(self, *args, **options):
        try:
            if not options['output'] and not options['report_only']:
                raise ValueError('--output or --report-only required')
            if options['report_only'] and options['measurements']:
                raise ValueError('--report-only cannot write measurements')
            report=build(options['source_root'], options['identities'], options['output'] or '.',
                         options['only_files'], options['report_only'], progress=self.stdout.write)
            if options['measurements']: write_json(options['measurements'], report)
            self.stdout.write(json.dumps({k:report[k] for k in ('source_rows','source_files_processed','matching','clean_1x2_bookmaker_matches','readiness')},indent=2))
        except (ValueError,KeyError,OSError) as exc:
            raise CommandError(str(exc)) from exc
