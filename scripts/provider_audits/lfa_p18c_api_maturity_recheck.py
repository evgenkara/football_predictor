#!/usr/bin/env python3
"""LFA P18C — API-Football later-maturity recheck; immutable forensic receipts.

Run through configured Django project, from repository root:
    P18C_MODE=plan python manage.py shell -c "import runpy; runpy.run_path('scripts/provider_audits/lfa_p18c_api_maturity_recheck.py',run_name='__main__')"
    P18C_MODE=collect P18C_MAX_REQUESTS=6 python manage.py shell -c "import runpy; runpy.run_path('scripts/provider_audits/lfa_p18c_api_maturity_recheck.py',run_name='__main__')"
    P18C_MODE=report python manage.py shell -c "import runpy; runpy.run_path('scripts/provider_audits/lfa_p18c_api_maturity_recheck.py',run_name='__main__')"

PLAN/REPORT: no HTTP and Django SELECTs only where required.
COLLECT: <=6 network attempts in total for the frozen cohort, never retries,
         shared quota ledger (historical_repair), use_cache=False.
All research-only. NO database writes, no canonical mappings, no promotions.
"""
from __future__ import annotations

import fcntl
import hashlib
import json
import math
import os
import re
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path('artifacts/provider_audits/lfa_p0_20261010T112604')
SHADOW = ROOT / 'p15_shadow_v1'
RUN = SHADOW / 'p18c_api_later_maturity'
PLAN = SHADOW / 'p18_api_maturity_preflight.json'
FIXED_COHORT = 'caf612bbad43881bc12744bed5440e9945147af6b7e02cdb8a647f767e1288fa'
FIXED_CANONICAL = {1506573, 1508156, 1509273, 1506168, 1506070, 1506258}
HARD_LIMIT = 6
CORE = ('shots', 'shots_on_target', 'corners', 'possession')
STAT_NAMES = {
    'total_shots': 'shots', 'shots': 'shots',
    'shots_on_goal': 'shots_on_target', 'shots_on_target': 'shots_on_target',
    'corner_kicks': 'corners', 'corners': 'corners',
    'ball_possession': 'possession', 'possession': 'possession',
    'expected_goals': 'expected_goals', 'xg': 'expected_goals',
}


def now():
    return datetime.now(timezone.utc).isoformat()


def load(path):
    return json.loads(path.read_text(encoding='utf-8'))


def sha(obj):
    return hashlib.sha256(json.dumps(obj, sort_keys=True, ensure_ascii=False,
                                     separators=(',', ':')).encode()).hexdigest()


def new_json(path, value):
    """Exclusive immutable write. Failure is a stop, never overwrite."""
    path.parent.mkdir(parents=True, exist_ok=True)
    fd = os.open(str(path), os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
    with os.fdopen(fd, 'w', encoding='utf-8') as f:
        json.dump(value, f, ensure_ascii=False, sort_keys=True, indent=2)
        f.write('\n')
        f.flush()
        os.fsync(f.fileno())


def parse_date(v, naive_utc=False):
    if not isinstance(v, str):
        return None
    try:
        dt = datetime.fromisoformat(v.strip().replace('Z', '+00:00'))
    except ValueError:
        return None
    if dt.tzinfo is None:
        if not naive_utc:
            return None
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc)


def num(value):
    if value is None or isinstance(value, bool):
        return None
    if isinstance(value, str):
        value = value.strip().replace('%', '').replace(',', '.')
        if value.lower() in ('', '-', 'n/a', 'null'):
            return None
    try:
        f = float(value)
    except (TypeError, ValueError):
        return None
    return f if math.isfinite(f) and f >= 0 else None


def key(v):
    return re.sub('[^a-z0-9]+', '_', str(v or '').lower()).strip('_')


def lfa_pairs(data):
    found = {}
    for stat in data.get('stats') or []:
        if not isinstance(stat, dict):
            continue
        code = STAT_NAMES.get(key(stat.get('label') or stat.get('type')))
        h, a = num(stat.get('home')), num(stat.get('away'))
        if code and h is not None and a is not None:
            found[code] = (h, a)
    return found


