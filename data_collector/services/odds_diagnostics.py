"""Read-only snapshot metrics and a small append-only operational run journal."""
import json
from collections import Counter
from datetime import timedelta, timezone as dt_timezone
from pathlib import Path

from django.db.models import Count, Q
from django.utils import timezone

from football.models import ExternalMatchId
from predictions.models import ApiFootballOddsSnapshot, ApiFootballOddsCollectionState


def odds_metrics(now=None):
    now = now or timezone.now()
    qs = ApiFootballOddsSnapshot.objects.all()
    live = Q(match__start_timestamp__gte=now + timedelta(hours=6),
             match__start_timestamp__lte=now + timedelta(hours=30))
    counts = qs.aggregate(total=Count('pk'), available_count=Count('pk', filter=Q(available=True)),
                          live_candidate_unavailable=Count('pk', filter=live & Q(available=False)))
    counts['available'] = counts.pop('available_count')
    counts['unavailable'] = counts['total'] - counts['available']
    counts['availability_pct'] = 100 * counts['available'] / counts['total'] if counts['total'] else None
    counts['unavailable_passed'] = qs.filter(available=False, match__start_timestamp__lte=now).count()
    counts['unavailable_future_outside'] = counts['unavailable'] - counts['unavailable_passed'] - counts['live_candidate_unavailable']
    counts['as_of'] = now.isoformat()
    counts['historical_promotions'] = None  # Snapshot rows do not retain attempt history.
    buckets = {}
    for name, lower, upper in [('6-12', 6, 12), ('12-18', 12, 18), ('18-24', 18, 24), ('24-30', 24, 30)]:
        bucket = qs.filter(hours_to_kickoff__gte=lower)
        bucket = bucket.filter(hours_to_kickoff__lte=upper) if upper == 30 else bucket.filter(hours_to_kickoff__lt=upper)
        n = bucket.count()
        a = bucket.filter(available=True).count()
        buckets[name] = {'total': n, 'available': a, 'availability_pct': 100*a/n if n else None}
    counts['capture_hours_buckets'] = buckets
    return counts


def audit_odds():
    """Inspect stored provenance, including raw pages; never repair observations."""
    from data_collector.api_football.prospective import count_odds
    from django.utils.dateparse import parse_datetime

    qs = ApiFootballOddsSnapshot.objects.select_related('match')
    mappings = {}
    for match_id, fixture_id in ExternalMatchId.objects.filter(
        provider='api_football', match_id__in=qs.values('match_id')
    ).values_list('match_id', 'external_id'):
        mappings.setdefault(match_id, []).append(fixture_id)
    anomalies = []
    distributions = {key: Counter() for key in ('capture_date', 'bookmaker_count', 'bet_count')}
    hours = []
    captures = []
    for row in qs.iterator(chunk_size=100):
        issues = []
        if mappings.get(row.match_id) != [row.fixture_id]:
            issues.append('canonical_mapping')
        if row.kickoff != row.match.start_timestamp:
            issues.append('canonical_kickoff')
        if row.captured_at >= row.kickoff:
            issues.append('capture_cutoff')
        if abs(row.hours_to_kickoff - (row.kickoff-row.captured_at).total_seconds()/3600) > 1e-6:
            issues.append('hours')
        try:
            pages = row.raw_data.get('pages', [row.raw_data])
            raw_rows = [item for page in pages for item in page['response']]
            for number, page in enumerate(pages, 1):
                paging = page.get('paging') or {}
                if int(paging.get('current') or 1) != number or int(paging.get('total') or 1) != len(pages):
                    issues.append('incomplete_pagination')
            if bool(raw_rows) != row.available or count_odds(raw_rows) != (row.bookmaker_count, row.bet_count):
                issues.append('raw_counts')
            for item in raw_rows:
                fixture = item.get('fixture') or {}
                if fixture.get('id') is not None and str(fixture['id']) != row.fixture_id:
                    issues.append('raw_identity')
                if fixture.get('date') is not None and parse_datetime(fixture['date']) != row.kickoff:
                    issues.append('raw_kickoff')
        except (TypeError, ValueError, KeyError, AttributeError):
            issues.append('malformed_raw')
        if issues:
            anomalies.append({'id': row.pk, 'fixture': row.fixture_id, 'available': row.available,
                              'issues': sorted(set(issues)), 'stored_kickoff': row.kickoff.isoformat(),
                              'canonical_kickoff': row.match.start_timestamp.isoformat()})
        if row.available:
            distributions['capture_date'][row.captured_at.date().isoformat()] += 1
            distributions['bookmaker_count'][row.bookmaker_count] += 1
            distributions['bet_count'][row.bet_count] += 1
            hours.append(row.hours_to_kickoff)
            captures.append(row.captured_at.isoformat())
    duplicates = {}
    for field in ('match_id', 'fixture_id'):
        duplicates[field] = list(qs.order_by().values(field, 'snapshot_label').annotate(n=Count('pk')).filter(n__gt=1))
    return {'quarantine': list(ApiFootballOddsCollectionState.objects.filter(quarantined_at__isnull=False).values(
                'match_id', 'fixture_id', 'quarantine_reason')), 'anomalies': anomalies, 'duplicate_groups': duplicates,
            'available_distributions': {k: dict(sorted(v.items())) for k, v in distributions.items()},
            'available_hours_range': [min(hours), max(hours)] if hours else None,
            'available_capture_range': [min(captures), max(captures)] if captures else None}


