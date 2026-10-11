#!/usr/bin/env python3
"""P36.7: instrumented P35.15, identical guarded shadow behavior plus HTTP archive.

PREVIEW: python -B scripts/provider_audits/p35_10_prematch_lineup_shadow.py plan

Observer OFF unless MAGICSCORE_P36_HTTP_OBSERVER=1. No timers, no model/product/DB writes. Live is deliberately gated by two
explicit flags plus a fresh independently checked provider balance; does not
change the project's quota policy file. Run only after reviewing the plan.

This version deliberately shares P35.10 immutable attempt/receipt paths so no
fixture/horizon can be charged twice across versions.

The current API-Football client must charge shared DailyQuota *before* sending
requests. Every attempted (fixture,horizon) is permanently marked BEFORE
transport to prevent accidental double charges after a crash/timeout.
"""
from __future__ import annotations

import argparse
from contextlib import contextmanager
from datetime import datetime, timezone, timedelta
import fcntl
from hashlib import sha256
import json
import os
from pathlib import Path
import re

import p35_8_lineup_shadow_preflight as base

ROOT = Path(__file__).resolve().parents[2]
RUN_ROOT = ROOT / 'artifacts' / 'provider_audits' / 'p35_10_prematch_lineup_shadow_v1'
CONSUMER = base.SHADOW_CONSUMER
DAILY_CAP = base.SHADOW_DAILY_CAP
MAX_PER_EXECUTION = 1
SAFETY_BUFFER = 500
MAX_BALANCE_AGE_SECONDS = 600
# Finish a request before the model's cutoff, not merely before kickoff.
# Extra margin protects slow HTTP responses and pretransport checks.
MIN_PRE_CUTOFF_MARGIN_SECONDS = 120
CUTOFF_MINUTES = {'T90': 90, 'T60': 60, 'T30': 30}
HORIZON_PRIORITY = {'T90': 0, 'T60': 1, 'T30': 2}


def utcnow():
    return datetime.now(timezone.utc)


def digest(data):
    encoded = json.dumps(data, ensure_ascii=False, sort_keys=True,
                         separators=(',', ':'), allow_nan=False).encode('utf-8')
    return sha256(encoded).hexdigest()


def write_once(path: Path, data: dict):
    """Persist a single immutable receipt using O_EXCL + fsync."""
    path.parent.mkdir(parents=True, exist_ok=True)
    data_bytes = (json.dumps(data, ensure_ascii=False, indent=2,
                             sort_keys=True, allow_nan=False) + '\n').encode('utf-8')
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    try:
        with os.fdopen(fd, 'wb') as out:
            out.write(data_bytes)
            out.flush()
            os.fsync(out.fileno())
    finally:
        # fdopen closes its fd, even on I/O errors.
        pass
    dirfd = os.open(path.parent, os.O_RDONLY | os.O_DIRECTORY)
    try:
        os.fsync(dirfd)
    finally:
        os.close(dirfd)


@contextmanager
def commit_lock():
    RUN_ROOT.mkdir(parents=True, exist_ok=True)
    lockfile = RUN_ROOT / '.commit.lock'
    with lockfile.open('a') as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError as exc:
            raise RuntimeError('Another P35.10 commit is running; NO HTTP') from exc
        try:
            yield
        finally:
            fcntl.flock(lock, fcntl.LOCK_UN)


def paths(item):
    kickoff = base.as_utc(item['kickoff_utc'])
    ext = base.validate_external_id(item['external_fixture_id'])
    cid = item['canonical_match_id']
    label = item['horizon']
    if ext is None or type(cid) is not int or cid <= 0 or label not in ('T30','T60','T90'):
        raise ValueError('Malformed proposed candidate')
    stem = f'{cid}_{ext}_{label}'
    folder = RUN_ROOT / kickoff.date().isoformat()
    return folder / (stem + '.attempt.json'), folder / (stem + '.receipt.json')


