#!/usr/bin/env python3
"""LFA P31: offline, immutable-source pre-match fixture targeting.

Run in Magicscore project root:
    PYTHONPATH=scripts/provider_audits python -B scripts/provider_audits/lfa_p31_prematch_target_plan.py

Reads frozen P30 130 receipts and P0 archived calendars; no HTTP/DB/file writes.
Does not claim SAFE canonical identity or causally valid player/lineup history.
"""
from __future__ import annotations

import collections
import datetime as dt
import json
from pathlib import Path

import lfa_p30_one_paid_decision as p30

EXPECTED_SHA = 'f232480995ad0d7c64fcf2a33f6b5d4a0ea261dfd57c4f845fca79ebba4f675f'
EXPECTED_BALANCE = 288
EXPECTED_RECEIPTS = 130


def validated_receipts(root: Path = p30.RUN):
    m = p30.load(root / 'manifest.json')
    if (m.get('plan_sha256') != EXPECTED_SHA
            or p30.sha(m.get('targets')) != EXPECTED_SHA
            or len(m['targets']) != EXPECTED_RECEIPTS):
        raise ValueError('P30 manifest provenance failure')
    out = []
    for i, t in enumerate(m['targets']):
        mk = root / 'attempts' / f"{t['kind']}_{t['key']}.json"
        rp = root / 'receipts' / f"{t['kind']}_{t['key']}.json"
        if not mk.is_file() or not rp.is_file():
            raise ValueError(f'P30 orphan / incomplete receipt: {t["key"]}')
        marker, receipt = p30.load(mk), p30.load(rp)
        if (marker.get('plan_sha256') != EXPECTED_SHA
                or marker.get('target') != t
                or receipt.get('plan_sha256') != EXPECTED_SHA
                or receipt.get('target') != t
                or receipt.get('payload_sha256') != p30.sha(receipt.get('payload'))
                or receipt.get('status') != 200
                or receipt.get('error') is not None
                or not isinstance(receipt.get('payload'), dict)
                or receipt['payload'].get('success') is not True
                or receipt.get('credits_remaining') != 418 - i - 1):
            raise ValueError(f'P30 receipt/credit integrity failure: {t["key"]}')
        out.append((t,receipt))
    if out[-1][1]['credits_remaining'] != EXPECTED_BALANCE:
        raise ValueError('Unexpected observed balance')
    return out


def parse_future_candidates(root: Path, now: dt.datetime):
    """Select future fixtures from frozen P0. Exclude duplicate IDs and incoherent rows."""
    if now.tzinfo is None:
        raise ValueError('now must be timezone aware')
    now = now.astimezone(dt.timezone.utc)
    copies = collections.defaultdict(list)
    for fp in sorted(root.glob('[0-9][0-9]_matches.json')):
        d = p30.load(fp).get('data') or {}
        day = d.get('date')
        if d.get('timezone') != 'UTC' or not isinstance(day,str):
            raise ValueError(f'Unexpected P0 calendar {fp}')
        for item in d.get('matches') or []:
            if isinstance(item,dict) and item.get('id'):
                copies[str(item['id'])].append((day,item))
    if len(copies) != 1723:
        raise ValueError(f'P0 changed: {len(copies)} unique IDs, expected 1723')
    eligible = []
    counts = collections.Counter()
    for mid, entries in copies.items():
        if len(entries) != 1:
            counts['DUPLICATE_SOURCE_ID'] += 1
            continue
        day,item = entries[0]
        if p30.finished(item):
            continue
        kickoff = p30.parse_time(day + 'T' + str(item.get('kickoff') or ''))
        if not kickoff:
            counts['INVALID_UTC_KICKOFF'] += 1
            continue
        hours = (kickoff-now).total_seconds()/3600
        if hours < 0:
            counts['OLD_OR_IN_PROGRESS'] += 1
            continue
        if hours > 96:
            counts['TOO_FAR_FUTURE'] += 1
            continue
        h,a = item.get('home') or {},item.get('away') or {}
        league = item.get('league') or {}
        if not all((h.get('id'), h.get('name'), a.get('id'), a.get('name'), league.get('id'))):
            counts['IDENTIFIER_INCOMPLETE'] += 1
            continue
        eligible.append({
            'lfa_id':mid,'utc_kickoff':kickoff.isoformat(),
            'hours_until_kickoff':round(hours,2),
            'league':str(league.get('name') or ''),'league_id':str(league['id']),
            'home':str(h['name']),'away':str(a['name']),
            'home_id':str(h['id']),'away_id':str(a['id']),
        })
    return eligible,dict(counts)


