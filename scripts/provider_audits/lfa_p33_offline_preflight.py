#!/usr/bin/env python3
"""LFA P33: immutable local preflight, P0/P31/P32 only, zero network/database access.

Run from project root: python -B scripts/provider_audits/lfa_p33_offline_preflight.py
Inputs are the frozen P0 calendar, P31 lineage and P32 receipts/closure.
This does NOT authorize collecting further LFA data or any provider ID mapping.
"""
from __future__ import annotations

from collections import Counter, defaultdict
from datetime import datetime, timedelta, timezone
from hashlib import sha256
from pathlib import Path
import json
import sys

SCHEDULED = frozenset({'scheduled', 'not_started', 'not started', 'upcoming', 'ns'})
WINDOW_DAYS = 8
MIN_LEAD_HOURS = 4
MAX_CANDIDATES = 24
MAX_PER_LEAGUE = 2
MAX_PER_DAY = 4
MAX_PER_COUNTRY = 4


def text_id(x):
    return str(x).strip() if x is not None else ''


def subdict(x):
    return x if isinstance(x, dict) else {}


def label(x):
    if isinstance(x, dict):
        return str(x.get('name') or x.get('title') or x.get('id') or 'UNKNOWN')
    return str(x) if x else 'UNKNOWN'


def status_code(match):
    s = match.get('status')
    if isinstance(s, dict):
        s = s.get('status') or s.get('name') or s.get('code')
    return str(s or 'UNKNOWN').strip().lower()


def future_candidates(matches, now):
    """Select diverse *unverified* candidate IDs, not a frozen HTTP schedule."""
    lo, hi = now + timedelta(hours=MIN_LEAD_HOURS), now + timedelta(days=WINDOW_DAYS)
    eligible = [m for m in matches if lo <= m['kickoff_dt'] <= hi
                and m['status'] in SCHEDULED and m['unique_identity']]
    # Duplicates excluded upstream; keep one prospective record per fixture ID.
    eligible.sort(key=lambda m: (m['kickoff_utc'], m['league_id'], m['lfa_id']))
    selected, lg, dy, co = [], Counter(), Counter(), Counter()
    remaining = eligible.copy()
    # First pass maximises diversity across leagues/countries/days.
    for round_no in (0, 1):
        for item in remaining:
            if len(selected) >= MAX_CANDIDATES:
                break
            if item in selected:
                continue
            lid, day, country = item['league_id'], item['kickoff_utc'][:10], item['country']
            if (lg[lid] >= MAX_PER_LEAGUE or dy[day] >= MAX_PER_DAY
                    or co[country] >= MAX_PER_COUNTRY):
                continue
            if round_no == 0 and (lg[lid] or co[country] or dy[day]):
                continue
            selected.append(item)
            lg[lid] += 1
            dy[day] += 1
            co[country] += 1
        if len(selected) >= MAX_CANDIDATES:
            break
    return [{k: m[k] for k in ('lfa_id', 'kickoff_utc', 'league_id', 'league',
                                'country', 'home_id', 'home', 'away_id', 'away', 'status')}
            for m in selected]


