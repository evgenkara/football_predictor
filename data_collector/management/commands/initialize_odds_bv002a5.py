"""Import retained run evidence into operational state; never modify snapshots."""
import json
from collections import defaultdict

from django.core.management.base import BaseCommand
from django.db import transaction
from django.utils import timezone
from django.utils.dateparse import parse_datetime

from data_collector.services.odds_diagnostics import read_runs, audit_odds
from predictions.models import ApiFootballOddsCollectionState, ApiFootballOddsSnapshot
from football.models import ExternalMatchId


class Command(BaseCommand):
    help = __doc__

    def add_arguments(self, parser):
        parser.add_argument('--run-log', default='logs/api_football_odds_runs.jsonl')

    @transaction.atomic
    def handle(self, *args, **options):
        evidence = defaultdict(list)
        for run in sorted(read_runs(options['run_log']), key=lambda r: r['started_at']):
            for item in run.get('candidate_evidence', []):
                evidence[item['match_id']].append((run, item))
        created = 0
        for mid, entries in evidence.items():
            first = entries[0][1]
            # Deleted matches cannot be reconstructed by creating synthetic fixtures.
            if not ExternalMatchId.objects.filter(match_id=mid, provider='api_football').exists():
                continue
            state, new = ApiFootballOddsCollectionState.objects.get_or_create(match_id=mid, defaults=dict(
                fixture_id=first['fixture_id'], selected_kickoff=parse_datetime(first['kickoff']),
                first_seen_at=parse_datetime(first['selected_at'])))
            if not new:  # Idempotent; never reset newer attempts or a quarantine.
                continue
            created += 1
            for run, item in entries:
                if item.get('coverage') is not None:
                    state.coverage_supported = item['coverage']
                if item.get('requests', 0):
                    # Completion is a conservative upper bound, not an exact HTTP timestamp.
                    at = parse_datetime(run['finished_at'])
                    state.first_attempted_at = state.first_attempted_at or at
                    state.last_attempt_at = at
                    state.attempts += 1
                    if item['outcome'] == 'still_empty' or (item['outcome'] == 'created' and not item.get('available')):
                        state.consecutive_empty += 1
                    else:
                        state.consecutive_empty = 0
            state.save()
        quarantined = 0
        for case in audit_odds()['anomalies']:
            if not set(case['issues']) & {'canonical_mapping', 'canonical_kickoff', 'raw_identity', 'raw_kickoff'}:
                continue
            row = ApiFootballOddsSnapshot.objects.get(pk=case['id'])
            state, _ = ApiFootballOddsCollectionState.objects.get_or_create(match_id=row.match_id, defaults=dict(
                fixture_id=row.fixture_id, selected_kickoff=row.kickoff, first_seen_at=timezone.now()))
            if not state.quarantined_at:
                state.quarantined_at = timezone.now()
                state.quarantine_reason = json.dumps(case, sort_keys=True)
                state.save(update_fields=['quarantined_at', 'quarantine_reason'])
                quarantined += 1
        self.stdout.write(json.dumps(dict(initialized=created, provenance_quarantined=quarantined)))
