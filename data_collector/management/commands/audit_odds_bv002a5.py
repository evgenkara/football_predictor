"""Read-only retry pressure, durable exit and quarantine diagnostics; no HTTP."""
import json
from collections import Counter, defaultdict

from django.core.management.base import BaseCommand, CommandError
from django.utils.dateparse import parse_datetime
from django.db import connection, transaction
from django.utils import timezone

from data_collector.services.odds_diagnostics import (
    read_runs, exited_window_metrics, audit_odds, a5_first_observation_gate, BV002A5_ACTIVATED_AT,
)
from predictions.models import ApiFootballOddsCollectionState


class Command(BaseCommand):
    help = __doc__

    def add_arguments(self, parser):
        parser.add_argument('--a5-activated-at', default=BV002A5_ACTIVATED_AT,
                            help='Timezone-aware first A5 deployment/collection timestamp')
        parser.add_argument('--run-log', default='logs/api_football_odds_runs.jsonl')

    def handle(self, *args, **options):
        activation = parse_datetime(options['a5_activated_at'])
        if activation is None or timezone.is_naive(activation):
            raise CommandError('--a5-activated-at must be a timezone-aware ISO timestamp')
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
            now = timezone.now()
            exits = exited_window_metrics(runs, now, activated_at=activation)
            result = dict(as_of=now, buckets=dict(buckets), attempts=dict(attempts),
                state=list(ApiFootballOddsCollectionState.objects.values()),
                exited_window=exits, audit=audit_odds(),
                bv002b_decision=a5_first_observation_gate(exits),
                decision_scope='first-observation cohort gate only; production closure and integrity: docs/value/bv002a_final_closure.md')
        self.stdout.write(json.dumps(result, default=str, sort_keys=True, indent=2))
