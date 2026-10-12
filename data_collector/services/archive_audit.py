"""Local, read-only archive closure evidence. Endpoint rows are stored envelopes."""
from datetime import datetime, time, timedelta, timezone as dt_timezone
import json
from pathlib import Path

from django.conf import settings
from django.db import connection, transaction
from django.db.models import Count, Q
from django.utils import timezone

from data_collector.api_football.archive_policy import (
    BUDGETS, BUDGET_MODE, CURSOR_KEY, HISTORICAL_MODE, POLICY_VERSION,
    RAW_TYPES, completion_blockers,
)
from data_collector.models import ApiFootballHistoricalCursor
from football.models import ExternalMatchId, ExternalTeamId, MatchStatistics, RawMatchData


def read_quota(path=None, now=None):
    """No ledger initialization, locking or writes from reporting."""
    now = now or timezone.now()
    path = Path(path or settings.BASE_DIR / 'logs/api_football_quota.json')
    try:
        state = json.loads(path.read_text())
        day = now.astimezone(dt_timezone.utc).date().isoformat()
        if state['day'] < day:
            return dict(day=day, used={}, remaining=None, remaining_unverified_after_reset=True)
        if state['day'] != day or not isinstance(state['used'], dict):
            raise ValueError('Invalid date or counters')
        if any(type(n) is not int or n < 0 for n in state['used'].values()):
            raise ValueError('Invalid counts')
        return state
    except (OSError, ValueError, KeyError, TypeError):
        return dict(day=None, used={}, remaining=None, unavailable=True)


def status_lines(cursor, report_path=None):
    blockers = completion_blockers(cursor)
    quota = read_quota()
    used = quota['used']
    report_path = Path(report_path or settings.BASE_DIR / 'logs/api_football_archive_closure.json')
    backlog = 'unknown; run audit_api_football_archive'
    try:
        report = json.loads(report_path.read_text())
        if report['cursor']['completed_at'] == cursor.completed_at.isoformat():
            backlog = f"{report['repair_backlog']} (audited {report['as_of']})"
    except (OSError, ValueError, KeyError, TypeError, AttributeError):
        pass
    unavailable = quota.get('unavailable', False)
    return [
        'Historical archive: ' + ('COMPLETE' if not blockers else 'NOT VERIFIED'),
        f'Historical mode: {HISTORICAL_MODE}',
        f'Historical budget mode: {BUDGET_MODE}',
        'Backfill requests today: ' + ('unknown' if unavailable else str(used.get('historical', 0))),
        'Historical repair requests today: ' + ('unknown' if unavailable else str(used.get('historical_repair', 0))),
        f'Repair backlog: {backlog}',
    ]


def classify_normalization_error(raw, team_mappings, start, end):
    match = raw.match
    blocks = raw.data.get('response') if isinstance(raw.data, dict) else None
    expected = {
        side: sorted(team_mappings.get(getattr(match, side + '_team_id'), set()))
        for side in ('home', 'away')
    }
    supported = isinstance(blocks,list) and all(isinstance(b,dict) and isinstance(b.get('team'),dict)
        and isinstance(b.get('statistics'),list) for b in blocks)
    actual = [str(b['team'].get('id')) for b in blocks] if supported else []
    unique_expected = all(len(ids) == 1 for ids in expected.values())
    mapping_conflict = not unique_expected or set(actual) != {ids[0] for ids in expected.values() if ids}
    classification = ('UNSUPPORTED_SOURCE_SHAPE' if not supported else
                      'IDENTITY_CONFLICT' if mapping_conflict else
                      'UNRESOLVED_NORMALIZATION_ERROR')
    fixture = (match.raw_data or {}).get('api_football', {}).get('fixture', {})
    return dict(raw_id=raw.pk, match_id=match.pk, fixture_id=fixture.get('id'),
                kickoff=match.start_timestamp.isoformat(),
                in_archive=start <= match.start_timestamp < end,
                home=match.home_team.name, away=match.away_team.name,
                expected_team_ids=expected, statistics_team_ids=actual,
                statistics_array_lengths=[len(b['statistics']) for b in blocks] if supported else None,
                attempts=raw.normalization_attempts, error=raw.normalization_error,
                classification=classification, disposition='RETAIN_ERROR_FOR_MANUAL_RECONCILIATION; no identity or statistics fabricated')


