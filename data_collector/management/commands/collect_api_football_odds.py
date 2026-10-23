import json
from pathlib import Path

from django.core.management.base import CommandError
from django.utils import timezone

from data_collector.management.commands._prospective_context import ProspectiveContextCommand
from data_collector.services.odds_diagnostics import read_runs, known_exhausted_quota, exited_window_metrics


class Command(ProspectiveContextCommand):
    help = 'Capture prospective API-Football pre-match odds in the operational T24 window.'
    kind = 'odds'
    title = 'API-FOOTBALL ODDS RESULT'

    def add_arguments(self, parser):
        super().add_arguments(parser)
        parser.add_argument('--run-log', help='Append timestamped JSONL results; retain same-day exhausted quota.')
        parser.add_argument('--initial-daily-remaining', type=int,
                            help='Conservative known quota ceiling for bounded verification.')
        parser.add_argument('--skip-research-archive', action='store_true',
                            help='Do not run optional full-history SQLite research replay during bounded scheduled capture.')

    def handle(self, *args, **options):
        self.started_at = timezone.now().isoformat()
        self.run_log = options['run_log']
        self.skip_research_archive = bool(options['skip_research_archive'])
        self.initial_remaining = options['initial_daily_remaining']
        if self.initial_remaining is not None and self.initial_remaining < 0:
            raise CommandError('--initial-daily-remaining must be >= 0')
        if self.run_log:
            path = Path(self.run_log)
            path.parent.mkdir(parents=True, exist_ok=True)
            exhausted = known_exhausted_quota(read_runs(path), options['daily_reserve'])
            if exhausted is not None:
                self.initial_remaining = min(self.initial_remaining, exhausted) if self.initial_remaining is not None else exhausted
            # Check writability before spending quota.
            with path.open('a'):
                pass
        return super().handle(*args, **options)

    def _prepare_collector(self, collector):
        known = collector.client.daily_remaining
        if known is not None:
            self.initial_remaining = min(known, self.initial_remaining) if self.initial_remaining is not None else known
        collector.client.daily_remaining = self.initial_remaining

    def _write_result(self, result):
        super()._write_result(result)
        record = dict(result, started_at=self.started_at, finished_at=timezone.now().isoformat(),
                      daily_remaining_before=self.initial_remaining,
                      empty_observations=result['empty'] + result['retry_still_empty'])
        if self.run_log:
            record["exited_window"] = exited_window_metrics(read_runs(self.run_log) + [record])
        self.stdout.write('ODDS_RUN_JSON ' + json.dumps(record, sort_keys=True))
        if self.run_log:
            with Path(self.run_log).open('a') as journal:
                journal.write(json.dumps(record, sort_keys=True) + '\n')
        # Archive the already persisted T24 payload. No provider request is
        # made here, and an archive failure must never retry the odds fetch.
        archive_dir = Path('artifacts/model_arena/odds_microstructure_v1')
        if getattr(self, 'skip_research_archive', False):
            self.stdout.write('ODDS_MICROSTRUCTURE_ARCHIVE=DEFERRED_FOR_SCHEDULED_CAPTURE')
        elif (archive_dir / 'freeze.json').exists():
            try:
                from predictions.services.model_arena.odds_microstructure import archive_new_snapshots
                archive_result = archive_new_snapshots(archive_dir)
                self.stdout.write('ODDS_MICROSTRUCTURE_ARCHIVE ' + json.dumps(archive_result, sort_keys=True))
            except Exception as exc:
                self.stderr.write('ODDS_MICROSTRUCTURE_ARCHIVE_FAILED ' + str(exc))