def validate_window(item, expected, now):
    """Revalidate strictly *before each transport*, not merely when planning."""
    kickoff = base.as_utc(item['kickoff_utc'])
    if item['status'] not in base.SCHEDULED_STATUSES or kickoff <= now:
        raise ValueError('No longer explicitly scheduled in the future')
    minutes = (kickoff - now).total_seconds() / 60
    actual = base.horizon_for(minutes)
    if actual != expected:
        raise ValueError(f'Outside frozen {expected} window: T-minus={minutes:.2f}')
    if expected not in CUTOFF_MINUTES:
        raise ValueError('Unrecognized causal cutoff')
    time_left_at_cutoff = (kickoff - timedelta(minutes=CUTOFF_MINUTES[expected]) - now).total_seconds()
    if time_left_at_cutoff <= MIN_PRE_CUTOFF_MARGIN_SECONDS:
        raise ValueError(f'Too late for {expected} causal cutoff: T-minus={minutes:.2f}')
    return round(minutes, 3)


def policy(now, require_live=False):
    if Path.cwd().resolve() != ROOT:
        raise ValueError('Run from canonical project root')
    if os.getenv('PROJECT') != str(ROOT):
        raise ValueError('export PROJECT="$PWD" before sourcing quota policy')
    fp = os.getenv('API_FOOTBALL_QUOTA_LEDGER')
    if not fp or Path(fp).resolve() != (ROOT / 'logs/api_football_quota.json').resolve():
        raise ValueError('Shared quota ledger path mismatch; NO HTTP')
    raw = os.getenv('API_FOOTBALL_QUOTA_BUDGETS')
    if not raw:
        raise ValueError('Quota budget policy not sourced')
    limits = json.loads(raw)
    if not isinstance(limits, dict):
        raise ValueError('Invalid quota budget mapping')
    snapshot = base.quota_preview(Path(fp), limits, now)
    if require_live:
        if snapshot['ledger_status'] != 'LEDGER_OBSERVED_NOT_PROVIDER_VERIFIED':
            raise ValueError(f'Quota ledger unavailable: {snapshot["ledger_status"]}')
        if snapshot['possible_shadow_requests_by_ledger'] < 1:
            raise ValueError('Protected quota headroom exhausted')
    if sum(limits.values()) + DAILY_CAP > base.QUOTA_GLOBAL_BUDGET_CAP:
        raise ValueError('Global quota allocation cannot fit shadow')
    return limits, snapshot


def provider_balance_gate(now, confirmed_remaining, checked_at, ledger):
    """Human verified provider balance is required; ledger alone never authorizes live."""
    if type(confirmed_remaining) is not int or not 0 <= confirmed_remaining <= 7500:
        raise ValueError('Provider remaining must be an independently verified integer')
    checked = base.as_utc(checked_at)
    age = (now - checked).total_seconds()
    if age < -30 or age > MAX_BALANCE_AGE_SECONDS:
        raise ValueError('Provider balance evidence is stale or future-dated')
    # The floor protects existing odds allocations plus safety; the real
    # DailyQuota.charge() is authoritative at the moment of transport.
    floor = max(SAFETY_BUFFER, ledger['protected_balance'])
    if confirmed_remaining <= floor + 1:
        raise ValueError('Provider-verified balance too low for protected reserve')
    return {'provider_remaining_manually_confirmed': confirmed_remaining,
            'provider_balance_checked_at_utc': checked.isoformat(),
            'local_ledger_remaining_observed': ledger['ledger_remaining'],
            'protected_floor': floor,
            'provider_balance_attestation': 'MANUAL_NOT_CRYPTOGRAPHIC'}


