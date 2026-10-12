#!/usr/bin/env python3
"""Magicscore P36.8: bounded, opt-in, ONE-request window watcher.

"next": READ ONLY; prints fresh safe windows in the next 48h.
"watch --live": checks eligibility locally at most once per 60s, checks
provider /status only if due, then asks existing P36.7 live function for ONE
lineups request with shared quota/identity/cutoff guards. Never retries.

NO daemon, systemd timer, migrations, or production code changes.
"""
from __future__ import annotations
import argparse
from datetime import datetime, timedelta, timezone
import os
from pathlib import Path
import sys
import time
from types import SimpleNamespace
from zoneinfo import ZoneInfo

import p36_7_lineup_shadow_observed as pilot

ROOT = Path(__file__).resolve().parents[2]
KYIV = ZoneInfo('Europe/Kyiv')


def preconditions():
    if Path.cwd().resolve() != ROOT:
        raise RuntimeError('Run from the project root')
    # Confirm policy/ledger path without opening or writing the quota ledger.
    pilot.policy(pilot.utcnow())


def scheduled_windows(now):
    """Return future candidate execution times without hitting provider HTTP."""
    raw = pilot.base.production_fixtures()
    fixtures, _ = pilot.base.validate_fixtures(raw, now)
    events = []
    for match in fixtures:
        for horizon, minutes in pilot.CUTOFF_MINUTES.items():
            proposal = {**match, 'horizon': horizon}
            attempt, receipt = pilot.paths(proposal)
            if attempt.exists() or receipt.exists():
                continue
            bounds = next((lo, hi) for label, lo, hi in pilot.base.WINDOWS if label == horizon)
            lo, hi = bounds
            kickoff = pilot.base.as_utc(match['kickoff_utc'])
            opening = kickoff - timedelta(minutes=hi)
            closing = kickoff - timedelta(minutes=minutes,
                                        seconds=pilot.MIN_PRE_CUTOFF_MARGIN_SECONDS)
            # Existing validate_window uses strict > margin, so allow a little room.
            target = kickoff - timedelta(minutes=minutes + 4)
            when = max(now + timedelta(seconds=5), opening + timedelta(seconds=10), target)
            if when >= closing or when <= now:
                continue
            events.append((when, closing, proposal))
    return sorted(events, key=lambda x: (x[0], x[2]['canonical_match_id']))


def show_next(now):
    print('===== P36.8 UPCOMING SAFE WINDOWS (READ ONLY) =====', flush=True)
    print('UTC_NOW:', now.isoformat(), flush=True)
    events = scheduled_windows(now)
    for when, closing, x in events[:12]:
        print('RUN_KYIV:', when.astimezone(KYIV).isoformat(),
              'UNTIL_KYIV:', closing.astimezone(KYIV).isoformat(),
              'HORIZON:', x['horizon'], 'FIXTURE:', x['external_fixture_id'],
              'CANONICAL:', x['canonical_match_id'], 'LEAGUE:', x['tournament'],
              'TIER:', x['tier'], flush=True)
    if not events:
        print('NO FUTURE SAFE WINDOWS IN 48H', flush=True)
    print('HTTP 0 / QUOTA 0 / DB READ ONLY', flush=True)


def due_once():
    now = pilot.utcnow()
    _, ledger, _, _, _, _, picks = pilot.prepare(now)
    available = [x for x in picks
                 if not any(p.exists() for p in pilot.paths(x))]
    if not available:
        return None, ledger
    # Prefer the late horizon for the transport test; the guarded collector
    # independently selects the actual match in this horizon.
    priority = {'T30': 0, 'T60': 1, 'T90': 2}
    available.sort(key=lambda x: (priority[x['horizon']], x['kickoff_utc'],
                                  x['canonical_match_id']))
    return available[0], ledger