def read_runs(path):
    if not Path(path).exists():
        return []
    # Fail closed on corruption: do not silently discard recorded quota state.
    return [json.loads(line) for line in Path(path).read_text().splitlines() if line.strip()]


def known_exhausted_quota(runs, reserve, now=None):
    day = (now or timezone.now()).astimezone(dt_timezone.utc).date().isoformat()
    values = [r['daily_remaining'] for r in runs
              if r['finished_at'][:10] == day and r.get('daily_remaining') is not None
              and r['daily_remaining'] <= reserve]
    return min(values) if values else None


def journal_totals(runs):
    keys = ('candidates', 'created', 'available', 'empty_observations', 'retry_candidates',
            'retry_attempted', 'retry_promoted', 'retry_still_empty',
            'successful_existing_skipped', 'api_requests')
    return {'runs': len(runs), **{k: sum(r.get(k, 0) for r in runs) for k in keys}}


def backlog_metrics(evidence, stop_reason):
    """Pending excludes terminal success and known unsupported coverage.

    Quarantine is excluded. Unknown coverage and ordinary errors remain pending.
    Before/after refer to this fixed candidate manifest, not moving clock windows.
    """
    pending = [e for e in evidence if e['initial_state'] != 'available' and e['coverage'] is not False and e['outcome'] != 'quarantine']
    after = [e for e in pending if not e.get('available', False)]

    def counts(items):
        buckets = {f'{low}-{high}': sum(low <= e['hours_to_kickoff'] < high or
                    e['hours_to_kickoff'] == high == 30 for e in items)
                   for low, high in ((6, 8), (8, 12), (12, 18), (18, 24), (24, 30))}
        return dict(total=len(items), absent_pending=sum(e['initial_state'] == 'absent' and
                    not e.get('snapshot_id') for e in items),
                    retryable_pending=sum(e['initial_state'] == 'unavailable' or
                    bool(e.get('snapshot_id')) for e in items), urgent_pending=buckets['6-8'],
                    urgency_buckets=buckets)

    before = [dict(e, snapshot_id=None) for e in pending]
    return dict(total_candidates=len(evidence),
                terminal_successful=sum(e['initial_state'] == 'available' for e in evidence),
                coverage_skipped=sum(e['coverage'] is False for e in evidence),
                coverage_unknown=sum(e['coverage'] is None for e in pending),
                before=counts(before), after=counts(after),
                attempted_this_run=sum(e['requests'] > 0 for e in evidence),
                unattempted_max_requests=sum(e['requests'] == 0 and
                    e['outcome'] in ('not_attempted', 'interrupted', 'class_budget') for e in pending)
                    if stop_reason == 'max_requests' else 0)


BV002A5_ACTIVATED_AT = "2026-09-12T05:52:52.742979+00:00"