def parse_lineup_payload(payload):
    """Separate empty, partial, full responses; no fabricated success."""
    if not isinstance(payload, dict):
        return {'status': 'INVALID_PAYLOAD', 'teams': 0, 'xi_counts': []}
    errors = payload.get('errors')
    if errors not in (None, [], {}):
        return {'status': 'API_ERROR', 'teams': 0, 'xi_counts': []}
    response = payload.get('response')
    if not isinstance(response, list):
        return {'status': 'MALFORMED_RESPONSE', 'teams': 0, 'xi_counts': []}
    if type(payload.get('results')) is int and payload['results'] != len(response):
        return {'status': 'INCONSISTENT_RESULTS', 'teams': len(response), 'xi_counts': []}
    counts, ids = [], []
    for team in response:
        if not isinstance(team, dict):
            return {'status': 'MALFORMED_RESPONSE', 'teams': len(response), 'xi_counts': []}
        start = team.get('startXI')
        counts.append(len(start) if isinstance(start, list) else 0)
        meta = team.get('team')
        ids.append(str(meta.get('id')) if isinstance(meta, dict) and meta.get('id') is not None else None)
    status = 'EMPTY' if not response else 'PARTIAL'
    if len(response) == 2 and len(set(ids)) == 2 and all(x is not None for x in ids) and all(n == 11 for n in counts):
        status = 'BOTH_XI11_UNVERIFIED_TEAM_MAPPING'
    return {'status': status, 'teams': len(response), 'xi_counts': counts,
            'external_team_ids': ids}


def prepare(now, require_live=False, requested_horizon=None):
    limits, ledger = policy(now, require_live=require_live)
    raw = base.production_fixtures()  # PostgreSQL BEGIN READ ONLY, via sudo -u postgres.
    fixtures, rejected = base.validate_fixtures(raw, now)
    selected, eligible = base.select_due(fixtures)
    # Restrict to observations genuinely available at the named model cutoff.
    # Post-cutoff requests from previous P35.10 remain valid RAW but excluded here.
    cutoff_eligible = []
    for x in eligible:
        if requested_horizon and x['horizon'] != requested_horizon:
            continue
        try:
            validate_window(x, x['horizon'], now)
        except ValueError:
            continue
        cutoff_eligible.append(x)
    # A small pilot with stronger post-match coverage evidence before UNKNOWN.
    rank = {'POSTMATCH_HIGH_NOT_PREMATCH_VERIFIED': 0,
            'POSTMATCH_MIXED': 1, 'UNKNOWN': 2}
    # Use all eligible candidates to avoid the preliminary T30 cap starving
    # strong-evidence leagues that have T60/T90 windows available.
    from collections import Counter
    by_league = Counter()
    ordered = []
    for x in sorted(cutoff_eligible, key=lambda row: (
            HORIZON_PRIORITY[row['horizon']], rank[row['tier']],
            row['kickoff_utc'], row['canonical_match_id'])):
        if by_league[x['tournament_id']] >= base.PER_TOURNAMENT_CAP:
            continue
        ordered.append(x)
        by_league[x['tournament_id']] += 1
        if len(ordered) >= base.PILOT_CANDIDATE_CAP:
            break
    return limits, ledger, raw, fixtures, rejected, cutoff_eligible, ordered


def confirm_identity_fresh(item):
    """Re-query canonical fixture identity and kickoff; never accept stale plan."""
    rows = base.production_fixtures()
    matches = [r for r in rows if r.get('match_id') == item['canonical_match_id']]
    valid, _ = base.validate_fixtures(rows, utcnow())
    found = [x for x in valid
             if x['canonical_match_id'] == item['canonical_match_id']
             and x['external_fixture_id'] == item['external_fixture_id']
             and x['kickoff_utc'] == item['kickoff_utc']
             and x['status'] == item['status']]
    if len(matches) != 1 or len(found) != 1:
        raise ValueError('Canonical kickoff, ID, status, or identity changed; NO HTTP')