def audit_archive(deep=False):
    now = timezone.now()
    with transaction.atomic():
        if connection.vendor != 'postgresql':
            raise ValueError('Live archive audit requires PostgreSQL read-only transactions')
        with connection.cursor() as db:
            db.execute('SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY')
            db.execute("SET LOCAL statement_timeout = '300s'")
        cursor = ApiFootballHistoricalCursor.objects.get(key=CURSOR_KEY)
        start = datetime.combine(cursor.start_date, time.min, dt_timezone.utc)
        end = datetime.combine(cursor.end_date + timedelta(days=1), time.min, dt_timezone.utc)
        report = dict(policy_version=POLICY_VERSION, as_of=now.isoformat(),
                      cursor={field.name: getattr(cursor, field.name) for field in cursor._meta.fields},
                      budget_mode=BUDGET_MODE, historical_mode=HISTORICAL_MODE,
                      daily_maximums=BUDGETS, safety_reserve=500, unallocated_capacity=1900,
                      quota=read_quota(now=now), completion_blockers=completion_blockers(cursor))
        raw = RawMatchData.objects.filter(provider='api_football')
        report['raw_endpoint_counts'] = dict(raw.values_list('data_type').annotate(n=Count('id')))
        stats = raw.filter(data_type='statistics')
        report['normalization_status'] = dict(stats.values_list('normalization_status').annotate(n=Count('id')))
        normalized = MatchStatistics.objects.filter(provider='api_football')
        report['normalization'] = normalized.aggregate(rows=Count('id'), with_xg=Count('id', filter=Q(home_xg__isnull=False, away_xg__isnull=False)))
        report['normalization']['missing_xg'] = report['normalization']['rows'] - report['normalization']['with_xg']
        report['api_links'] = ExternalMatchId.objects.filter(provider='api_football').aggregate(rows=Count('id'), unique_matches=Count('match_id', distinct=True))
        # Only metadata columns are read here, not large raw JSON payloads.
        with connection.cursor() as db:
            db.execute('''WITH blocks AS (
                SELECT match_id, count(*) AS n FROM football_rawmatchdata
                WHERE provider='api_football' AND data_type=ANY(%s) GROUP BY match_id)
                SELECT CASE WHEN m.start_timestamp < %s THEN 'before_archive'
                            WHEN m.start_timestamp >= %s THEN 'after_archive' ELSE 'in_archive' END AS period,
                       count(*), count(*) FILTER (WHERE coalesce(b.n,0) <> 5),
                       coalesce(sum(5-coalesce(b.n,0)),0)
                FROM football_externalmatchid e JOIN football_match m ON m.id=e.match_id
                LEFT JOIN blocks b ON b.match_id=e.match_id
                WHERE e.provider='api_football' GROUP BY 1''', [list(RAW_TYPES), start, end])
            report['period_coverage'] = {r[0]: dict(links=r[1], incomplete_matches=r[2], missing_endpoint_blocks=int(r[3])) for r in db.fetchall()}
            db.execute('''SELECT e.external_id, e.match_id, array_agg(t.kind ORDER BY t.kind)
                FROM football_externalmatchid e JOIN football_match m ON m.id=e.match_id
                CROSS JOIN unnest(%s::text[]) AS t(kind)
                LEFT JOIN football_rawmatchdata r ON r.match_id=e.match_id AND r.provider='api_football' AND r.data_type=t.kind
                WHERE e.provider='api_football' AND m.start_timestamp >= %s AND m.start_timestamp < %s AND r.id IS NULL
                GROUP BY e.external_id,e.match_id ORDER BY e.match_id LIMIT 200''', [list(RAW_TYPES), start, end])
            report['historical_gap_samples'] = [dict(fixture_id=r[0], match_id=r[1], missing_types=r[2]) for r in db.fetchall()]
            db.execute('''SELECT m.status, count(*), min(m.start_timestamp), max(m.start_timestamp)
                FROM football_externalmatchid e JOIN football_match m ON m.id=e.match_id
                LEFT JOIN football_rawmatchdata r ON r.match_id=e.match_id AND r.provider='api_football' AND r.data_type='fixture'
                WHERE e.provider='api_football' AND m.start_timestamp >= %s AND r.id IS NULL
                GROUP BY m.status ORDER BY m.status''', [end])
            report['post_archive_missing_fixture_by_status'] = [dict(status=r[0],count=r[1],first=r[2],last=r[3]) for r in db.fetchall()]
            db.execute('''SELECT CASE WHEN m.start_timestamp < %s THEN 'before_archive'
                            WHEN m.start_timestamp >= %s THEN 'after_archive' ELSE 'in_archive' END,
                r.data_type,count(*) FROM football_rawmatchdata r JOIN football_match m ON m.id=r.match_id
                WHERE r.provider='api_football' GROUP BY 1,2 ORDER BY 1,2''', [start, end])
            report['raw_endpoints_by_period'] = [dict(period=r[0],data_type=r[1],count=r[2]) for r in db.fetchall()]
        errors = list(stats.filter(normalization_status='error').select_related('match__home_team','match__away_team'))
        tids = {getattr(r.match, side+'_team_id') for r in errors for side in ('home','away')}
        mappings = {}
        for team_id, external in ExternalTeamId.objects.filter(provider='api_football',team_id__in=tids).values_list('team_id','external_id'):
            mappings.setdefault(team_id,set()).add(str(external))
        report['normalization_errors'] = [classify_normalization_error(r,mappings,start,end) for r in errors]
        historical = report['period_coverage'].get('in_archive', {})
        report['repair_backlog'] = historical.get('incomplete_matches',0)
        if report['repair_backlog']:
            report['completion_blockers'].append('missing_historical_raw_blocks')
        if any(r['in_archive'] for r in report['normalization_errors']):
            report['completion_blockers'].append('historical_normalization_errors')
        report['archive_status'] = 'CLOSED' if not report['completion_blockers'] else 'NOT_CLOSED'
        if deep:
            with connection.cursor() as db:
                db.execute('''SELECT r.data_type,count(*),
                    count(*) FILTER (WHERE jsonb_typeof(data->'response')='array' AND data->'response'='[]'::jsonb),
                    count(*) FILTER (WHERE coalesce(jsonb_typeof(data->'response'),'null')<>'array')
                    FROM football_rawmatchdata r WHERE provider='api_football' AND data_type=ANY(%s)
                    GROUP BY r.data_type ORDER BY r.data_type''', [list(RAW_TYPES)])
                report['provider_response_coverage'] = [dict(data_type=r[0],stored_envelopes=r[1],empty_response_arrays=r[2],non_array_or_missing_response=r[3]) for r in db.fetchall()]
            from data_collector.management.commands.normalize_api_football_global import FIELD_MAP
            all_null = Q()
            for home, away, _, _ in FIELD_MAP:
                all_null &= Q(**{home+'__isnull':True,away+'__isnull':True})
            report['normalization']['all_metrics_null_rows'] = normalized.filter(all_null).count()
    # Dates and datetimes become portable evidence strings.
    return json.loads(json.dumps(report,default=lambda x:x.isoformat()))