def exited_window_metrics(runs, now=None, activated_at=None):
    """Frozen durable selections plus legacy journals; uncertain intent stays explicit."""
    from django.utils.dateparse import parse_datetime
    now = now or timezone.now()
    latest = {e['match_id']: e for run in sorted(runs, key=lambda r: r['started_at'])
              for e in run.get('candidate_evidence', [])}
    candidates = [e for e in latest.values() if parse_datetime(e['kickoff']) < now + timedelta(hours=6)]
    snapshots = dict(ApiFootballOddsSnapshot.objects.filter(match_id__in=[e['match_id'] for e in candidates],
                     snapshot_label='T24').values_list('match_id', 'available'))
    missing = [e for e in candidates if not snapshots.get(e['match_id'], False)]
    states = {s.match_id: s for s in ApiFootballOddsCollectionState.objects.filter(
        selected_kickoff__lt=now + timedelta(hours=6))}
    # Include durable selections lost from a crashed or rotated run journal.
    all_snapshots = dict(ApiFootballOddsSnapshot.objects.filter(match_id__in=states,
                         snapshot_label='T24').values_list('match_id', 'available'))
    manifested_attempts = {e['match_id'] for r in runs for e in r.get('candidate_evidence', [])
                          if e.get('requests', 0) > 0}
    activated_at = activated_at or parse_datetime(BV002A5_ACTIVATED_AT)
    # Include carried backlog actually selected under A5, not just newly discovered
    # matches. Durable new selections survive missing/crashed journal entries.
    post_ids = {e['match_id'] for r in runs
                if activated_at <= parse_datetime(r['started_at']) <= now
                for e in r.get('candidate_evidence', [])}
    post_ids.update(mid for mid, state in states.items()
                    if activated_at <= state.first_seen_at <= now)
    categories = Counter()
    details = []
    for mid in set(states) | {e['match_id'] for e in candidates}:
        state = states.get(mid)
        available = all_snapshots.get(mid, snapshots.get(mid))
        category = None
        if state and state.quarantined_at:
            category = 'exited_window_after_provenance_quarantine'
        elif available is True:
            category = 'available'
        elif available is False:
            category = 'exited_window_with_only_empty_observation'
        elif mid in manifested_attempts or (state and state.first_attempted_at):
            category = 'exited_window_attempted_without_snapshot'
        elif state and state.attempt_started_at:
            category = 'exited_window_attempt_status_unknown'
        elif state and state.coverage_supported is False:
            category = 'exited_window_unsupported_without_attempt'
        else:
            category = 'exited_window_without_first_observation'
        if category != 'available':
            categories[category] += 1
        details.append(dict(match_id=mid, fixture_id=state.fixture_id if state else latest[mid]['fixture_id'],
                            category=category, cohort='post_a5' if mid in post_ids else 'legacy'))
    for key in ('exited_window_after_provenance_quarantine', 'exited_window_with_only_empty_observation',
                'exited_window_without_first_observation', 'exited_window_attempted_without_snapshot',
                'exited_window_attempt_status_unknown', 'exited_window_unsupported_without_attempt'):
        categories.setdefault(key, 0)
    cohorts = {}
    for name in ('legacy', 'post_a5'):
        selected = [d for d in details if d['cohort'] == name]
        counts = Counter(d['category'] for d in selected)
        cohorts[name] = dict(exited_total=len(selected), available=counts['available'],
                            **{key: counts[key] for key in categories})
    return dict(**categories, cohorts=cohorts, exit_details=sorted(details, key=lambda d: d['match_id']),
                activated_at=activated_at.isoformat(),
                historical_without_first_observation=categories['exited_window_without_first_observation'],
                post_a5_without_first_observation=cohorts['post_a5']['exited_window_without_first_observation'],
                cohort='latest recorded candidate per match; frozen kickoff; cumulative journal',
                exited_without_success=len(missing),
                coverage_unsupported=sum(e['coverage'] is False for e in missing),
                absent=sum(e['match_id'] not in snapshots for e in missing),
                unavailable=sum(e['match_id'] in snapshots for e in missing),
                fixture_ids=[e['fixture_id'] for e in missing])


def research_odds_candidates():
    """Quarantine exclusion boundary; callers must also apply the full raw audit.

    This is not BV-002B dataset construction or a declaration of research validity.
    """
    quarantined = ApiFootballOddsCollectionState.objects.filter(quarantined_at__isnull=False).values('match_id')
    return ApiFootballOddsSnapshot.objects.filter(available=True).exclude(match_id__in=quarantined)


def a5_first_observation_gate(exits):
    """Cohort starvation gate only; production/integrity sign-off remains separate.

    Current classifications are not a monotonic event ledger. Keep run exports
    and fixture-level membership to explain later evidence/reclassification.
    Empty/quarantined/unsupported outcomes are explicit research exclusions.
    """
    post = exits['cohorts']['post_a5']
    failures = ('exited_window_without_first_observation',
                'exited_window_attempted_without_snapshot', 'exited_window_attempt_status_unknown')
    return 'GO' if post['exited_total'] > 0 and not any(post[k] for k in failures) else 'NO-GO'