def select_target_windows(candidates, prior_ids):
    """One target for T1 lineup and a different league for later pre-match context.

    Source calendar times may have a 24h discrepancy; selections are research-only.
    """
    soon = [r for r in candidates if 0.5 <= r['hours_until_kickoff'] <= 2.0]
    later = [r for r in candidates if 6.0 <= r['hours_until_kickoff'] <= 72.0]
    def order(r):
        return (r['lfa_id'] not in prior_ids,
                p30.sha('P31|' + r['lfa_id']))
    soon.sort(key=order)
    later.sort(key=order)
    target_soon = soon[0] if soon else None
    target_later = next((r for r in later if not target_soon or r['league_id'] != target_soon['league_id']),None)
    return {'t1_lineups':target_soon,'prematch_h2h_injuries':target_later}


def main():
    checked = validated_receipts()
    n_random = sum(t['kind']=='detail' and t['stratum']=='RANDOM' for t,r in checked)
    n_diverse = sum(t['kind']=='detail' and t['stratum']=='LEAGUE_DIVERSE' for t,r in checked)
    history = [(t['date'],len((r['payload'].get('data') or {}).get('matches') or []))
               for t,r in checked if t['kind']=='history']
    if (n_random,n_diverse,len(history)) != (100,20,10):
        raise ValueError('P30 population drift')
    now = dt.datetime.now(dt.timezone.utc)
    candidates, excluded = parse_future_candidates(p30.ROOT,now)
    prior = p30.research_link_ids()
    windows = select_target_windows(candidates,prior)
    print('LFA P31 — PREMATCH RESEARCH TARGET PREFLIGHT / STRICT OFFLINE')
    print('P30_FROZEN',EXPECTED_SHA,'VALID_RECEIPTS',len(checked),'RANDOM',n_random,
          'DIVERSE',n_diverse,'HISTORY_DATES',len(history))
    print('P30_LAST_OBSERVED_BALANCE',EXPECTED_BALANCE,'ACTUAL_CURRENT_BALANCE_NOT_VERIFIED')
    print('NOW_UTC',now.isoformat())
    print('ARCHIVED_CALENDAR_FUTURE_0_TO_96H',len(candidates),'EXCLUSIONS',excluded)
    print('PREMATCH_WINDOW_COUNTS',{
        'T1_30_TO_120_MIN':sum(.5<=r['hours_until_kickoff']<=2 for r in candidates),
        'T24_6_TO_72H':sum(6<=r['hours_until_kickoff']<=72 for r in candidates),
    })
    print('RESEARCH_TARGETS (no SAFE or canonical ID):')
    for label,t in windows.items():
        if t:
            obj=dict(t, previous_candidate=t['lfa_id'] in prior)
            print(label, json.dumps(obj,ensure_ascii=False,sort_keys=True))
        else:
            print(label,'NONE_IN_FROZEN_P0 — requires a NEW, quota-governed calendar snapshot')
    print('NEXT: validate future targets first; NO automatic HTTP requests')
    print('HTTP 0 / DB 0 / FILE WRITES 0 / SAFE 0 / PRODUCT 0 / MODEL 0')


if __name__ == '__main__':
    main()
