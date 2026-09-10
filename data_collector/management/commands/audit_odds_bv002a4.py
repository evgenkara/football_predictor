"""Read-only quota/backlog/provenance evidence; never makes provider requests."""
import json
import re
from collections import Counter
from pathlib import Path

from django.core.management.base import BaseCommand
from django.db import connection, transaction
from django.utils import timezone

from data_collector.services.odds_diagnostics import audit_odds, backlog_metrics, exited_window_metrics, read_runs
from football.models import ExternalMatchId, ExternalSeasonId, RawMatchData
from predictions.models import ApiFootballOddsSnapshot


class Command(BaseCommand):
    help = __doc__

    def handle(self, *args, **options):
        errors = []
        for path in sorted(Path('logs').glob('*.log')):
            for line in path.open(errors='replace'):
                if not line.startswith('ODDS_RUN_JSON') and ('Odds snapshot provenance mismatch' in line or
                                                            re.search(r'Odds failed .*ValueError', line)):
                    errors.append(dict(log=str(path), message=line.strip()))
        fixture_ids = sorted({m.group(1) for e in errors
                              if (m := re.search(r'fixture=(\d+)', e['message']))})
        runs = read_runs('logs/api_football_odds_runs.jsonl')
        with transaction.atomic():
            if connection.vendor == 'postgresql':
                with connection.cursor() as cursor:
                    cursor.execute('SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY')
            cases = []
            for row in ApiFootballOddsSnapshot.objects.filter(fixture_id__in=fixture_ids).select_related(
                    'match', 'match__home_team', 'match__away_team', 'match__season'):
                match = row.match
                links = list(ExternalMatchId.objects.filter(match=match, provider='api_football').values('id', 'external_id'))
                raw = list(RawMatchData.objects.filter(match=match, provider='api_football', data_type='fixture').values(
                    'fetched_at', 'data'))
                identity_conflict = [i['external_id'] for i in links] != [row.fixture_id]
                cases.append(dict(snapshot_id=row.pk, match_id=match.pk, fixture_id=row.fixture_id,
                    mappings=links, stored_kickoff=row.kickoff, canonical_kickoff=match.start_timestamp,
                    match_updated_at=match.updated_at, season_id=match.season_id, season=str(match.season),
                    provider_season=list(ExternalSeasonId.objects.filter(season_id=match.season_id,
                                         provider='api_football').values_list('external_id', flat=True)),
                    home=match.home_team.name, away=match.away_team.name, captured_at=row.captured_at,
                    available=row.available, raw_odds=row.raw_data, retained_fixture_records=raw,
                    classification='C' if identity_conflict else 'F',
                    reason='Identity conflict' if identity_conflict else
                    'Stored versus canonical kickoff disagreement; empty original response has no provider schedule history. Reschedule is plausible, unproven. Validator remains fail closed.'))
            run_metrics = []
            for run in runs:
                summary = {k: v for k, v in run.items() if k not in ('candidate_evidence', 'exited_window')}
                summary['backlog'] = backlog_metrics(run.get('candidate_evidence', []), run['stop_reason'])
                summary['absent_candidates'] = sum(e['initial_state'] == 'absent' for e in run.get('candidate_evidence', []))
                summary['errors'] = [e for e in run.get('candidate_evidence', []) if e['outcome'] == 'error']
                run_metrics.append(summary)
            result = dict(as_of=timezone.now(), errors=errors, recurring_fixture_ids=fixture_ids,
                          error_counts=dict(Counter(re.search(r'fixture=(\d+)', e['message']).group(1)
                                            for e in errors if re.search(r'fixture=(\d+)', e['message']))),
                          cases=cases, audit=audit_odds(), runs=run_metrics,
                          exited_window=exited_window_metrics(runs), bv002b_decision='NO-GO')
        self.stdout.write(json.dumps(result, indent=2, default=str, sort_keys=True))
