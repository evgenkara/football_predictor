#!/usr/bin/env python3
"""Magicscore P35.8: SAFE read-only prematch lineup pilot preflight.

Run from project root, after sourcing scripts/api_football_quota_policy.sh:
  python -B scripts/provider_audits/p35_8_lineup_shadow_preflight.py

No HTTP; no DB write; no quota charge; no changes to timers, ledger, or RAW.
Collecting lineups is NOT implemented/authorized by this preflight.
"""
from __future__ import annotations

from collections import Counter
from datetime import datetime, timezone, timedelta
import json
import os
from pathlib import Path
import re
import subprocess

DATABASE = 'football_predictor'
MAX_ROWS = 5000
MAX_SECONDS = 60
SHADOW_CONSUMER = 'prematch_lineups_shadow'
SHADOW_DAILY_CAP = 40
QUOTA_GLOBAL_BUDGET_CAP = 7000
ODDS_CONSUMERS = ('odds', 'odds_retry', 'odds_m20')
PILOT_CANDIDATE_CAP = 6
PER_TOURNAMENT_CAP = 2

# Post-match response coverage observed on Oct 1-7; NOT prematch proof.
POSTMATCH_HIGH_IDS = frozenset({874, 1142, 496, 364, 47, 361, 41, 255, 248, 113, 125, 362, 740})
POSTMATCH_MIXED_IDS = frozenset({470, 271, 154, 360})
SCHEDULED_STATUSES = frozenset({'scheduled', 'notstarted', 'not_started', 'not started', 'ns', 'upcoming'})
WINDOWS = (("T30", 20, 40), ("T60", 50, 70), ("T90", 80, 100))


def as_utc(value: str) -> datetime:
    if not isinstance(value, str):
        raise ValueError('Timestamp must be ISO string')
    d = datetime.fromisoformat(value.replace('Z', '+00:00'))
    if d.tzinfo is None:
        raise ValueError('Naive timestamp')
    return d.astimezone(timezone.utc)


def horizon_for(minutes: float) -> str | None:
    for label, lo, hi in WINDOWS:
        if lo <= minutes < hi:
            return label
    return None


def tier(tournament_id: int) -> str:
    if tournament_id in POSTMATCH_HIGH_IDS:
        return 'POSTMATCH_HIGH_NOT_PREMATCH_VERIFIED'
    if tournament_id in POSTMATCH_MIXED_IDS:
        return 'POSTMATCH_MIXED'
    return 'UNKNOWN'


def quota_preview(path: Path | None, limits: dict, now: datetime) -> dict:
    if any(type(v) is not int or v < 0 for v in limits.values()):
        raise ValueError('Invalid quota budgets')
    if SHADOW_CONSUMER in limits:
        raise ValueError('Shadow consumer already defined; refusing alternate budget policy')
    configured_sum = sum(limits.values())
    if configured_sum + SHADOW_DAILY_CAP > QUOTA_GLOBAL_BUDGET_CAP:
        raise ValueError('Dedicated shadow budget would exceed 7000 requests')
    result = {
        'configured_budget_total': configured_sum,
        'unused_allocation_within_cap': QUOTA_GLOBAL_BUDGET_CAP - configured_sum,
        'proposed_shadow_daily_cap': SHADOW_DAILY_CAP,
        'budget_after_shadow_proposal': configured_sum + SHADOW_DAILY_CAP,
        'ledger_day': None, 'ledger_remaining': None,
        'ledger_used_by_shadow': None,
        'protected_balance': None,
        'possible_shadow_requests_by_ledger': 0,
        'ledger_status': 'NO_LIVE_QUOTA_AUTHORIZATION',
    }
    if path is None or not path.is_file():
        result['ledger_status'] = 'LEDGER_MISSING'
        return result
    # Ledger writes are atomic os.replace() in existing quota module, so this
    # file read never creates/changes the shared quota ledger or lock.
    doc = json.loads(path.read_text())
    day = now.astimezone(timezone.utc).date().isoformat()
    if doc.get('day') != day:
        result['ledger_status'] = 'LEDGER_DAY_NOT_CURRENT'
        return result
    if type(doc.get('remaining')) is not int or not 0 <= doc['remaining'] <= 7500:
        raise ValueError('Invalid ledger remaining')
    used = doc.get('used')
    if not isinstance(used, dict) or any(type(v) is not int or v < 0 for v in used.values()):
        raise ValueError('Invalid ledger used counters')
    remaining = doc['remaining']
    protected = 500 + sum(max(0, limits.get(c, 0) - used.get(c, 0)) for c in ODDS_CONSUMERS)
    can_do = max(0, min(
        SHADOW_DAILY_CAP - used.get(SHADOW_CONSUMER, 0),
        remaining - protected,
    ))
    result.update({
        'ledger_day': day,
        'ledger_remaining': remaining,
        'ledger_used_by_shadow': used.get(SHADOW_CONSUMER, 0),
        'protected_balance': protected,
        'possible_shadow_requests_by_ledger': can_do,
        'ledger_status': 'LEDGER_OBSERVED_NOT_PROVIDER_VERIFIED',
    })
    return result


