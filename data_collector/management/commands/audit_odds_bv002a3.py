"""Read-only BV-002A3 evidence export. No provider client or snapshot writes."""
import hashlib
import json
from collections import Counter
from datetime import timedelta
from pathlib import Path

from django.core.management.base import BaseCommand
from django.db import connection, transaction
from django.utils import timezone
from django.utils.dateparse import parse_datetime

from football.models import ExternalMatchId, ExternalSeasonId, RawMatchData, Season
from predictions.models import ApiFootballOddsSnapshot
from data_collector.services.odds_diagnostics import audit_odds, read_runs


CUTOFF = parse_datetime('2026-09-09T15:09:22+00:00')  # BV-002A2 commit


def delta_bucket(seconds):
    for limit, label in ((300, '<=5m'), (3600, '5-60m'), (21600, '1-6h'), (86400, '6-24h')):
        if seconds <= limit:
            return label
    return '>24h'


def horizon(hours):
    for low, high in ((6, 12), (12, 18), (18, 24), (24, 30)):
        if low <= hours < high or hours == high == 30:
            return f'{low}-{high}'
    return 'outside'


def classify(issues, stored, canonical, captured, raw_dates, latest_fixture, fetched):
    if set(issues) & {'canonical_mapping', 'raw_identity'}:
        return 'B', 'Explicit fixture identity/mapping disagreement.'
    # Require an earlier provider kickoff and a later provider record agreeing
    # with canonical. updated_at alone does not establish a schedule history.
    if (stored != canonical and raw_dates and all(d == stored for d in raw_dates)
            and str(latest_fixture.get('date')) == canonical.isoformat()
            and fetched and fetched > captured):
        return 'A', 'Earlier odds kickoff agrees with stored; later provider fixture agrees with canonical. Schedule change is most consistent, not proven.'
    return 'C', 'Insufficient timestamped provider schedule history to establish cause.'


def cohort_metrics(runs):
    """Unique fixtures first seen without a snapshot in recorded corrected runs."""
    members = {}
    for run in sorted(runs, key=lambda r: r['started_at']):
        for item in run.get('candidate_evidence', []):
            key = item['match_id']
            if key not in members and item['initial_state'] == 'absent':
                members[key] = dict(item, attempted=False, snapshot_created=False, available=False)
            if key in members:
                member = members[key]
                member['attempted'] |= item['requests'] > 0
                member['snapshot_created'] |= item['outcome'] == 'created'
                member['available'] |= item.get('available', False)
                for field in ('bookmaker_count', 'bet_count'):
                    if field in item:
                        member[field] = item[field]

    def metrics(items):
        attempted = sum(i['attempted'] for i in items)
        available = sum(i['available'] for i in items)
        created = sum(i['snapshot_created'] for i in items)
        return dict(eligible_fixtures=len(items), attempted_fixtures=attempted,
                    snapshots_created=created, available=available, unavailable=created-available,
                    no_snapshot=len(items)-created, not_attempted=len(items)-attempted,
                    availability_among_attempted=available/attempted if attempted else None,
                    coverage_among_eligible=available/len(items) if items else None)

    values = list(members.values())
    result = metrics(values)
    result['by_season_horizon'] = {
        key: metrics([i for i in values if f"{i['season_id']} / {horizon(i['hours_to_kickoff'])}" == key])
        for key in sorted({f"{i['season_id']} / {horizon(i['hours_to_kickoff'])}" for i in values})}
    for field in ('bookmaker_count', 'bet_count'):
        result[field] = dict(Counter(i[field] for i in values if field in i))
    result['members'] = values
    result['unmanifested_runs'] = sum('candidate_evidence' not in r for r in runs)
    return result