def calendar_inventory(root, parse_time, finished, now):
    paths = sorted(Path(root).glob('[0-9][0-9]_matches.json'))
    if not paths:
        raise RuntimeError('P0 frozen calendar snapshots not found')
    seen = {}
    conflicts = []
    missing = Counter()
    statuses, leagues, countries, days = Counter(), Counter(), Counter(), Counter()
    source_manifest = []
    for fp in paths:
        raw_bytes = fp.read_bytes()
        root_doc = json.loads(raw_bytes)
        data = subdict(root_doc.get('data'))
        if data.get('timezone') != 'UTC' or not isinstance(data.get('matches'), list):
            raise RuntimeError(f'P0 invalid timezone/match-list: {fp.name}')
        day = data.get('date')
        if not isinstance(day, str) or len(day) != 10:
            raise RuntimeError(f'P0 date missing/invalid: {fp.name}')
        source_manifest.append({'filename': fp.name, 'sha256': sha256(raw_bytes).hexdigest(),
                                'date': day, 'rows': len(data['matches'])})
        for m in data['matches']:
            if not isinstance(m, dict):
                missing['not_dict'] += 1
                continue
            mid = text_id(m.get('id'))
            home, away, league = subdict(m.get('home')), subdict(m.get('away')), subdict(m.get('league'))
            h_id, a_id, l_id = text_id(home.get('id')), text_id(away.get('id')), text_id(league.get('id'))
            if not (mid and h_id and a_id and l_id):
                missing['identity_missing'] += 1
                continue
            try:
                ko = parse_time(f"{day}T{m.get('kickoff') or ''}")
                if ko.tzinfo is None:
                    raise ValueError('naive time')
                ko = ko.astimezone(timezone.utc)
            except (ValueError, TypeError, AttributeError):
                missing['kickoff_invalid'] += 1
                continue
            country = label(league.get('country') or league.get('country_name'))
            scode = status_code(m)
            try:
                done = bool(finished(m))
            except (TypeError, KeyError, ValueError):
                missing['status_parse_failure'] += 1
                continue
            signature = (ko.isoformat(), h_id, a_id, l_id)
            if mid in seen:
                if seen[mid]['signature'] != signature:
                    conflicts.append({'lfa_id': mid, 'first': list(seen[mid]['signature']),
                                      'subsequent': list(signature), 'source': fp.name})
                else:
                    missing['same_fixture_multiple_snapshots'] += 1
                continue
            item = {'lfa_id': mid, 'kickoff_dt': ko, 'kickoff_utc': ko.isoformat(),
                    'home_id': h_id, 'home': label(home), 'away_id': a_id,
                    'away': label(away), 'league_id': l_id, 'league': label(league),
                    'country': country, 'status': scode, 'finished': done,
                    'source': fp.name, 'signature': signature, 'unique_identity': True}
            seen[mid] = item
            statuses[scode] += 1
            leagues[f'{l_id} | {item["league"]} | {country}'] += 1
            countries[country] += 1
            days[ko.date().isoformat()] += 1
    # Exclude ALL conflicted IDs from prospective candidates.
    conflicted_ids = {x['lfa_id'] for x in conflicts}
    for key in conflicted_ids:
        seen[key]['unique_identity'] = False
    valid = list(seen.values())
    upcoming = [m for m in valid if m['kickoff_dt'] > now and not m['finished']]
    eligible_now = [m for m in upcoming if m['status'] in SCHEDULED and m['unique_identity']]
    candidates = future_candidates(eligible_now, now)
    return {
        'source_snapshots': source_manifest,
        'snapshot_count': len(paths), 'unique_matches': len(valid),
        'unique_leagues': len({m['league_id'] for m in valid}),
        'missing_or_duplicate': dict(sorted(missing.items())),
        'conflicting_id_count': len(conflicted_ids),
        'conflict_examples': conflicts[:12],
        'status_counts': dict(statuses.most_common()),
        'match_day_counts': dict(sorted(days.items())),
        'country_counts': dict(countries.most_common()),
        'league_counts_top30': dict(leagues.most_common(30)),
        'upcoming_from_archived_P0': len(upcoming),
        'scheduled_upcoming_unconflicted': len(eligible_now),
        'provisional_candidates': candidates,
        'selection_criteria': {'min_lead_hours': MIN_LEAD_HOURS,
                               'max_horizon_days': WINDOW_DAYS,
                               'max_candidates': MAX_CANDIDATES,
                               'max_per_league': MAX_PER_LEAGUE,
                               'max_per_day': MAX_PER_DAY,
                               'max_per_country': MAX_PER_COUNTRY},
    }


def verify_p32(p32, p30):
    """Never call p32.ledger(): its strict final balance is known to fail."""
    records = {}
    for index, phase in enumerate(p32.ORDER):
        attempt, receipt = p32.paths(phase)
        if not attempt.is_file() or not receipt.is_file():
            raise RuntimeError(f'P32 missing immutable attempt/receipt for {phase}')
        marker, rec = p30.load(attempt), p30.load(receipt)
        if (marker.get('phase') != phase or marker.get('target') != p32.TARGET
                or marker.get('source_plan_sha256') != p32.SOURCE_PLAN):
            raise RuntimeError(f'P32 modified attempt marker: {phase}')
        if (rec.get('phase') != phase or rec.get('target') != p32.TARGET
                or rec.get('source_plan_sha256') != p32.SOURCE_PLAN
                or rec.get('payload_sha256') != p30.sha(rec.get('payload'))):
            raise RuntimeError(f'P32 modified receipt: {phase}')
        if phase != 'lineups':
            p32.strict_receipt(phase, rec, p32.BASELINE - index - 1)
        records[phase] = rec
    last = records['lineups']
    data = subdict(subdict(last.get('payload')).get('data'))
    if (last.get('http_status') != 200 or last.get('error') is not None
            or subdict(last.get('payload')).get('success') is not True
            or last.get('credits_remaining') is not None
            or subdict(last.get('payload')).get('credits_remaining') is not None
            or text_id(data.get('match_id')) != p32.TARGET['lfa_id']
            or data.get('lineups') is not None
            or data.get('message') != 'Lineups not available'):
        raise RuntimeError('P32 lineup observation differs from forensic closure')
    closure = p32.RUN / 'p32_forensic_closure_v1.json'
    if not closure.is_file():
        raise RuntimeError('P32 immutable closure missing')
    close_doc = p30.load(closure)
    if (close_doc.get('status') != 'CLOSED_WITH_UNVERIFIED_FINAL_BALANCE'
            or close_doc.get('source_plan_sha256') != p32.SOURCE_PLAN
            or close_doc.get('last_verified_balance') != 285):
        raise RuntimeError('P32 closure metadata inconsistent')
    h2h = subdict(records['h2h']['payload'].get('data'))
    injuries = subdict(records['injuries']['payload'].get('data'))
    def count_list(val):
        return len(val) if isinstance(val, list) else None
    return {
        'source_plan_sha256': p32.SOURCE_PLAN,
        'closure_sha256': sha256(closure.read_bytes()).hexdigest(),
        'p32_target_id': p32.TARGET['lfa_id'],
        'phase_http_status': {phase: rec['http_status'] for phase, rec in records.items()},
        'strictly_validated_phases': list(p32.ORDER[:3]),
        'lineups_receipt_sha_valid': True,
        'lineups_t_minus_minutes': last.get('minutes_until_kickoff'),
        'lineups_observation': 'LINEUPS_NOT_AVAILABLE_ONE_MATCH_ONE_TIME',
        'lineups_provider_message': data['message'],
        'lineups_balance_known': False,
        'last_confirmed_balance': 285,
        'h2h_previous_matches': count_list(h2h.get('h2h')),
        'home_form_previous_matches': count_list(h2h.get('home_form')),
        'away_form_previous_matches': count_list(h2h.get('away_form')),
        'injuries_payload_shape': type(injuries.get('injuries')).__name__,
        'injuries_coverage': 'NOT_VERIFIED',
    }