def call_provider(item, expected):
    """Only function that can perform HTTP, and only in explicit commit mode."""
    from data_collector.api_football.client import ApiFootballClient
    client = ApiFootballClient(max_retries=0, min_request_interval=0.35)
    quota = getattr(client, 'quota', None)
    if quota is None or getattr(quota, 'consumer', None) != CONSUMER:
        raise RuntimeError('Real API client is not bound to shared quota consumer')
    if quota.limits.get(CONSUMER) != DAILY_CAP:
        raise RuntimeError('Quota policy not applied to client')
    # P36.7: archive the REAL HTTP response before this collector parses it.
    # Opt-in ONLY; the original P35.15 script remains unchanged.
    from p36_7_immutable_http_observer import install_response_observer
    install_response_observer(
        client,
        ROOT / 'artifacts' / 'provider_audits' /
        'p36_7_api_football_http_observations',
    )
    def before_transport():
        validate_window(item, expected, utcnow())
    payload = client.get('fixtures/lineups',
                         {'fixture': item['external_fixture_id']},
                         use_cache=False, before_request=before_transport)
    return payload, getattr(client, 'daily_remaining', None), getattr(client, 'request_count', None)


def live(args):
    if os.environ.get('MAGICSCORE_P36_HTTP_OBSERVER') != '1':
        raise ValueError('NO HTTP: MAGICSCORE_P36_HTTP_OBSERVER=1 required')
    if not args.confirm_live or args.provider_remaining is None or not args.provider_checked_at:
        raise ValueError('NO HTTP: --confirm-live, --provider-remaining, and --provider-checked-at are mandatory')
    with commit_lock():
        now = utcnow()
        limits, ledger, raw, fixtures, rejected, eligible, picks = prepare(
            now, require_live=True, requested_horizon=args.horizon)
        evidence = provider_balance_gate(now, args.provider_remaining, args.provider_checked_at, ledger)
        if not picks:
            print('NO DUE MATCHES / HTTP 0 / NO QUOTA CHARGE')
            return
        # One direct API endpoint call per manual execution; never background mode.
        item = next((x for x in picks if not paths(x)[0].exists() and not paths(x)[1].exists()), None)
        if item is None:
            print('ALL CURRENT DUE MATCH/HORIZONS ALREADY ATTEMPTED / HTTP 0')
            return
        validate_window(item, item['horizon'], utcnow())
        confirm_identity_fresh(item)
        validate_window(item, item['horizon'], utcnow())
        attempt_path, receipt_path = paths(item)
        if attempt_path.exists() or receipt_path.exists():
            raise ValueError('Immutable attempt/receipt already exists; NO RETRY')
        # Do not overwrite shared production policy. Only this process gets
        # the dedicated consumer, while DailyQuota still debits same ledger.
        process_limits = {**limits, CONSUMER: DAILY_CAP}
        os.environ['API_FOOTBALL_QUOTA_BUDGETS'] = json.dumps(process_limits)
        os.environ['API_FOOTBALL_QUOTA_CONSUMER'] = CONSUMER
        started = utcnow()
        write_once(attempt_path, {'version': 1, 'kind': 'P35_10_ATTEMPT',
                                  'target': item, 'started_at_utc': started.isoformat(),
                                  'balance_evidence': evidence,
                                  'http_endpoint': 'fixtures/lineups',
                                  'cache': False, 'max_retries': 0,
                                  'model_use': False, 'product_use': False})
        payload = None
        remaining = None
        request_count = None
        failure = None
        try:
            payload, remaining, request_count = call_provider(item, item['horizon'])
            if not isinstance(payload, dict):
                failure = 'INVALID_PAYLOAD_TYPE'
        except Exception as exc:
            # Exception class ONLY; no URL/key/params potentially containing secrets.
            failure = type(exc).__name__
        completed = utcnow()
        result = {'version': 1, 'kind': 'P35_10_RECEIPT', 'target': item,
                  'attempt_sha256': sha256(attempt_path.read_bytes()).hexdigest(),
                  'completed_at_utc': completed.isoformat(),
                  'transport_error_type': failure,
                  'client_requests_count': request_count,
                  'client_last_remaining': remaining,
                  'payload': payload,
                  'payload_sha256': digest(payload) if payload is not None else None,
                  'lineup_summary': parse_lineup_payload(payload),
                  'causality': ('PRE_KICKOFF' if completed < base.as_utc(item['kickoff_utc'])
                                else 'POST_KICKOFF_REJECT_FOR_MODELS'),
                  'causal_for_requested_cutoff': (
                      completed <= base.as_utc(item['kickoff_utc']) -
                      timedelta(minutes=CUTOFF_MINUTES[item['horizon']])),
                  'observed_t_minus_minutes': round(
                      (base.as_utc(item['kickoff_utc']) - completed).total_seconds() / 60, 3),
                  'api_auth': 'SHARED_DAILY_QUOTA',
                  'source_identity': 'EXISTING_API_FOOTBALL_EXTERNAL_MATCH_ID',
                  'product_use': False, 'model_use': False}
        write_once(receipt_path, result)
        print('P36.7 P35 RECEIPT:', receipt_path)
        print('RESULT:', result['lineup_summary']['status'],
              'ERROR:', failure, 'CLIENT REQUESTS:', request_count)
        print('CAUSAL_FOR_CUTOFF:', result['causal_for_requested_cutoff'],
              'OBSERVED_T_MINUS:', result['observed_t_minus_minutes'])
        print('RAW ONLY / NO DB WRITES / NO MODEL / NO PRODUCT')


