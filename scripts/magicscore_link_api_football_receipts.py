#!/usr/bin/env python3
"""Build immutable HTTP-receipt -> canonical Magicscore match identity manifests.

Uses provider-native fixture IDs, NOT mutable RawMatchData.fetched_at windows.
Read-only Django/PostgreSQL. No HTTP, quota debit, or model/product changes.
Output manifests are O_EXCL per source receipt, never update historical claims.
Current RAW comparison is only a diagnostic of the CURRENT stored value,
not a claim that RAW had that value when the HTTP response was received.
"""
from __future__ import annotations

import argparse
from collections import defaultdict, Counter
from datetime import datetime, timezone, timedelta
import json
import os
from pathlib import Path
import re
import sys

ROOT = Path('/data/projects/football_predictor')
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))
ARCHIVE = ROOT / 'artifacts/provider_audits/p36_11_api_football_main_http_observations'
OUT = ROOT / 'artifacts/api_football/observation_identity_v1'
DIRECT_ENDPOINTS = frozenset({
    'fixtures/lineups', 'fixtures/statistics', 'fixtures/events', 'fixtures/players',
})


def identify_fixtures(request, payload):
    """Identity only from actual provider fields and/or actual request fixture parameter."""
    endpoint = request.get('endpoint')
    if endpoint == 'fixtures':
        if not isinstance(payload, dict) or not isinstance(payload.get('response'), list):
            return {}
        found = {}
        for row in payload['response']:
            if not isinstance(row, dict) or not isinstance(row.get('fixture'), dict):
                continue
            identifier = row['fixture'].get('id')
            if type(identifier) not in (str, int) or not str(identifier).isdigit():
                continue
            found[str(identifier)] = row
        return found
    if endpoint in DIRECT_ENDPOINTS:
        params = request.get('parameters') or {}
        identifier = params.get('fixture')
        if type(identifier) in (str, int) and str(identifier).isdigit():
            return {str(identifier): None}
    return {}


def compare_current_raw(raw, original):
    if not isinstance(raw, dict) or not isinstance(original, dict):
        return None
    response = raw.get('response')
    if not isinstance(response, list) or len(response) != 1 or not isinstance(response[0], dict):
        return False
    item = response[0]
    if not isinstance(item.get('fixture'), dict):
        return False
    clean = {k: v for k, v in original.items()
             if k not in ('events', 'statistics', 'lineups', 'players')}
    return item == clean


def get_db_rows(external_ids):
    """SQL reads only canonical identity and CURRENT fixture RAW for given API IDs."""
    if not external_ids:
        return {}
    import django
    # Prefer exact settings module from manage.py, not an assumed package layout.
    source = (ROOT / 'manage.py').read_text()
    match = re.search(r'''setdefault\s*\(\s*['"]DJANGO_SETTINGS_MODULE['"]\s*,\s*['"]([^'"]+)['"]''', source)
    if not match:
        raise RuntimeError('Cannot identify DJANGO_SETTINGS_MODULE from manage.py')
    os.environ['DJANGO_SETTINGS_MODULE'] = match.group(1)
    django.setup()
    from django.db import connection
    from football.models import RawMatchData
    result = defaultdict(list)
    for pos in range(0, len(external_ids), 100):
        batch = list(external_ids)[pos:pos + 100]
        placeholders = ','.join(['%s'] * len(batch))
        sql = f'''
            SELECT e.external_id, m.id, m.status, m.start_timestamp,
                   r.data, r.fetched_at
            FROM public.football_externalmatchid e
            JOIN public.football_match m ON m.id = e.match_id
            LEFT JOIN public.football_rawmatchdata r
              ON r.match_id = m.id AND r.provider = %s AND r.data_type = %s
            WHERE e.provider = %s AND e.external_id::text IN ({placeholders})
        '''
        params = ['api_football', str(RawMatchData.DataType.FIXTURE), 'api_football'] + batch
        with connection.cursor() as cursor:
            cursor.execute(sql, params)
            for ext, mid, status, ko, raw, fetched in cursor.fetchall():
                if isinstance(raw, str):
                    raw = json.loads(raw)
                result[str(ext)].append({
                    'canonical_match_id': mid,
                    'current_status': str(status),
                    'current_kickoff_utc': ko.isoformat() if ko else None,
                    'current_raw': raw,
                    'current_raw_fetched_at': fetched.isoformat() if fetched else None,
                })
    return result