def main():
    import lfa_p32_prematch_prospective_probe as p32
    p30 = p32.p30
    # Verify immutable P31 lineage and P0 target identity before any analysis.
    p32.frozen_source_check()
    p32_report = verify_p32(p32, p30)
    now = datetime.now(timezone.utc)
    inventory = calendar_inventory(p30.ROOT, p30.parse_time, p30.finished, now)
    report = {
        'stage': 'LFA_P33_OFFLINE_PREFLIGHT_V1',
        'created_at_utc': now.isoformat(),
        'mode': 'READ_ONLY_INPUTS / NO_NETWORK / NO_DJANGO / NO_DB / NO_MODEL / NO_PRODUCT',
        'source_type': 'ARCHIVED_P0_CALENDAR_NOT_FRESH_LIVE_AVAILABILITY',
        'no_http_authorized': True,
        'provider_credit_available': 'UNKNOWN_LAST_P32_BALANCE_UNVERIFIED',
        'canonical_fixture_mapping': 'NOT_VERIFIED',
        'population_coverage': 'NOT_MEASURED',
        'cross_provider_delta': 'NOT_MEASURED',
        'p32_evidence': p32_report,
        'p0_inventory': inventory,
        'next_gate': 'FIRST_REVIEW_CANDIDATE_DIVERSITY_AND_VERIFY_CREDIT_BALANCE_BEFORE_ANY_P33_HTTP',
    }
    output = p32.RUN.parent / 'p33_offline_preflight_v1' / 'p33_offline_inventory_v1.json'
    output.parent.mkdir(parents=True, exist_ok=True)
    if output.exists():
        raise RuntimeError(f'Immutable P33 output exists: {output} (do not overwrite)')
    p30.write_once(output, report)
    print('LFA P33 OFFLINE PREFLIGHT: PASS')
    print('REPORT:', output)
    print('P0 snapshots:', inventory['snapshot_count'])
    print('Unique matches:', inventory['unique_matches'])
    print('Unique leagues:', inventory['unique_leagues'])
    print('Upcoming in archived P0:', inventory['upcoming_from_archived_P0'])
    print('Scheduled upcoming:', inventory['scheduled_upcoming_unconflicted'])
    print('Provisional candidates:', len(inventory['provisional_candidates']))
    print('Conflicting IDs:', inventory['conflicting_id_count'])
    print('P32: lineups unavailable at T-minus', p32_report['lineups_t_minus_minutes'])
    print('PROVIDER BALANCE: UNKNOWN | NO HTTP AUTHORIZED')
    for item in inventory['provisional_candidates'][:12]:
        print('CANDIDATE', item['kickoff_utc'], item['country'], item['league'],
              '|', item['home'], '-', item['away'], '|', item['lfa_id'])
    print('HTTP 0 / DB 0 / MODEL 0 / PRODUCT 0')


if __name__ == '__main__':
    try:
        main()
    except Exception as exc:
        print(f'P33 STOP: {exc}', file=sys.stderr)
        sys.exit(2)
