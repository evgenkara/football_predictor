"""Read-only retry pressure, durable exit and quarantine diagnostics; no HTTP."""
import json
from collections import Counter, defaultdict

from django.core.management.base import BaseCommand
from django.db import connection, transaction
from django.utils import timezone

from data_collector.services.odds_diagnostics import read_runs, exited_window_metrics, audit_odds
from predictions.models import ApiFootballOddsCollectionState


class Command(BaseCommand):
    help = __doc__

    def add_arguments(self, parser):
        parser.add_argument('--run-log', default='logs/api_football_odds_runs.jsonl')

    def handle(self, *args, **options):
        runs = read_runs(options['run_log'])
        attempts = defaultdict(list)
        buckets = defaultdict(Counter)
        for run in sorted(runs, key=lambda r: r['started_at']):
            for e in run.get('candidate_evidence', []):
                if e.get('initial_state') != 'unavailable' or not e.get('requests'):
                    continue
                h = e['hours_to_kickoff']
                bucket = next((f'{lo}-{hi}' for lo, hi in ((6, 8), (8, 12), (12, 18), (18, 24), (24, 30))
                               if lo <= h < hi or h == hi == 30), 'outside')
                buckets[bucket][e['outcome']] += 1
                attempts[e['fixture_id']].append(dict(at=run['finished_at'], hours=h,
                    outcome=e['outcome'], requests=e['requests']))
        with transaction.atomic():
            if connection.vendor == 'postgresql':
                with connection.cursor() as cursor:
                    cursor.execute('SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY')
            result = dict(as_of=timezone.now(), buckets=dict(buckets), attempts=dict(attempts),
                state=list(ApiFootballOddsCollectionState.objects.values()),
                exited_window=exited_window_metrics(runs), audit=audit_odds(), bv002b_decision='NO-GO')
        self.stdout.write(json.dumps(result, default=str, sort_keys=True, indent=2))