def api_pairs(payload, home_team_id, away_team_id):
    """Accept stats ONLY when block IDs match canonical team external IDs."""
    if not isinstance(payload, dict):
        return {}, 'NOT_DICT'
    blocks = payload.get('response')
    if not isinstance(blocks, list) or len(blocks) != 2:
        return {}, 'NOT_TWO_BLOCKS'
    actual = {}
    for block in blocks:
        if not isinstance(block, dict) or not isinstance(block.get('team'), dict):
            return {}, 'MALFORMED_TEAM'
        team = block['team'].get('id')
        if team is None or str(team) in actual:
            return {}, 'DUPLICATE_OR_MISSING_TEAM_ID'
        actual[str(team)] = block
    home, away = str(home_team_id), str(away_team_id)
    if home == away or set(actual) != {home, away}:
        return {}, 'CANONICAL_TEAM_ID_MISMATCH'
    per_side = []
    for eid in (home, away):
        fields = {}
        for item in actual[eid].get('statistics') or []:
            if not isinstance(item, dict):
                continue
            code = STAT_NAMES.get(key(item.get('type')))
            v = num(item.get('value'))
            if code and v is not None:
                fields[code] = v
        per_side.append(fields)
    return {k: (per_side[0][k], per_side[1][k])
            for k in set(per_side[0]) & set(per_side[1])}, 'TEAM_IDS_VERIFIED'


def frozen_plan():
    plan = load(PLAN)
    targets = plan.get('targets')
    if (plan.get('p15_cohort_sha256') != FIXED_COHORT
        or not isinstance(targets, list) or len(targets) != HARD_LIMIT
        or sha(targets) != plan.get('targets_sha256')
        or {int(t['canonical_id']) for t in targets} != FIXED_CANONICAL
        or len({str(t['api_fixture_id']) for t in targets}) != HARD_LIMIT
        or any(not re.fullmatch('[0-9]{1,20}', str(t['api_fixture_id'])) for t in targets)
        or any(not t.get('lfa_full_core') for t in targets)):
        raise SystemExit('P18A frozen plan mismatch or modified: STOP')
    return plan


def quota_env_guard():
    """Do not proceed unless EXISTING project quota ledger owns every request."""
    expected = (Path.cwd() / 'logs/api_football_quota.json').resolve()
    raw = os.environ.get('API_FOOTBALL_QUOTA_LEDGER', '')
    if not raw or Path(raw).resolve() != expected:
        raise SystemExit('STOP: shared API_FOOTBALL_QUOTA_LEDGER not configured')
    if os.environ.get('API_FOOTBALL_QUOTA_CONSUMER') != 'historical_repair':
        raise SystemExit('STOP: require API_FOOTBALL_QUOTA_CONSUMER=historical_repair')
    if os.environ.get('API_FOOTBALL_BUDGET_MODE') != 'LIVE_RESEARCH':
        raise SystemExit('STOP: require LIVE_RESEARCH quota policy')
    if not os.environ.get('API_FOOTBALL_API_KEY'):
        raise SystemExit('STOP: API_FOOTBALL_API_KEY unavailable')
    try:
        budgets = json.loads(os.environ.get('API_FOOTBALL_QUOTA_BUDGETS', ''))
        reserve = int(os.environ.get('API_FOOTBALL_DAILY_RESERVE', '100'))
    except (ValueError, TypeError):
        raise SystemExit('STOP: invalid shared quota policy')
    if (not isinstance(budgets, dict) or budgets.get('historical_repair') != 100
        or budgets.get('historical') != 0
        or any(type(v) is not int or v < 0 for v in budgets.values())
        or sum(budgets.values()) > 7000 or reserve < 100):
        raise SystemExit('STOP: unexpected quota budgets/reserve; do not alter live policy')
    return expected


def known_team_ids(targets):
    """Django SELECT-only: require unique API external ID for each home/away team."""
    from football.models import ExternalTeamId, Match
    ids = [int(t['canonical_id']) for t in targets]
    matches = {row['id']: row for row in Match.objects.filter(id__in=ids).values(
        'id', 'home_team_id', 'away_team_id', 'status', 'start_timestamp')}
    team_ids = {tid for m in matches.values() for tid in (m['home_team_id'], m['away_team_id'])}
    grouped = {}
    for row in ExternalTeamId.objects.filter(provider='api_football', team_id__in=team_ids).values('team_id', 'external_id'):
        grouped.setdefault(row['team_id'], set()).add(str(row['external_id']))
    output = {}
    for t in targets:
        mid = int(t['canonical_id'])
        m = matches.get(mid)
        if not m or m['status'] != 'finished':
            raise SystemExit(f'STOP: match not finished/canonical missing: {mid}')
        if parse_date(t['canonical_kickoff_utc']) != m['start_timestamp'].astimezone(timezone.utc):
            raise SystemExit(f'STOP: kickoff changed since frozen plan: {mid}')
        sets = [grouped.get(m[k], set()) for k in ('home_team_id','away_team_id')]
        if any(len(s) != 1 or not re.fullmatch('[0-9]{1,20}', next(iter(s), '')) for s in sets):
            raise SystemExit(f'STOP: missing/ambiguous API team ID for match {mid}')
        output[mid] = (next(iter(sets[0])), next(iter(sets[1])))
    return output


