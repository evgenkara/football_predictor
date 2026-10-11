#!/usr/bin/env python3
"""LFA P18A — API-Football maturity-match preflight.

Invocation (Django configured, repo root):
    python manage.py shell -c "import runpy; runpy.run_path('scripts/provider_audits/lfa_p18_api_maturity_preflight.py', run_name='__main__')"

NO HTTP. NO database writes. Reads P15 frozen manifest + latest P17 and SELECTs
canonical matches, API-Football external IDs and current saved RAW status.
Creates an immutable research plan JSON. Does NOT automatically collect.
"""
from __future__ import annotations

import ast
import hashlib
import json
import os
import re
from collections import Counter
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path('artifacts/provider_audits/lfa_p0_20261010T112604')
SHADOW = ROOT / 'p15_shadow_v1'
CORE = ('shots', 'shots_on_target', 'corners', 'possession')
ID_RE = re.compile(r'^[0-9]{1,20}$')


def load(path: Path):
    return json.loads(path.read_text(encoding='utf-8'))


def canonical_hash(value):
    return hashlib.sha256(json.dumps(value, ensure_ascii=False, sort_keys=True,
        separators=(',', ':')).encode('utf-8')).hexdigest()


def atomic_write_once(path: Path, obj: dict):
    """Immutable report, no replacement; source metadata is not a secret."""
    if path.exists():
        existing = load(path)
        if existing['targets_sha256'] != obj['targets_sha256']:
            raise SystemExit('P18 frozen plan differs; existing file retained; STOP')
        return False
    path.parent.mkdir(parents=True, exist_ok=True)
    payload = json.dumps(obj, ensure_ascii=False, sort_keys=True, indent=2)
    flags = os.O_CREAT | os.O_EXCL | os.O_WRONLY
    fd = os.open(str(path), flags, 0o600)
    with os.fdopen(fd, 'w', encoding='utf-8') as f:
        f.write(payload)
        f.write('\n')
        f.flush()
        os.fsync(f.fileno())
    return True


def source_for_method(file: Path, class_name: str, method_name: str):
    """Examine project client by AST, without importing or calling it."""
    source = file.read_text(encoding='utf-8')
    tree = ast.parse(source, filename=str(file))
    cls = next((n for n in tree.body if isinstance(n, ast.ClassDef)
                and n.name == class_name), None)
    method = next((n for n in cls.body if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef))
                   and n.name == method_name), None) if cls else None
    if not method:
        return None
    lines = source.splitlines()
    start, end = method.lineno, method.end_lineno
    return '\n'.join(f'{i:04d} {lines[i-1]}' for i in range(start, min(end, start + 49) + 1))


def gather_candidates(p17):
    rows = p17.get('rows')
    if not isinstance(rows, list) or len(rows) != 13:
        raise SystemExit('P17 rows changed/unexpected; STOP')
    ids = [int(r['canonical_id']) for r in rows if r.get('lfa_core_four')]
    if len(ids) != 9 or len(ids) != len(set(ids)):
        raise SystemExit('P17 LFA core population changed from 9; STOP')
    from football.models import ExternalMatchId, Match, RawMatchData
    linked = {}
    for record in ExternalMatchId.objects.filter(
        provider='api_football', match_id__in=ids,
    ).values('match_id', 'external_id'):
        linked.setdefault(int(record['match_id']), []).append(str(record['external_id']))

    matches = {int(r['id']): r for r in Match.objects.filter(pk__in=ids).values(
        'id', 'status', 'start_timestamp', 'home_team__name', 'away_team__name',
    )}
    raw = {}
    for r in RawMatchData.objects.filter(
        provider='api_football', match_id__in=ids,
        data_type=RawMatchData.DataType.STATISTICS,
    ).order_by('match_id', '-pk').values('match_id', 'fetched_at', 'normalization_status'):
        raw.setdefault(int(r['match_id']), r)

    queue, quarantines = [], []
    for r in rows:
        if not r.get('lfa_core_four'):
            continue
        cid = int(r['canonical_id'])
        reasons = []
        if r.get('variant_review'):
            reasons.append('VARIANT_REVIEW')
        if r.get('current_api_raw_core_four'):
            reasons.append('ALREADY_API_CORE')
        if r.get('lfa_utc_time_assumption_offset_min') is None or abs(
            float(r['lfa_utc_time_assumption_offset_min'])) > 15:
            reasons.append('TIME_UNVERIFIED')
        m = matches.get(cid)
        if not m or m.get('status') != 'finished':
            reasons.append('NOT_FINISHED_NOW')
        mapped = linked.get(cid, [])
        if len(mapped) != 1 or not ID_RE.fullmatch(mapped[0]):
            reasons.append('API_FIXTURE_ID_ABSENT_OR_AMBIGUOUS')
        old = raw.get(cid)
        if not old:
            reasons.append('NO_RAW_BASELINE')
        if reasons:
            quarantines.append({'canonical_id': cid, 'reasons': sorted(set(reasons)),
                               'lfa_id': r['external_id'], 'api_external_ids': mapped})
            continue
        queue.append({
            'canonical_id': cid,
            'api_fixture_id': mapped[0],
            'lfa_match_id': str(r['external_id']),
            'research_bucket': r['bucket'],
            'canonical_kickoff_utc': m['start_timestamp'].isoformat(),
            'lfa_fetch_lag_h': r.get('lfa_hours_after_kickoff'),
            'old_api_fetch_lag_h': r.get('frozen_api_raw_hours_after_kickoff'),
            'lfa_home': r['lfa_home'], 'lfa_away': r['lfa_away'],
            'canonical_home': m['home_team__name'], 'canonical_away': m['away_team__name'],
            'old_api_raw_status': old.get('normalization_status'),
            'old_api_raw_fetched_at': old['fetched_at'].isoformat() if old.get('fetched_at') else None,
            'lfa_full_core': True,
        })
    fixture_ids = [x['api_fixture_id'] for x in queue]
    if len(fixture_ids) != len(set(fixture_ids)):
        raise SystemExit('API external fixture ID collision; STOP')
    return sorted(queue, key=lambda x: (x['research_bucket'], x['canonical_id'])), quarantines


