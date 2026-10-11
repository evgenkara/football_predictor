#!/usr/bin/env python3
"""P30B: forensic audit of frozen P30 LFA detail receipts, zero HTTP/DB/writes.

From /data/projects/football_predictor:
    python -B scripts/provider_audits/lfa_p30b_clock_identity_audit.py

Does not certify canonical match identity. Existing P10/P13 references are a
limited *prior candidate inventory*, not a measurement of match availability.
"""
from __future__ import annotations

import collections
import json
import math
from pathlib import Path

import lfa_p30_one_paid_decision as p30

EXPECTED_PLAN_SHA256 = 'f232480995ad0d7c64fcf2a33f6b5d4a0ea261dfd57c4f845fca79ebba4f675f'
EXPECTED_START_BALANCE = 418
MINUTES_CLOCK_TOLERANCE = 15


def read_json(p):
    return json.loads(Path(p).read_text(encoding='utf-8'))


def read_candidate_inventories(root):
    p10 = read_json(root / 'lfa_p10_group_aware.json')
    p13 = read_json(root / 'lfa_p13_calendar_alias.json')
    a = {str(x['external_id']): x for x in p10['rows']}
    b = {str(x['external_id']): x for x in p13['new_candidates']}
    return a,b


def clock_classification(calendar_time, detail_time):
    a = p30.parse_time(calendar_time)
    b = p30.parse_time(detail_time)
    if a is None or b is None:
        return 'MISSING_OR_INVALID_TIME', None
    diff_minutes = (b - a).total_seconds()/60
    if not math.isfinite(diff_minutes):
        return 'MISSING_OR_INVALID_TIME', None
    if abs(diff_minutes) <= MINUTES_CLOCK_TOLERANCE:
        return 'ALIGNED', diff_minutes
    # Exactly one calendar-day displacement is plausible with known P0 day issues.
    if abs(abs(diff_minutes) - 1440) <= MINUTES_CLOCK_TOLERANCE:
        return 'DAY_SHIFT_24H_REVIEW', diff_minutes
    return 'OTHER_CLOCK_CONFLICT', diff_minutes


def candidate_category(mid, p10, p13):
    if mid in p10:
        return 'P10_PRIOR_CANDIDATE'
    if mid in p13:
        return 'P13_PRIOR_CANDIDATE'
    return 'NOT_IN_PRIOR_P10_P13_INVENTORY'