def old_lfa_receipt(external_id):
    for p in (SHADOW / 'details' / (external_id + '.json'),
              ROOT / 'p14_time_details' / (external_id + '.json')):
        if p.is_file():
            rec = load(p)
            response = rec.get('response') or rec
            if rec.get('response_sha256') and sha(response) != rec['response_sha256']:
                raise SystemExit(f'STOP: LFA receipt hash mismatch {external_id}')
            data = response.get('data') if isinstance(response, dict) else None
            if not isinstance(data, dict) or str(data.get('match_id')) != external_id:
                raise SystemExit(f'STOP: LFA identity mismatch: {external_id}')
            return rec, data
    raise SystemExit(f'STOP: frozen LFA receipt not found: {external_id}')


def attempt_paths(target):
    eid = str(target['api_fixture_id'])
    return RUN / 'attempts' / (eid + '.json'), RUN / 'receipts' / (eid + '.json')


def receipt_summary(target, old_lfa, api_payload, expected_ids):
    kickoff = parse_date(target['canonical_kickoff_utc'])
    lfa_date = parse_date(old_lfa.get('match_date'), naive_utc=True)
    if not kickoff or not lfa_date or abs((kickoff-lfa_date).total_seconds()) > 900:
        return {'status': 'LFA_TIME_UNVERIFIED'}
    lfa_core = lfa_pairs(old_lfa)
    if not all(c in lfa_core for c in CORE):
        return {'status': 'LFA_CORE_MISSING'}
    if not isinstance(api_payload, dict):
        return {'status': 'API_BAD_PAYLOAD'}
    params = api_payload.get('parameters') or {}
    if params.get('fixture') is not None and str(params['fixture']) != str(target['api_fixture_id']):
        return {'status': 'API_FIXTURE_PARAMETER_MISMATCH'}
    api, identity = api_pairs(api_payload, *expected_ids)
    if identity != 'TEAM_IDS_VERIFIED':
        return {'status': identity, 'api_core': False, 'api_categories': sorted(api)}
    common = sorted(set(api) & set(lfa_core))
    return {
        'status': 'API_TEAMS_VERIFIED',
        'api_core': all(c in api for c in CORE),
        'api_xg': 'expected_goals' in api,
        'api_categories': sorted(api),
        'lfa_core': True,
        'lfa_categories': sorted(lfa_core),
        'common_pairs': {k: {'api': list(api[k]), 'lfa': list(lfa_core[k])} for k in common},
        'potential_lfa_core_gain_if_api_incomplete': not all(c in api for c in CORE),
    }


def plan_mode(plan):
    targets = plan['targets']
    for t in targets:
        old_lfa_receipt(str(t['lfa_match_id']))
    attempts = sorted((RUN / 'attempts').glob('*.json')) if (RUN / 'attempts').exists() else []
    receipts = sorted((RUN / 'receipts').glob('*.json')) if (RUN / 'receipts').exists() else []
    print('LFA P18C PLAN / NO HTTP / NO DATABASE WRITES')
    print('COHORT', plan['p15_cohort_sha256'], 'TARGETS', len(targets))
    print('ATTEMPT_MARKERS', len(attempts), 'RECEIPTS', len(receipts))
    for t in targets:
        mark, rec = attempt_paths(t)
        print(' ', t['canonical_id'], 'fixture', t['api_fixture_id'],
              'bucket', t['research_bucket'], 'attempted', mark.exists(), 'receipt', rec.exists())
    print('NEXT: source scripts/api_football_quota_policy.sh; export API_FOOTBALL_QUOTA_CONSUMER=historical_repair')
    print('Then explicit P18C_MODE=collect P18C_MAX_REQUESTS=6 (quota ledger protected).')