def main():
    mf = load(SHADOW / 'manifest.json')
    if mf.get('cohort_sha256') != canonical_hash(mf.get('targets')) or len(mf['targets']) != 24:
        raise SystemExit('Frozen P15 manifest corrupted; STOP')
    reports = sorted((SHADOW / 'reports').glob('lfa_p17_maturity_identity_*.json'))
    if not reports:
        raise SystemExit('P17 report not found; STOP')
    p17 = load(reports[-1])
    if p17.get('cohort_sha256') != mf['cohort_sha256']:
        raise SystemExit('P17 / P15 cohort mismatch; STOP')
    if (p17.get('summary', {}).get('P16_LFA_CORE') != 9 or
        p17.get('summary', {}).get('CURRENT_API_RAW_CORE') != 0):
        raise SystemExit('P17 summary unexpected; STOP')

    queue, quarantines = gather_candidates(p17)
    summary = {
        'lfa_core': 9, 'clean_for_maturity_recheck': len(queue),
        'quarantined': len(quarantines),
        'review_reasons': dict(Counter(reason for row in quarantines for reason in row['reasons'])),
    }
    report = {
        'purpose': 'P18A_API_FOOTBALL_MATURITY_MATCH_READ_ONLY_PREFLIGHT',
        'http_allowed': False, 'database_writes_allowed': False,
        'created_at_utc': datetime.now(timezone.utc).isoformat(),
        'p15_cohort_sha256': mf['cohort_sha256'],
        'p17_report_filename': reports[-1].name,
        'summary': summary,
        'targets': queue, 'quarantine': quarantines,
        'targets_sha256': canonical_hash(queue),
        'methodological_limitations': [
            'Research identities are not independent production SAFE links.',
            'LFA detail match_date without timezone uses provisional UTC assumption.',
            'A provider request at T+today is later than the LFA snapshot at T+24h; compare both lags.',
            'Selected cohort deliberately overrepresents missing API-Football RAW statistics.',
            'A refresh must use the project API client and existing quota ledger, not direct unmanaged HTTP.',
        ],
    }
    dest = SHADOW / 'p18_api_maturity_preflight.json'
    created = atomic_write_once(dest, report)
    print('LFA P18A — API-FOOTBALL MATURITY RECHECK PREFLIGHT / NO HTTP / DB SELECT ONLY')
    print('P15 COHORT', mf['cohort_sha256'])
    print('SUMMARY', summary)
    for q in queue:
        print(' READY', q['canonical_id'], 'api_fixture', q['api_fixture_id'],
              'LFA_LAG_H', q['lfa_fetch_lag_h'], 'OLD_API_LAG_H', q['old_api_fetch_lag_h'],
              'bucket', q['research_bucket'])
    for q in quarantines:
        print(' QUARANTINE', q['canonical_id'], ','.join(q['reasons']))
    print('PLAN', dest, 'NEW', created)
    client_path = Path('data_collector/api_football/client.py')
    if client_path.exists():
        for method in ('__init__', 'get_fixture_statistics'):
            print('CLIENT METHOD', method)
            print(source_for_method(client_path, 'ApiFootballClient', method) or '<NOT FOUND>')
    else:
        print('CLIENT MODULE SOURCE NOT FOUND — cannot audit future request cache/quota')
    print('P18A ONLY; DO NOT FETCH UNTIL REQUEST PATH AND QUOTA ARE VERIFIED')


if __name__ == '__main__':
    main()