def independent_status(ledger):
    if os.getenv('MAGICSCORE_P36_HTTP_OBSERVER') != '1':
        raise RuntimeError('HTTP observer disabled; refusing live request')
    if ledger['ledger_status'] != 'LEDGER_OBSERVED_NOT_PROVIDER_VERIFIED':
        raise RuntimeError('Ledger is unavailable or on the wrong UTC day')
    if ledger['possible_shadow_requests_by_ledger'] < 1:
        raise RuntimeError('No safe shadow quota headroom')

    import requests
    from data_collector.api_football.client import ApiFootballClient

    # This is used only to initialize client credentials for GET /status.
    # The true lineup request is separately charged to the shadow consumer.
    os.environ['API_FOOTBALL_QUOTA_CONSUMER'] = 'match_center'
    client = ApiFootballClient(max_retries=0)
    if not client.api_key:
        raise RuntimeError('API key missing')
    r = requests.get(client.BASE_URL.rstrip('/') + '/status',
                     headers={'x-apisports-key': client.api_key},
                     timeout=(5, 15), allow_redirects=False)
    r.raise_for_status()
    body = r.json()
    if body.get('errors') not in (None, [], {}):
        raise RuntimeError('Provider /status error')
    details = body['response']
    if details['subscription'].get('active') is not True:
        raise RuntimeError('Inactive provider subscription')
    reqs = details['requests']
    limit, used = reqs['limit_day'], reqs['current']
    if type(limit) is not int or limit != 7500 or type(used) is not int or not 0 <= used <= limit:
        raise RuntimeError('Unexpected daily limit or usage')
    checked_at = pilot.utcnow()
    if ledger['ledger_day'] != checked_at.date().isoformat():
        raise RuntimeError('UTC date boundary crossed; refusing live request')
    remaining = limit - used
    if remaining < ledger['ledger_remaining']:
        raise RuntimeError('Provider remaining below conservative local ledger')
    print('PROVIDER_REMAINING:', remaining,
          'LOCAL_REMAINING:', ledger['ledger_remaining'], flush=True)
    return remaining, checked_at.isoformat()


def watch(*, minutes, interval):
    if os.getenv('MAGICSCORE_P36_HTTP_OBSERVER') != '1':
        raise RuntimeError('Export MAGICSCORE_P36_HTTP_OBSERVER=1 explicitly')
    if minutes < 1 or minutes > 720 or interval < 45 or interval > 300:
        raise ValueError('Bounded watch: minutes=1..720; interval=45..300')
    deadline = time.monotonic() + minutes * 60
    checks = 0
    print('===== P36.8 ONE-SHOT WATCH / MAX ONE LINEUP HTTP =====', flush=True)
    print('POLL_SECONDS:', interval, 'MAX_WATCH_MINUTES:', minutes, flush=True)
    while True:
        checks += 1
        item, ledger = due_once()
        if item is not None:
            print('DUE_HORIZON:', item['horizon'],
                  'CANDIDATE_HINT_API_ID:', item['external_fixture_id'],
                  'LEAGUE:', item['tournament'], flush=True)
            remaining, checked_at = independent_status(ledger)
            # Rechecks identity, cutoff and ledger atomically before transport.
            # Does not retry on any error, including a partial response.
            from p36_8_shadow_http_verify import HTTP_ROOT, audit
            existing_http = set(HTTP_ROOT.glob('*/*.json.gz'))
            pilot.live(SimpleNamespace(
                horizon=item['horizon'], confirm_live=True,
                provider_remaining=remaining,
                provider_checked_at=checked_at,
            ))
            new_http = set(HTTP_ROOT.glob('*/*.json.gz')) - existing_http
            if not new_http:
                print('NO NEW OBSERVED HTTP RECEIPT / DO NOT AUTOMATICALLY RETRY', flush=True)
                return 2
            total, paired = audit()
            paired_paths = {x['http_receipt'] for x in paired}
            if len(new_http) != 1 or str(next(iter(new_http))) not in paired_paths:
                print('NEW_HTTP_RECEIPT_NOT_PAIRED: DO NOT RETRY', flush=True)
                return 2
            print('P36.8 ONE-SHOT COMPLETE / NO FURTHER REQUESTS', flush=True)
            return 0
        if time.monotonic() >= deadline:
            print('WATCH_EXPIRED / NO LINEUP HTTP / NO QUOTA DEBIT', flush=True)
            return 0
        if checks == 1 or checks % 10 == 0:
            print('NO DUE MATCHES AT', pilot.utcnow().isoformat(),
                  '/ STILL NO LINEUP HTTP', flush=True)
        time.sleep(min(interval, max(0.0, deadline - time.monotonic())))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('action', choices=('next', 'watch'))
    parser.add_argument('--live', action='store_true', help='Explicit authorization: at most one live lineup query')
    parser.add_argument('--minutes', type=int, default=360)
    parser.add_argument('--interval', type=int, default=60)
    args = parser.parse_args()
    preconditions()
    if args.action == 'next':
        if args.live:
            parser.error('next is read only; do not pass --live')
        show_next(pilot.utcnow())
    else:
        if not args.live:
            parser.error('watch is disabled without --live')
        return watch(minutes=args.minutes, interval=args.interval)
    return 0


if __name__ == '__main__':
    sys.exit(main())
