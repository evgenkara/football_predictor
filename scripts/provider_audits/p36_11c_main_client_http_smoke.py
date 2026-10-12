#!/usr/bin/env python3
"""P36.11C: one API-Football GET via the *patched main client*, verify immutable archive.

Default plan: no HTTP, no DB writes, no quota charge.
--live: one GET /fixtures?id=... using match_center consumer, max_retries=0;
        normal shared-ledger debit and all quota guards remain active.
Does NOT run the Match Center service or modify its configuration.
"""
from __future__ import annotations

import argparse
from datetime import datetime, timezone
import inspect
import json
import os
from pathlib import Path

PROJECT = Path(__file__).resolve().parents[2]
ARCHIVE = PROJECT / 'artifacts/provider_audits/p36_11_api_football_main_http_observations'
ODDS_CONSUMERS = ('odds', 'odds_retry', 'odds_m20')
API_ID = '1562425'


def ledger_preflight(*, ledger, limits, utc_day: str):
    if not isinstance(ledger, dict) or ledger.get('day') != utc_day:
        raise RuntimeError('HOLD: ledger UTC day mismatch')
    if isinstance(ledger.get('quota_header_hold'), dict) and ledger['quota_header_hold'].get('day') == utc_day:
        raise RuntimeError('HOLD: provider_header_anomaly is active')
    remaining = ledger.get('remaining')
    if type(remaining) is not int or not 0 <= remaining <= 7500:
        raise RuntimeError('HOLD: invalid remaining')
    used = ledger.get('used')
    if not isinstance(used, dict):
        raise RuntimeError('HOLD: missing consumer counters')
    consumer = 'match_center'
    count, cap = used.get(consumer, 0), limits.get(consumer)
    if type(count) is not int or type(cap) is not int or count < 0 or count >= cap:
        raise RuntimeError('HOLD: match_center consumer budget exhausted or invalid')
    protected = 500
    for name in ODDS_CONSUMERS:
        total, n = limits.get(name), used.get(name, 0)
        if type(total) is not int or type(n) is not int or n < 0 or n > total:
            raise RuntimeError('HOLD: odds budget invalid')
        protected += total - n
    if remaining <= protected:
        raise RuntimeError('HOLD: protected reserve reached')
    return {'remaining': remaining, 'protected': protected, 'match_center_used': count,
            'match_center_cap': cap}


def get_snapshot(root: Path):
    return {p.resolve() for p in root.glob('*/*.json.gz')} if root.exists() else set()


def verify_new_receipt(root, before, *, fixture_id):
    from data_collector.api_football.immutable_http_observer import verify_receipt
    added = get_snapshot(root) - before
    if len(added) != 1:
        raise RuntimeError(f'EXPECTED EXACTLY ONE IMMUTABLE HTTP RECEIPT; got {len(added)}; do not retry')
    path = next(iter(added))
    info, body = verify_receipt(path)
    request = info.get('request') or {}
    if request.get('endpoint') != 'fixtures':
        raise RuntimeError('ARCHIVE REQUEST ENDPOINT MISMATCH; do not retry')
    parameters = request.get('parameters') or {}
    if str(parameters.get('id')) != str(fixture_id):
        raise RuntimeError('ARCHIVE FIXTURE ID MISMATCH; do not retry')
    if info.get('http_status') != 200:
        print('WARNING: non-200 real HTTP; preserved original response')
    try:
        parsed = json.loads(body)
    except (ValueError, UnicodeError):
        raise RuntimeError('ARCHIVE BODY NOT JSON; do not retry') from None
    if not isinstance(parsed, dict):
        raise RuntimeError('ARCHIVE JSON NOT API ENVELOPE; do not retry')
    response = parsed.get('response')
    count = len(response) if isinstance(response, list) else None
    print('VERIFIED_MAIN_CLIENT_HTTP:', json.dumps({
        'path': str(path), 'endpoint': request['endpoint'], 'fixture_id': str(fixture_id),
        'http_status': info['http_status'], 'observed_at_utc': info['observed_at_utc'],
        'body_sha256': info['body_sha256'], 'body_bytes': len(body),
        'api_response_items': count,
    }, ensure_ascii=False))
    return path


