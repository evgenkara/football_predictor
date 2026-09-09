"""Read-only snapshot metrics and a small append-only operational run journal."""
import json
from collections import Counter
from datetime import timedelta, timezone as dt_timezone
from pathlib import Path

from django.db.models import Count, Q
from django.utils import timezone

from football.models import ExternalMatchId
from predictions.models import ApiFootballOddsSnapshot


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
    return {'anomalies': anomalies, 'duplicate_groups': duplicates,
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