def plan(args):
    now = utcnow()
    limits, ledger, raw, fixtures, rejected, eligible, picks = prepare(
        now, requested_horizon=args.horizon)
    print('===== MAGICSCORE P36.7 / STRICT CUTOFF + HTTP SHADOW PLAN =====')
    print('REQUESTED_HORIZON:', args.horizon or 'ALL',
          'MIN_PRE_CUTOFF_MARGIN_SECONDS:', MIN_PRE_CUTOFF_MARGIN_SECONDS)
    print('NOW_UTC:', now.isoformat())
    print('READ_ONLY_DB:', base.DATABASE, 'RAW_ROWS:', len(raw), 'VALID:', len(fixtures))
    print('DUE_TOTAL:', len(eligible), 'PILOT_PREVIEW:', len(picks), 'MAX_LIVE_PER_RUN:', MAX_PER_EXECUTION)
    print('REJECTED:', dict(rejected))
    print('LEDGER:', json.dumps(ledger, sort_keys=True))
    print('NEW_CONSUMER:', CONSUMER, 'CAP:', DAILY_CAP,
          'BUDGET_TOTAL_WITH_SHADOW:', sum(limits.values()) + DAILY_CAP)
    for item in picks:
        attempt_path, receipt_path = paths(item)
        print('DUE', item['horizon'], item['kickoff_utc'],
              'API_ID', item['external_fixture_id'],
              'CANONICAL', item['canonical_match_id'],
              'TOURNAMENT', item['tournament_id'], item['tournament'],
              'TIER', item['tier'],
              'ALREADY_ATTEMPTED', attempt_path.exists() or receipt_path.exists())
    print('HTTP 0 / DB WRITES 0 / SNAPSHOT WRITES 0 / QUOTA CHARGE 0')
    print('LIVE GATE: REQUIRES CURRENT INDEPENDENT PROVIDER BALANCE + EXPLICIT FLAGS')


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('action', choices=('plan', 'commit'))
    parser.add_argument('--confirm-live', action='store_true')
    parser.add_argument('--horizon', choices=('T90', 'T60', 'T30'),
                        help='Only consider this cutoff horizon; other windows excluded')
    parser.add_argument('--provider-remaining', type=int)
    parser.add_argument('--provider-checked-at', type=str)
    args = parser.parse_args()
    if args.action == 'plan':
        plan(args)
    else:
        live(args)


if __name__ == '__main__':
    main()
