#!/usr/bin/env python3
"""LFA P18D — forensic of the six immutable P18C API-Football receipts.

Read only. No HTTP, no Django/database access, no changes to existing reports.
Run from football_predictor root:
    python scripts/provider_audits/lfa_p18d_response_forensics.py
"""
from __future__ import annotations

import collections
import hashlib
import json
from datetime import datetime, timezone
from pathlib import Path

BASE = Path('artifacts/provider_audits/lfa_p0_20261010T112604')
SHADOW = BASE / 'p15_shadow_v1'
PLAN = SHADOW / 'p18_api_maturity_preflight.json'
RUN = SHADOW / 'p18c_api_later_maturity'
EXPECTED_IDS = {1506573, 1508156, 1509273, 1506168, 1506070, 1506258}
EXPECTED_COHORT = 'caf612bbad43881bc12744bed5440e9945147af6b7e02cdb8a647f767e1288fa'


def read_json(path):
    return json.loads(path.read_text(encoding='utf-8'))


def digest(obj):
    return hashlib.sha256(json.dumps(obj, sort_keys=True, ensure_ascii=False,
                                     separators=(',', ':')).encode()).hexdigest()


def parse_time(value):
    if not isinstance(value, str):
        return None
    try:
        dt = datetime.fromisoformat(value.replace('Z', '+00:00'))
    except ValueError:
        return None
    if dt.tzinfo is None:
        return None
    return dt.astimezone(timezone.utc)


def classify(payload):
    if not isinstance(payload, dict):
        return 'NOT_DICTIONARY', None
    resp = payload.get('response')
    if not isinstance(resp, list):
        return 'RESPONSE_NOT_LIST', None
    if len(resp) == 0:
        return 'EMPTY_RESPONSE', 0
    if len(resp) == 1:
        return 'ONE_TEAM_BLOCK', 1
    if len(resp) > 2:
        return 'MORE_THAN_TWO_BLOCKS', len(resp)
    return 'TWO_BLOCKS', 2


def inspect():
    if not PLAN.is_file():
        raise SystemExit(f'STOP: missing frozen plan: {PLAN}')
    plan = read_json(PLAN)
    targets = plan.get('targets')
    if (plan.get('p15_cohort_sha256') != EXPECTED_COHORT
        or not isinstance(targets, list) or len(targets) != 6
        or digest(targets) != plan.get('targets_sha256')
        or {int(t['canonical_id']) for t in targets} != EXPECTED_IDS):
        raise SystemExit('STOP: frozen P18A plan mismatch')

    counts = collections.Counter()
    result_field_values = collections.Counter()
    anomalies = []
    print('LFA P18D — API-FOOTBALL RESPONSE SHAPE FORENSICS')
    print('READ ONLY / NO HTTP / NO DATABASE WRITES')
    print('COHORT', EXPECTED_COHORT, 'TARGETS', len(targets))

    for t in targets:
        mid = int(t['canonical_id'])
        api_id = str(t['api_fixture_id'])
        rpath = RUN / 'receipts' / f'{api_id}.json'
        marker = RUN / 'attempts' / f'{api_id}.json'
        if not (rpath.is_file() and marker.is_file()):
            raise SystemExit(f'STOP: missing receipt/attempt marker for {mid}')
        r = read_json(rpath)
        if (r.get('canonical_id') != mid
            or str(r.get('api_fixture_id')) != api_id
            or r.get('lfa_match_id') != str(t['lfa_match_id'])
            or r.get('cohort_sha256') != EXPECTED_COHORT
            or r.get('targets_sha256') != plan['targets_sha256']):
            raise SystemExit(f'STOP: receipt identity mismatch for {mid}')
        payload = r.get('payload')
        if r.get('payload_sha256') != (digest(payload) if payload is not None else None):
            raise SystemExit(f'STOP: checksum mismatch for {mid}')

        classification, nblocks = classify(payload)
        counts[classification] += 1
        if r.get('error'):
            anomalies.append((mid, 'FETCH_ERROR', r['error']))
        errors = payload.get('errors') if isinstance(payload, dict) else None
        if errors:
            anomalies.append((mid, 'API_ERRORS', type(errors).__name__))
        parameters = payload.get('parameters') if isinstance(payload, dict) else None
        fixture_parameter = parameters.get('fixture') if isinstance(parameters, dict) else None
        if fixture_parameter is not None and str(fixture_parameter) != api_id:
            anomalies.append((mid, 'PARAMETER_MISMATCH', str(fixture_parameter)))
        nreported = payload.get('results') if isinstance(payload, dict) else None
        result_field_values[f'{nreported!r}'] += 1
        if isinstance(nreported, int) and isinstance(nblocks, int) and nreported != nblocks:
            anomalies.append((mid, 'RESULTS_COUNT_MISMATCH', f'{nreported} vs {nblocks}'))

        blocks = payload.get('response', []) if isinstance(payload, dict) else []
        teams = []
        if isinstance(blocks, list):
            for b in blocks[:3]:
                if not isinstance(b, dict):
                    teams.append({'invalid_block_type': type(b).__name__})
                    continue
                team = b.get('team') or {}
                stats = b.get('statistics') or []
                teams.append({
                    'team_id': team.get('id') if isinstance(team, dict) else None,
                    'team_name': team.get('name') if isinstance(team, dict) else None,
                    'stat_rows': len(stats) if isinstance(stats, list) else None,
                    'nonempty_stat_rows': sum(1 for x in stats if isinstance(x, dict) and x.get('value') is not None)
                        if isinstance(stats, list) else None,
                })
        fetch = parse_time(r.get('fetched_at_utc'))
        kickoff = parse_time(t.get('canonical_kickoff_utc'))
        maturity_h = round((fetch - kickoff).total_seconds()/3600, 2) if fetch and kickoff else None
        print(f'MATCH {mid} API_FIXTURE {api_id} | {classification} blocks={nblocks} '
              f'api_results={nreported!r} api_errors={bool(errors)} maturity_h={maturity_h} '
              f'raw_sha={str(r.get("payload_sha256"))[:12]}')
        print('  payload_keys:', sorted(payload) if isinstance(payload, dict) else '<not object>')
        print('  parameters:', {'fixture': fixture_parameter} if fixture_parameter is not None else {})
        if teams:
            print('  team_blocks:', teams)

    print('CLASSIFICATIONS:', dict(counts))
    print('API_RESULTS_FIELD:', dict(result_field_values))
    print('ANOMALIES:', anomalies)
    print('INTERPRETATION: EMPTY_RESPONSE + results=0 + no errors means API returned zero statistical blocks.')
    print('NOTE: API-Football fixture IDs and external LFA match links remain research-only.')
    print('NO HTTP / NO DATABASE / NO SAFE PROMOTION')


if __name__ == '__main__':
    inspect()