class Command(BaseCommand):
    help = __doc__

    def add_arguments(self, parser):
        parser.add_argument('--baseline', default='docs/value/bv002a2_measurements_20260909.json')
        parser.add_argument('--run-log', default='logs/api_football_odds_runs.jsonl')

    def handle(self, *args, **options):
        baseline = json.loads(Path(options['baseline']).read_text())
        runs = read_runs(options['run_log'])
        with transaction.atomic():
            if connection.vendor == 'postgresql':
                with connection.cursor() as cursor:
                    cursor.execute('SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY')
            result = self.measure(baseline, runs)
        self.stdout.write(json.dumps(result, indent=2, default=str, sort_keys=True))

    def measure(self, baseline, runs):
        now = timezone.now()
        rows = list(ApiFootballOddsSnapshot.objects.select_related('match', 'match__tournament').order_by('pk'))
        audit = audit_odds()
        by_id = {r.pk: r for r in rows}
        issues = {r['id']: r['issues'] for r in audit['anomalies']}
        flagged = baseline['initial_reconciliation']['audit']['anomalies']
        raw = {r.match_id: r for r in RawMatchData.objects.filter(
            provider='api_football', data_type='fixture', match_id__in=[by_id[a['id']].match_id for a in flagged])}
        cases = []
        for original in flagged:
            row = by_id[original['id']]
            pages = row.raw_data.get('pages', [row.raw_data])
            dates = [parse_datetime(item['fixture']['date']) for page in pages for item in page.get('response', [])
                     if (item.get('fixture') or {}).get('date')]
            latest = raw.get(row.match_id)
            data = latest.data if latest else {}
            fixture = data.get('fixture', {})
            if not fixture and isinstance(data.get('response'), list) and data['response']:
                fixture = data['response'][0].get('fixture', {})
            # Normalize equivalent UTC offset strings for classification.
            if fixture.get('date'):
                fixture = dict(fixture, date=parse_datetime(fixture['date']).isoformat())
            category, reason = classify(issues.get(row.pk, []), row.kickoff, row.match.start_timestamp,
                                        row.captured_at, dates, fixture, latest.fetched_at if latest else None)
            delta = abs((row.kickoff-row.match.start_timestamp).total_seconds())
            cases.append(dict(snapshot_id=row.pk, match_id=row.match_id, fixture_id=row.fixture_id,
                              stored_kickoff=row.kickoff, canonical_kickoff=row.match.start_timestamp,
                              absolute_delta_seconds=delta, delta_bucket=delta_bucket(delta),
                              raw_kickoffs=dates, raw_absolute_deltas_seconds=[abs((d-row.kickoff).total_seconds()) for d in dates],
                              available=row.available, captured_at=row.captured_at, hours_to_kickoff=row.hours_to_kickoff,
                              match_status=row.match.status, match_updated_at=row.match.updated_at,
                              provider_fixture=fixture, provider_fetched_at=latest.fetched_at if latest else None,
                              original_issues=original['issues'], current_issues=issues.get(row.pk, []),
                              classification=category, reason=reason))
        links = list(ExternalMatchId.objects.filter(provider='api_football',
                     match__start_timestamp__gte=now+timedelta(hours=6),
                     match__start_timestamp__lte=now+timedelta(hours=30)).select_related('match', 'match__tournament'))
        snapshots = {r.match_id: r for r in rows if r.snapshot_label == 'T24'}
        candidates = []
        for link in links:
            row = snapshots.get(link.match_id)
            candidates.append(dict(match_id=link.match_id, fixture_id=link.external_id,
                                   league=link.match.tournament.name, kickoff=link.match.start_timestamp,
                                   horizon=horizon((link.match.start_timestamp-now).total_seconds()/3600),
                                   state='available' if row and row.available else 'retry' if row else 'no_snapshot'))
        # A2 did not retain the 16 IDs. Reconstruct using its final canonical window
        # and pre-cutoff retained placeholders; explicitly not an attempt history.
        at = parse_datetime(baseline['final_reconciliation']['as_of'])
        retries = []
        for row in rows:
            if row.captured_at < CUTOFF and not row.available and at+timedelta(hours=6) <= row.match.start_timestamp <= at+timedelta(hours=30):
                retries.append(dict(snapshot_id=row.pk, match_id=row.match_id, fixture_id=row.fixture_id,
                                    kickoff=row.match.start_timestamp, available=row.available,
                                    outcome='left_window_without_success' if row.match.start_timestamp < now+timedelta(hours=6) else 'still_empty_in_window',
                                    error_evidence=None))
        new = [r for r in rows if r.captured_at >= CUTOFF]
        manifests = {str(r.pk): hashlib.sha256(json.dumps(
            {f.attname: getattr(r, f.attname) for f in r._meta.concrete_fields},
            sort_keys=True, default=str).encode()).hexdigest() for r in rows}
        season_ids = {e['season_id'] for r in runs for e in r.get('candidate_evidence', [])}
        season_names = {r.pk: r.tournament.name for r in Season.objects.filter(pk__in=season_ids).select_related('tournament')}
        season_provider_ids = dict(ExternalSeasonId.objects.filter(provider='api_football', season_id__in=season_ids).values_list('season_id', 'external_id'))
        return dict(as_of=now, cutoff=CUTOFF, baseline_commit='05c2330', runs=runs,
                    seasons={pk: dict(league=name, provider_league_season=season_provider_ids.get(pk)) for pk, name in season_names.items()},
                    post_a2_runs=[r for r in runs if parse_datetime(r['started_at']) >= CUTOFF],
                    total_snapshots=len(rows), available=sum(r.available for r in rows),
                    current_candidates=candidates, candidate_counts=dict(Counter(r['state'] for r in candidates)),
                    candidate_league_horizon=dict(Counter(f"{r['league']} / {r['horizon']} / {r['state']}" for r in candidates)),
                    retry16_reconstruction=retries,
                    retry16_limitation='A2 retained aggregate only; current canonical window reconstruction cannot identify promoted or rescheduled members after mutations.',
                    kickoff_cases=cases, classification_counts=dict(Counter(r['classification'] for r in cases)),
                    delta_buckets=dict(Counter(r['delta_bucket'] for r in cases)),
                    new_retained_observations=len(new), new_available=sum(r.available for r in new),
                    new_anomalies=[a for a in audit['anomalies'] if a['id'] in {r.pk for r in new}],
                    duplicate_groups=audit['duplicate_groups'], snapshot_sha256=manifests,
                    cohort=cohort_metrics([r for r in runs if parse_datetime(r['started_at']) >= CUTOFF]),
                    bv002b_decision='NO-GO')