def collect_mode(plan):
    try:
        cap = int(os.environ.get('P18C_MAX_REQUESTS', '0'))
    except ValueError:
        raise SystemExit('STOP: invalid P18C_MAX_REQUESTS')
    if not 1 <= cap <= HARD_LIMIT:
        raise SystemExit('STOP: explicit P18C_MAX_REQUESTS must be 1..6')
    quota_env_guard()
    targets = plan['targets']
    # Pre-validate ALL candidate links/IDs and preserved LFA timestamps.
    teams = known_team_ids(targets)
    for t in targets:
        _, old_lfa = old_lfa_receipt(str(t['lfa_match_id']))
        kickoff = parse_date(t['canonical_kickoff_utc'])
        stamp = parse_date(old_lfa.get('match_date'), naive_utc=True)
        if not stamp or abs((stamp-kickoff).total_seconds()) > 900:
            raise SystemExit(f'STOP: LFA detail time/identity changed: {t["canonical_id"]}')

    import contextlib
    from data_collector.api_football.client import ApiFootballClient
    RUN.mkdir(parents=True, exist_ok=True)
    with (RUN / '.collect.lock').open('a') as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        attempts = sorted((RUN / 'attempts').glob('*.json')) if (RUN/'attempts').exists() else []
        known = {str(x['api_fixture_id']) for x in targets}
        if len(attempts) > HARD_LIMIT or any(p.stem not in known for p in attempts):
            raise SystemExit('STOP: unexpected attempt markers')
        eligible = [t for t in targets if not attempt_paths(t)[0].exists()]
        max_to_send = min(cap, HARD_LIMIT - len(attempts), len(eligible))
        print('LFA P18C API-Football FETCH | cache=False | retries=0 | shared quota')
        print('EXISTING_ATTEMPTS', len(attempts), 'MAX_NEW_ATTEMPTS', max_to_send)
        if max_to_send == 0:
            print('NOTHING TO FETCH; use P18C_MODE=report')
            return
        client = ApiFootballClient(
            cache_dir=str(RUN/'isolated_api_cache'), max_retries=0,
        )
        if (client.quota is None or client.quota.consumer != 'historical_repair'
            or client.quota.path.resolve() != (Path.cwd()/'logs/api_football_quota.json').resolve()
            or client.max_retries != 0):
            client.close()
            raise SystemExit('STOP: client did not activate expected ledger/quota/retry policy')
        attempted = 0
        try:
            for t in eligible[:max_to_send]:
                marker, receipt = attempt_paths(t)
                # The marker is written BEFORE the request: crash cannot cause an unbilled retry.
                new_json(marker, {'fixture_id': str(t['api_fixture_id']),
                                  'canonical_id': int(t['canonical_id']),
                                  'cohort_sha256': plan['p15_cohort_sha256'],
                                  'started_at_utc': now(), 'status': 'ATTEMPT_RESERVED'})
                started = now()
                payload, err = None, None
                attempted += 1
                try:
                    payload = client.get('fixtures/statistics',
                        {'fixture': str(t['api_fixture_id'])}, use_cache=False)
                except Exception as exc:
                    # Never print/store keys or transport URLs; only class + short message.
                    err = type(exc).__name__  # no exception body/credentials in receipts
                ended = now()
                _, lfa = old_lfa_receipt(str(t['lfa_match_id']))
                diagnosis = receipt_summary(t, lfa, payload, teams[int(t['canonical_id'])]) if payload else {'status':'FETCH_ERROR'}
                out = {
                    'cohort_sha256': plan['p15_cohort_sha256'],
                    'targets_sha256': plan['targets_sha256'],
                    'canonical_id': int(t['canonical_id']),
                    'api_fixture_id': str(t['api_fixture_id']),
                    'lfa_match_id': str(t['lfa_match_id']),
                    'started_at_utc': started, 'fetched_at_utc': ended,
                    'request_endpoint': 'fixtures/statistics',
                    'cache_used': False, 'max_retries': 0,
                    'shared_quota_consumer': 'historical_repair',
                    'api_client_request_count_run': client.request_count,
                    'client_observed_daily_remaining': client.daily_remaining,
                    'error': err, 'payload_sha256': sha(payload) if payload is not None else None,
                    'payload': payload, 'assessment': diagnosis,
                }
                new_json(receipt, out)
                print('RECEIPT', t['canonical_id'], 'fixture', t['api_fixture_id'],
                      'status', diagnosis['status'], 'api_core', diagnosis.get('api_core'),
                      'remaining', client.daily_remaining, 'err', type(err).__name__ if err else None)
                if err:
                    print('STOP after failed request; no automatic retry')
                    break
        finally:
            client.close()
        print('ATTEMPT_MARKERS_THIS_RUN', attempted, 'CLIENT_NETWORK_ATTEMPTS_THIS_RUN', client.request_count)
        print('P18C REPORT: P18C_MODE=report; NO DATABASE WRITES / NO PROMOTIONS')