def run(*, live: bool, fixture_id: str):
    if Path.cwd().resolve() != PROJECT:
        raise RuntimeError('Run this script from repository root')
    if not fixture_id.isdecimal() or len(fixture_id) > 12:
        raise RuntimeError('Only a single numeric fixture id is allowed')
    if os.getenv('API_FOOTBALL_QUOTA_CONSUMER') != 'match_center':
        raise RuntimeError('Set API_FOOTBALL_QUOTA_CONSUMER=match_center')
    ledger_env = os.getenv('API_FOOTBALL_QUOTA_LEDGER')
    limit_env = os.getenv('API_FOOTBALL_QUOTA_BUDGETS')
    if not ledger_env or not limit_env:
        raise RuntimeError('Source scripts/api_football_quota_policy.sh before running')
    path = Path(ledger_env)
    if path.resolve() != PROJECT / 'logs/api_football_quota.json':
        raise RuntimeError('Unexpected quota ledger path')
    limits = json.loads(limit_env)
    ledger = json.loads(path.read_text())
    report = ledger_preflight(ledger=ledger, limits=limits,
                              utc_day=datetime.now(timezone.utc).date().isoformat())
    print('===== P36.11C MAIN CLIENT / SINGLE REQUEST =====', flush=True)
    print('MODE:', 'ONE_LIVE_HTTP' if live else 'OFFLINE_PREFLIGHT', flush=True)
    print('API_FIXTURE:', fixture_id)
    print('QUOTA_PREFLIGHT:', report)
    print('EXPECTED_ARCHIVE:', ARCHIVE)
    if not live:
        print('PREFLIGHT PASS / HTTP 0 / QUOTA 0 / DB 0')
        return
    if os.getenv('MAGICSCORE_P36_MAIN_HTTP_ARCHIVE') != '1' or os.getenv('MAGICSCORE_P36_HTTP_OBSERVER') != '1':
        raise RuntimeError('Both observer flags must be explicitly set to 1')
    from data_collector.api_football.client import ApiFootballClient
    from data_collector.api_football.immutable_http_observer import verify_receipt  # noqa: F401
    before = get_snapshot(ARCHIVE)
    client = ApiFootballClient(max_retries=0)
    try:
        if client.quota is None or client.quota.consumer != 'match_center':
            raise RuntimeError('Shared match_center quota not attached')
        if getattr(client.session, '_magicscore_p36_observer', False) is not True:
            raise RuntimeError('Main client HTTP hook is NOT attached')
        sig = inspect.signature(client.get)
        if 'endpoint' not in sig.parameters or 'params' not in sig.parameters:
            raise RuntimeError(f'Unexpected ApiFootballClient.get signature: {sig}')
        print('OBSERVER: ATTACHED / MAX_RETRIES: 0', flush=True)
        # One and only one normal client request. The client itself charges the
        # shared ledger and independently checks quotas while holding its lock.
        client.get(endpoint='fixtures', params={'id': fixture_id})
    except Exception:
        # This error may have happened AFTER an HTTP request. Never auto-retry.
        print('LIVE ERROR: check filesystem receipts and ledger; DO NOT RETRY', flush=True)
        raise
    finally:
        client.session.close()
    verify_new_receipt(ARCHIVE, before, fixture_id=fixture_id)
    print('P36.11C PASS / ONE NORMAL CLIENT GET / NO DB WRITES / NO AUTO RETRY')


def main():
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument('--live', action='store_true', help='Allow exactly one real HTTP GET')
    ap.add_argument('--fixture-id', default=API_ID)
    args = ap.parse_args()
    run(live=args.live, fixture_id=args.fixture_id)


if __name__ == '__main__':
    main()