def validate_external_id(value) -> str | None:
    v = str(value).strip() if value is not None else ''
    if not re.fullmatch(r'[0-9]{1,16}', v):
        return None
    return v


def validate_fixtures(raw: list[dict], now: datetime):
    """Only return collision-free, future, explicitly scheduled fixtures."""
    seen_matches = {}
    duplicate_ids = set()
    ext_to_matches = {}
    invalid = Counter()
    for x in raw:
        cid, tid, status = x.get('match_id'), x.get('tournament_id'), str(x.get('status') or '').strip().lower()
        ext = validate_external_id(x.get('external_id'))
        if type(cid) is not int or cid <= 0 or type(tid) is not int or tid <= 0 or ext is None:
            invalid['INVALID_ID'] += 1
            continue
        try:
            ko = as_utc(x.get('kickoff_utc'))
        except (ValueError, TypeError):
            invalid['INVALID_KICKOFF'] += 1
            continue
        if not now < ko <= now + timedelta(hours=48):
            invalid['OUTSIDE_NEXT_48H'] += 1
            continue
        if status not in SCHEDULED_STATUSES:
            invalid['NOT_EXPLICITLY_SCHEDULED_' + (status[:30] or 'BLANK')] += 1
            continue
        item = {
            'canonical_match_id': cid,
            'external_fixture_id': ext,
            'tournament_id': tid,
            'tournament': str(x.get('tournament') or '')[:160],
            'kickoff_utc': ko.isoformat(),
            'status': status,
            'minutes_to_kickoff': round((ko - now).total_seconds() / 60, 1),
            'tier': tier(tid),
        }
        if cid in seen_matches:
            duplicate_ids.add(cid)
        else:
            seen_matches[cid] = item
        ext_to_matches.setdefault(ext, set()).add(cid)
    shared_ext = {eid for eid, cids in ext_to_matches.items() if len(cids) > 1}
    eligible = [x for cid, x in seen_matches.items()
                if cid not in duplicate_ids and x['external_fixture_id'] not in shared_ext]
    invalid['DUPLICATE_CANONICAL_ID'] += len(duplicate_ids)
    invalid['SHARED_EXTERNAL_ID'] += len(shared_ext)
    return eligible, invalid


def select_due(fixtures):
    candidates = []
    for fixture in fixtures:
        horizon = horizon_for(fixture['minutes_to_kickoff'])
        if horizon is not None:
            candidates.append({**fixture, 'horizon': horizon})
    tier_priority = {'POSTMATCH_HIGH_NOT_PREMATCH_VERIFIED': 0, 'POSTMATCH_MIXED': 1, 'UNKNOWN': 2}
    horizon_priority = {'T30': 0, 'T60': 1, 'T90': 2}
    candidates.sort(key=lambda x: (horizon_priority[x['horizon']], tier_priority[x['tier']], x['minutes_to_kickoff'], x['canonical_match_id']))
    picks, per_tournament = [], Counter()
    for x in candidates:
        if len(picks) >= PILOT_CANDIDATE_CAP:
            break
        if per_tournament[x['tournament_id']] >= PER_TOURNAMENT_CAP:
            continue
        picks.append(x)
        per_tournament[x['tournament_id']] += 1
    return picks, candidates