def build_manifest(archive_path, obs, payload, rows):
    ids = identify_fixtures(obs['request'], payload)
    links = []
    for eid, row in sorted(ids.items()):
        candidates = rows.get(eid, [])
        mapping = {x['canonical_match_id'] for x in candidates}
        if len(mapping) != 1 or len(candidates) != 1:
            links.append({'external_fixture_id': eid,
                          'mapping': 'AMBIGUOUS' if len(mapping) > 1 else 'UNMAPPED'})
            continue
        x = candidates[0]
        link = {
            'external_fixture_id': eid,
            'canonical_match_id': x['canonical_match_id'],
            'mapping': 'UNIQUE',
            'current_kickoff_utc': x['current_kickoff_utc'],
            'current_status': x['current_status'],
        }
        if obs['request']['endpoint'] == 'fixtures':
            link['current_raw_exists'] = x['current_raw'] is not None
            link['current_raw_exact_now'] = compare_current_raw(x['current_raw'], row)
            link['current_raw_fetched_at'] = x['current_raw_fetched_at']
        links.append(link)
    return {
        'schema': 'magicscore-api-football-receipt-identity-v1',
        'indexed_at_utc': datetime.now(timezone.utc).isoformat(),
        'observed_at_utc': obs['observed_at_utc'],
        'source_receipt': str(archive_path.relative_to(ROOT)),
        'source_body_sha256': obs['body_sha256'],
        'endpoint': obs['request']['endpoint'],
        'http_status': obs['http_status'],
        'links': links,
        'causality_warning': 'Do not use mutable current_status, current_raw or kickoff as historical facts',
    }


def write_once(path, manifest):
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    payload = (json.dumps(manifest, ensure_ascii=False, indent=2, sort_keys=True,
                          allow_nan=False) + '\n').encode('utf8')
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(fd, 'wb') as f:
        f.write(payload)
        f.flush()
        os.fsync(f.fileno())
    dfd = os.open(path.parent, os.O_RDONLY | os.O_DIRECTORY)
    try:
        os.fsync(dfd)
    finally:
        os.close(dfd)


def run(days=1, *, apply=False):
    from data_collector.api_football.immutable_http_observer import verify_receipt
    now = datetime.now(timezone.utc)
    dates = {(now - timedelta(days=i)).date().isoformat() for i in range(days)}
    paths = sorted(p for day in dates for p in (ARCHIVE / day).glob('*.json.gz'))
    if len(paths) > 2000:
        raise RuntimeError('Receipt index limit exceeded; refuse to read excessively many')
    observations = []
    ids = set()
    stats = Counter()
    for path in paths:
        target = OUT / path.parent.name / (path.name.removesuffix('.json.gz') + '.identity.json')
        if target.exists():
            stats['already_indexed'] += 1
            continue
        obs, body = verify_receipt(path)
        try:
            payload = json.loads(body)
        except (ValueError, UnicodeError):
            payload = None
        found = identify_fixtures(obs.get('request') or {}, payload)
        ids.update(found)
        observations.append((path, target, obs, payload))
    rows = get_db_rows(sorted(ids)) if ids else {}
    for path, target, obs, payload in observations:
        manifest = build_manifest(path, obs, payload, rows)
        links = manifest['links']
        stats['receipts'] += 1
        stats['fixture_ids'] += len(links)
        stats['mapped_unique'] += sum(l['mapping'] == 'UNIQUE' for l in links)
        stats['unmapped_or_ambiguous'] += sum(l['mapping'] != 'UNIQUE' for l in links)
        stats['current_raw_exact'] += sum(l.get('current_raw_exact_now') is True for l in links)
        stats['current_raw_missing'] += sum(l.get('current_raw_exists') is False for l in links)
        if apply:
            try:
                write_once(target, manifest)
                stats['manifests_written'] += 1
            except FileExistsError:
                stats['already_indexed'] += 1
    print('IDENTITY_INDEX:', json.dumps(dict(stats), sort_keys=True))
    print('NO_HTTP / DB_READ_ONLY / QUOTA_0')
    return stats


def main():
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument('--days', type=int, default=1)
    ap.add_argument('--apply', action='store_true', help='Create immutable identity manifests')
    args = ap.parse_args()
    if not 1 <= args.days <= 7:
        ap.error('--days must be 1..7')
    if Path.cwd().resolve() != ROOT:
        raise RuntimeError('Run from /data/projects/football_predictor')
    run(args.days, apply=args.apply)

if __name__ == '__main__':
    main()