def audit(root, source_root):
    root=Path(root);source_root=Path(source_root)
    manifest = read_json(root/'manifest.json')
    if (manifest.get('seed') != p30.SEED or
        manifest.get('plan_sha256') != EXPECTED_PLAN_SHA256 or
        p30.sha(manifest.get('targets')) != EXPECTED_PLAN_SHA256):
        raise ValueError('frozen P30 manifest mismatch')
    candidates10,candidates13 = read_candidate_inventories(source_root)
    summary = collections.Counter()
    candidate_by_coverage = collections.defaultdict(collections.Counter)
    matches=[];bad=[]; attempt_index=0; skipped=0
    for t in manifest['targets']:
        marker = root/'attempts'/f"{t['kind']}_{t['key']}.json"
        rp = root/'receipts'/f"{t['kind']}_{t['key']}.json"
        if not marker.exists() and not rp.exists():
            skipped+=1
            continue
        if not marker.exists() or not rp.exists():
            raise ValueError('orphan P30 marker or receipt: '+str(t['key']))
        attempt_index+=1
        m=read_json(marker);r=read_json(rp)
        if (m.get('plan_sha256') != EXPECTED_PLAN_SHA256 or m.get('target') != t or
            r.get('plan_sha256') != EXPECTED_PLAN_SHA256 or r.get('target') != t or
            r.get('payload_sha256') != p30.sha(r.get('payload')) or
            r.get('credits_remaining') != EXPECTED_START_BALANCE-attempt_index or
            r.get('status') != 200 or not isinstance(r.get('payload'),dict) or
            r['payload'].get('success') is not True):
            raise ValueError('P30 receipt provenance or credit continuity failed: '+str(t['key']))
        if t['kind'] == 'history':
            summary['HISTORY_RESPONSES']+=1
            continue
        summary['DETAIL_RESPONSES']+=1
        data=r['payload'].get('data') or {}
        if not isinstance(data,dict) or str(data.get('match_id')) != str(t['id']):
            raise ValueError('LFA fixture ID mismatch: '+str(t['key']))
        home = (data.get('header') or {}).get('home') or {}
        away = (data.get('header') or {}).get('away') or {}
        if (str(home.get('id')) != str(t['home_id']) or
            str(away.get('id')) != str(t['away_id'])):
            raise ValueError('LFA home/away team ID mismatch: '+str(t['key']))
        calendar_time=t['calendar_day']+'T'+t['kickoff']
        raw_time=data.get('match_date')
        clock,offset=clock_classification(calendar_time,raw_time)
        summary['CLOCK_'+clock]+=1
        category=candidate_category(str(t['key']),candidates10,candidates13)
        summary[category]+=1
        core,xg,zero,_=p30.stat_coverage(data)
        summary['CORE_FOUR']+=int(core)
        summary['XG_USABLE']+=int(xg)
        summary['XG_ZERO_REVIEW']+=int(zero)
        cov=('CORE' if core else 'NO_CORE')
        candidate_by_coverage[category][cov]+=1
        score_bad=False
        if t.get('home_score') is not None and t.get('away_score') is not None:
            score_bad=(str(home.get('score')),str(away.get('score'))) != (str(t['home_score']),str(t['away_score']))
        summary['SCORE_MISMATCH']+=int(score_bad)
        if clock != 'ALIGNED' or score_bad:
            bad.append({
                'id':str(t['key']), 'league':t.get('league_name'),
                'clock':clock,'signed_minutes':offset,
                'calendar_utc':calendar_time,'detail_match_date':raw_time,
                'score_mismatch':score_bad,
                'calendar_score':[t.get('home_score'),t.get('away_score')],
                'detail_score':[home.get('score'),away.get('score')],
                'candidate':category,'core':core,'xg':xg,
                'home_name':home.get('name'),'away_name':away.get('name'),
            })
        matches.append((str(t['key']),category,clock))
    if summary['DETAIL_RESPONSES']+summary['HISTORY_RESPONSES']!=attempt_index:
        raise ValueError('attempts count error')
    return {'summary':dict(summary), 'unfetched':skipped,'exceptions':bad,
            'candidate_by_coverage':{k:dict(v) for k,v in candidate_by_coverage.items()},
            'seen_matches':matches,
            'observed_balance':EXPECTED_START_BALANCE-attempt_index}


def main():
    result=audit(p30.RUN,p30.ROOT)
    print('LFA P30B — CLOCK & PRIOR CANDIDATE FORENSICS / READ ONLY')
    print('P30_FROZEN',EXPECTED_PLAN_SHA256)
    print('SUMMARY',result['summary'],'UNFETCHED',result['unfetched'])
    print('LAST_OBSERVED_BALANCE',result['observed_balance'])
    print('COVERAGE_BY_PRIOR_INVENTORY',result['candidate_by_coverage'])
    print('CLOCK_OR_SCORE_EXCEPTIONS',len(result['exceptions']))
    for x in result['exceptions']:
        print(' ',json.dumps(x,sort_keys=True,ensure_ascii=False))
    print('INTERPRETATION: DAY_SHIFT_24H_REVIEW means calendar/detail disagree by ~24h; neither timestamp is automatically trusted')
    print('INTERPRETATION: prior P10/P13 candidate coverage != achievable canonical coverage; 0 SAFE links certified')
    print('NO HTTP / NO DATABASE / NO FILE WRITES / NO SAFE / NO MODEL')

if __name__=='__main__':main()