SQL = f"""
BEGIN READ ONLY;
SET LOCAL statement_timeout = '30000ms';
SET LOCAL lock_timeout = '3000ms';
SELECT json_build_object('_db', current_database(), '_readonly', current_setting('transaction_read_only'))::text;
WITH upcoming AS MATERIALIZED (
    SELECT m.id, m.start_timestamp, m.status, m.tournament_id,
           t.name AS tournament
    FROM public.football_match AS m
    LEFT JOIN public.football_tournament AS t ON t.id = m.tournament_id
    WHERE m.start_timestamp > now()
      AND m.start_timestamp <= now() + INTERVAL '48 hours'
    ORDER BY m.start_timestamp, m.id
    LIMIT {MAX_ROWS + 1}
)
SELECT json_build_object(
    'match_id', m.id,
    'kickoff_utc', m.start_timestamp,
    'status', m.status,
    'tournament_id', m.tournament_id,
    'tournament', m.tournament,
    'external_id', e.external_id
)::text
FROM upcoming m
JOIN public.football_externalmatchid e ON e.match_id = m.id
WHERE e.provider = 'api_football'
ORDER BY m.start_timestamp, m.id;
ROLLBACK;
"""


def production_fixtures():
    proc = subprocess.run(
        ['sudo', '-u', 'postgres', 'psql', '-X', '-q', '-A', '-t', '-v', 'ON_ERROR_STOP=1', '-d', DATABASE],
        input=SQL, capture_output=True, text=True, timeout=MAX_SECONDS, check=False,
    )
    if proc.returncode:
        raise RuntimeError('PostgreSQL READ ONLY query failed: ' + proc.stderr[-1000:])
    rows = [json.loads(line) for line in proc.stdout.splitlines() if line.strip()]
    if not rows or rows[0] != {'_db': DATABASE, '_readonly': 'on'}:
        raise RuntimeError('Production DB read-only assertion failed')
    if len(rows) - 1 > MAX_ROWS:
        raise RuntimeError('Upcoming candidate cap exceeded; fail closed')
    if any(type(r) is not dict for r in rows[1:]):
        raise RuntimeError('Malformed database row')
    return rows[1:]


def main():
    now = datetime.now(timezone.utc)
    limits_env = os.getenv('API_FOOTBALL_QUOTA_BUDGETS')
    ledger_env = os.getenv('API_FOOTBALL_QUOTA_LEDGER')
    if not limits_env or not ledger_env:
        raise SystemExit('Missing shared quota policy: source scripts/api_football_quota_policy.sh first')
    limits = json.loads(limits_env)
    if not isinstance(limits, dict):
        raise RuntimeError('Quota budgets must be an object')
    ledger = quota_preview(Path(ledger_env), limits, now)
    raw = production_fixtures()
    fixtures, invalid = validate_fixtures(raw, now)
    due, all_due = select_due(fixtures)
    upcoming = sorted(fixtures, key=lambda x: (x['kickoff_utc'], x['canonical_match_id']))
    print('===== MAGICSCORE P35.8 / PREMATCH LINEUP SHADOW PREFLIGHT =====')
    print('UTC_NOW:', now.isoformat())
    print('DATABASE: football_predictor / PostgreSQL READ ONLY')
    print('RAW_UPCOMING_LINK_ROWS:', len(raw), '/ MAX', MAX_ROWS)
    print('STRICT_VALID_FUTURE_FIXTURES:', len(fixtures))
    print('REJECTED:', dict(invalid))
    print('VALID_STATUS_DISTRIBUTION:', dict(Counter(x['status'] for x in fixtures)))
    print('VALID_TIER_DISTRIBUTION:', dict(Counter(x['tier'] for x in fixtures)))
    print('DUE_IN_HORIZON_WINDOWS:', len(all_due), 'T30/T60/T90:', dict(Counter(x['horizon'] for x in all_due)))
    print('PILOT_PREVIEW:', len(due), '/ cap', PILOT_CANDIDATE_CAP)
    for x in due:
        print('DUE', x['horizon'], x['kickoff_utc'], 'T-minus', x['minutes_to_kickoff'],
              '|', x['tournament_id'], x['tournament'], '| canonical', x['canonical_match_id'],
              '| api_fixture', x['external_fixture_id'], '|', x['tier'])
    print('NEXT_VALID_FIXTURES:')
    for x in upcoming[:12]:
        print('NEXT', x['kickoff_utc'], '|', x['tournament_id'], x['tournament'],
              '| canonical', x['canonical_match_id'], '|', x['tier'])
    print('QUOTA:', json.dumps(ledger, sort_keys=True))
    print('PILOT_REQUESTS_EXECUTED: 0 / PILOT_ALLOWED_HTTP: 0')
    print('NO SNAPSHOT WRITES / NO DB WRITES / NO QUOTA CHARGE / NO PRODUCT USE')


if __name__ == '__main__':
    main()