def report_mode(plan):
    targets = plan['targets']
    summary = {'targets': len(targets), 'attempted': 0, 'receipts': 0,
               'api_full_core': 0, 'api_incomplete_core': 0, 'api_unverified': 0,
               'api_xg': 0, 'potential_lfa_gain_remaining': 0,
               'missing_receipts': 0, 'fetch_errors': 0}
    rows = []
    for t in targets:
        mark, path = attempt_paths(t)
        if mark.is_file():
            summary['attempted'] += 1
        if not path.is_file():
            summary['missing_receipts'] += 1
            rows.append({'canonical_id': t['canonical_id'], 'status': 'NO_RECEIPT',
                         'attempt_marker': mark.exists()})
            continue
        r = load(path)
        if (r.get('targets_sha256') != plan['targets_sha256'] or
            r.get('api_fixture_id') != str(t['api_fixture_id']) or
            r.get('lfa_match_id') != str(t['lfa_match_id']) or
            r.get('payload_sha256') != (sha(r['payload']) if r.get('payload') is not None else None)):
            raise SystemExit(f'STOP: P18C receipt tampered/mismatched: {path}')
        assessment = r['assessment']
        status = assessment['status']
        summary['receipts'] += 1
        if r.get('error'):
            summary['fetch_errors'] += 1
        if status != 'API_TEAMS_VERIFIED':
            summary['api_unverified'] += 1
        else:
            summary['api_full_core' if assessment['api_core'] else 'api_incomplete_core'] += 1
            summary['api_xg'] += int(assessment['api_xg'])
            summary['potential_lfa_gain_remaining'] += int(assessment['potential_lfa_core_gain_if_api_incomplete'])
        lfa_fetch = None
        old, _ = old_lfa_receipt(str(t['lfa_match_id']))
        lfa_fetch = parse_date(old.get('fetched_at_utc'))
        new_fetch = parse_date(r.get('fetched_at_utc'))
        lag = round((new_fetch-lfa_fetch).total_seconds()/3600, 2) if new_fetch and lfa_fetch else None
        rows.append({'canonical_id': t['canonical_id'], 'api_fixture': t['api_fixture_id'],
                     'lfa_id': t['lfa_match_id'], 'bucket': t['research_bucket'],
                     'status': status, 'api_full_core': assessment.get('api_core'),
                     'api_xg': assessment.get('api_xg'), 'hours_api_after_lfa': lag,
                     'api_categories': assessment.get('api_categories'),
                     'comparison': assessment.get('common_pairs', {}),
                     'api_error': r.get('error')})
    print('LFA P18C — LATER MATURITY API-FOOTBALL VS FROZEN LFA')
    print('COUNTS', summary)
    for row in rows:
        print(' ', row['canonical_id'], row['status'], 'API_CORE', row.get('api_full_core'),
              'API_XG', row.get('api_xg'), 'API_MINUS_LFA_H', row.get('hours_api_after_lfa'))
    report = {'purpose':'RESEARCH_ONLY_LATER_MATURITY_NO_SAFE_LINKS',
              'created_at_utc':now(), 'summary':summary, 'rows':rows,
              'limits':['API-Football sampled later than LFA; NOT same-time comparison.',
                        'P18 sample intentionally selected API-Football RAW gaps.',
                        'Match links research-only; LFA timezone assumption provisional.',
                        'No automatic product/model/canonical import.']}
    name = datetime.now(timezone.utc).strftime('p18c_report_%Y%m%dT%H%M%S%fZ.json')
    out = RUN / 'reports' / name
    new_json(out, report)
    print('REPORT', out)
    print('NO HTTP (report) / NO DB WRITES / PRODUCTION_SAFE 0')


def main():
    plan = frozen_plan()
    mode = os.environ.get('P18C_MODE', 'plan').strip().lower()
    if mode == 'plan':
        plan_mode(plan)
    elif mode == 'collect':
        collect_mode(plan)
    elif mode == 'report':
        report_mode(plan)
    else:
        raise SystemExit('P18C_MODE must be plan, collect or report')


if __name__ == '__main__':
    main()
