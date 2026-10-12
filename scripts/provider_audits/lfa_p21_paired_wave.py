#!/usr/bin/env python3
"""LFA P21: 12 new paired matches from immutable P19, excluding all P20 pilot fixtures.

Modes: P21_MODE=plan|collect|report (default plan).
Run from project root with Django initialized, using:
  python manage.py shell -c "import runpy;runpy.run_path('scripts/provider_audits/lfa_p21_paired_wave.py',run_name='__main__')"

No ORM writes. No HTTP outside explicit collect. P19/P20 receipts unmodified.
Quota is shared API-Football DailyQuota historical_repair; LFA initial observed 430,
reserve >=418. Single-use attempt marker per target; no automatic retries.
"""
from __future__ import annotations

import fcntl
import json
import math
import os
import sys
import time
from collections import Counter
from datetime import datetime, timezone
from pathlib import Path

SCRIPT_DIR = str(Path(__file__).resolve().parent)
if SCRIPT_DIR not in sys.path:
    sys.path.insert(0, SCRIPT_DIR)
import lfa_p20_paired_pilot as p20
from lfa_p18c_api_maturity_recheck import lfa_pairs

P20_DIR = p20.RUN
RUN = p20.P19 / 'p21_paired_wave_v1'
N = 12
CORE = p20.CORE
BASE_LFA = 430  # Last observed at P20 pilot; verified from P20 receipt at runtime.
RESERVE_LFA = 418
MAX_GAP_S = p20.MAX_GAP_SECONDS
FIELDS = ('canonical_id', 'research_bucket', 'canonical_kickoff_utc',
          'lfa_home_id', 'lfa_away_id', 'api_raw_core', 'league_key')


def validate_p20():
    """Requires completed eight-pair P20 pilot and valid LFA receipts."""
    p19 = p20.require_manifest()
    pp = p20.load(P20_DIR / 'pilot_manifest.json')
    targets = pp.get('targets')
    if (pp.get('p19_cohort') != p20.COHORT or not isinstance(targets, list)
            or len(targets) != 8 or p20.sha(targets) != pp.get('pilot_sha256')):
        raise SystemExit('STOP: frozen P20 pilot missing/corrupted')
    known = {r['external_id']: r for r in p19['targets']}
    if (len({r['external_id'] for r in targets}) != 8
            or len({int(r['canonical_id']) for r in targets}) != 8
            or any(r['external_id'] not in known or any(r[k] != known[r['external_id']][k]
                       for k in FIELDS) for r in targets)):
        raise SystemExit('STOP: P20 identities inconsistent with P19')
    seen = []
    for row in targets:
        mid = str(row['external_id'])
        for src in ('LFA', 'API'):
            file = P20_DIR / 'receipts' / f'{mid}.{src.lower()}.json'
            if not file.is_file():
                raise SystemExit('STOP: incomplete P20 pilot receipts')
            rec = p20.load(file)
            if (rec.get('source') != src or rec.get('external_id') != mid or
                rec.get('canonical_id') != row['canonical_id'] or
                rec.get('cohort_sha256') != p20.COHORT or
                rec.get('payload_sha256') != p20.sha(rec.get('payload'))):
                raise SystemExit('STOP: P20 receipt integrity failed')
            if src == 'LFA':
                fetched = p20.parse_date(rec.get('fetched_at_utc'))
                bal = rec.get('credits_remaining')
                if fetched is None or type(bal) is not int:
                    raise SystemExit('STOP: P20 credit receipt invalid')
                seen.append((fetched, bal))
    observed = sorted(seen)[-1][1]
    if observed != BASE_LFA:
        raise SystemExit(f'STOP: P20 last observed balance {observed}, expected {BASE_LFA}')
    return p19, pp


def select_wave(candidates, previous, n=N):
    """Choose six API_CORE and six API_GAP, spread over league and research method."""
    excluded_id = {r['external_id'] for r in previous}
    excluded_canonical = {int(r['canonical_id']) for r in previous}
    excluded_api_fixture = {str(r.get('api_fixture_id')) for r in previous}
    candidates = [r for r in candidates if r['external_id'] not in excluded_id
                  and int(r['canonical_id']) not in excluded_canonical
                  and str(r['api_fixture_id']) not in excluded_api_fixture]
    if len({r['external_id'] for r in candidates}) != len(candidates) or n % 2:
        raise ValueError('Non-unique candidates or odd n')
    used_leagues = {r['league_key'] for r in previous}
    chosen, used_buckets = [], Counter()
    for core in (True, False):
        pool = [x for x in candidates if bool(x['api_raw_core']) == core]
        chosen_ids = {x['external_id'] for x in chosen}
        for _ in range(n//2):
            options = [r for r in pool if r['external_id'] not in chosen_ids]
            if not options:
                raise ValueError('Insufficient fresh fixtures in one stratum')
            def priority(r):
                return (int(r['league_key'] in used_leagues),
                        used_buckets[r['research_bucket']],
                        p20.sha('P21_PAIRED_V1|' + r['external_id']))
            best = min(options, key=priority)
            chosen.append(best)
            chosen_ids.add(best['external_id'])
            used_buckets[best['research_bucket']] += 1
            used_leagues.add(best['league_key'])
    return chosen


def plan():
    p19, old = validate_p20()
    path = RUN / 'wave_manifest.json'
    if path.is_file():
        doc = p20.load(path)
        rows = doc.get('targets')
        source = {r['external_id']: r for r in p19['targets']}
        old_ids = {r['external_id'] for r in old['targets']}
        old_canon = {int(r['canonical_id']) for r in old['targets']}
        old_fixtures = {str(r['api_fixture_id']) for r in old['targets']}
        if (doc.get('p19_cohort') != p20.COHORT or
            doc.get('p20_pilot_sha256') != old['pilot_sha256'] or
            not isinstance(rows, list) or len(rows) != N or
            doc.get('wave_sha256') != p20.sha(rows) or
            len({r['external_id'] for r in rows}) != N or
            len({int(r['canonical_id']) for r in rows}) != N or
            len({r['api_fixture_id'] for r in rows}) != N or
            any(r['external_id'] in old_ids or int(r['canonical_id']) in old_canon or
                str(r['api_fixture_id']) in old_fixtures or r['external_id'] not in source or
                any(r[k] != source[r['external_id']][k] for k in FIELDS)
                for r in rows)):
            raise SystemExit('STOP: P21 frozen wave manifest inconsistent')
    else:
        available, rejected = p20.lookup_fixture_teams(p19['targets'])
        try:
            rows = select_wave(available, old['targets'])
        except ValueError as exc:
            raise SystemExit('STOP: ' + str(exc))
        if len({r['api_fixture_id'] for r in rows}) != N:
            raise SystemExit('STOP: API fixture identity collision')
        doc = {'type': 'P21_PAIRED_RESEARCH_ONLY', 'p19_cohort': p20.COHORT,
               'p20_pilot_sha256': old['pilot_sha256'],
               'created_utc': p20.utcnow().isoformat(),
               'exclusions': rejected, 'targets': rows, 'wave_sha256': p20.sha(rows)}
        p20.write_once(path, doc)
        print('FROZEN P21 WAVE')
    return doc


def assess_pair(t, lfa_rec, api_rec):
    if (lfa_rec.get('payload_sha256') != p20.sha(lfa_rec.get('payload')) or
        api_rec.get('payload_sha256') != p20.sha(api_rec.get('payload'))):
        raise ValueError('receipt checksum invalid')
    lfa_state = p20.lfa_gate(t, lfa_rec.get('payload'))
    api_state, api_values = p20.api_evaluation(t, api_rec.get('payload'))
    la, ap = p20.parse_date(lfa_rec.get('fetched_at_utc')), p20.parse_date(api_rec.get('fetched_at_utc'))
    gap = abs((ap-la).total_seconds()) if la and ap else math.inf
    result = {'canonical_id': t['canonical_id'], 'external_id': t['external_id'],
              'baseline': 'API_CORE' if t['api_raw_core'] else 'API_GAP',
              'bucket': t['research_bucket'], 'lfa_gate': lfa_state,
              'api_gate': api_state, 'gap_seconds': round(gap, 2) if math.isfinite(gap) else None}
    if (lfa_rec.get('error') or api_rec.get('error') or gap > MAX_GAP_S or
        lfa_state != 'RESEARCH_IDENTITY_VALIDATED' or
        api_state not in ('API_CONFIRMED_EMPTY', 'API_TEAMS_VERIFIED')):
        result['status'] = 'QUARANTINE'
        return result
    lfa_values = lfa_pairs(lfa_rec['payload']['data'])
    lf = all(k in lfa_values for k in CORE)
    af = all(k in api_values for k in CORE)
    result.update({'status':'VALID_RESEARCH_PAIR', 'lfa_core':lf, 'api_core':af,
                   'lfa_xg':'expected_goals' in lfa_values,
                   'api_xg':'expected_goals' in api_values,
                   'outliers':[], 'comparison_values':0, 'exact_values':0})
    for field in CORE:
        if field not in lfa_values or field not in api_values:
            continue
        lv, av = lfa_values[field], api_values[field]
        if len(lv)!=2 or len(av)!=2:
            raise ValueError('Malformed paired stats')
        for side, left, right in zip(('home','away'),lv,av):
            delta=abs(float(left)-float(right))
            if not math.isfinite(delta):
                raise ValueError('Non-finite statistics')
            result['comparison_values']+=1
            result['exact_values']+=int(delta < 1e-9)
            if delta >= 1e-9:
                result['outliers'].append({'field':field, 'side':side,
                                           'lfa':left, 'api':right, 'abs_diff':delta})
    return result


def report(doc):
    totals=Counter()
    rows=[]
    for t in doc['targets']:
        eid=t['external_id']; rec={}
        for source in ('LFA','API'):
            fn=RUN/'receipts'/f'{eid}.{source.lower()}.json'
            if not fn.exists():
                rec={}
                break
            r=p20.load(fn)
            if (r.get('source') != source or r.get('external_id') != eid or
                r.get('canonical_id') != t['canonical_id'] or
                r.get('cohort_sha256') != p20.COHORT or
                r.get('wave_sha256') != doc['wave_sha256'] or
                r.get('target_sha256') != p20.sha(t) or
                r.get('api_fixture_id') != t['api_fixture_id']):
                raise SystemExit('STOP: P21 receipt identity mismatch')
            rec[source]=r
        if not rec:
            totals['NO_PAIR']+=1
            rows.append({'canonical_id':t['canonical_id'],'status':'NO_PAIR'})
            continue
        r=assess_pair(t,rec['LFA'],rec['API'])
        rows.append(r)
        if r['status']!='VALID_RESEARCH_PAIR':
            totals['QUARANTINE']+=1
            continue
        totals['VALID_PAIRS']+=1
        totals['LFA_CORE']+=int(r['lfa_core'])
        totals['API_CORE']+=int(r['api_core'])
        totals['LFA_XG']+=int(r['lfa_xg'])
        totals['API_XG']+=int(r['api_xg'])
        totals['API_CONFIRMED_EMPTY']+=int(r['api_gate']=='API_CONFIRMED_EMPTY')
        totals['LFA_ONLY']+=int(r['lfa_core'] and not r['api_core'])
        totals['API_ONLY']+=int(r['api_core'] and not r['lfa_core'])
        totals['BOTH_CORE']+=int(r['api_core'] and r['lfa_core'])
        totals['NEITHER_CORE']+=int(not r['api_core'] and not r['lfa_core'])
        totals['COMPARED_VALUES']+=r['comparison_values']
        totals['EXACT_VALUES']+=r['exact_values']
        totals['NONEXACT_VALUES']+=len(r['outliers'])
        totals['VALID_BASELINE_'+r['baseline']]+=1
    output={'type':'P21_RESEARCH_ONLY_NO_SAFE', 'p19_cohort':p20.COHORT,
            'p20_pilot_sha256':doc['p20_pilot_sha256'], 'wave_sha256':doc['wave_sha256'],
            'created_utc':p20.utcnow().isoformat(),'counts':dict(totals),'rows':rows,
            'notes':['Not population representative; frozen stratification on API availability.',
                     'LFA naive match_date treated as UTC; all links research-only.',
                     'Same-wave HTTP captures must be within 15 minutes.',
                     'Never auto-promote observations to canonical or production.']}
    fn=RUN/'reports'/('p21_report_'+p20.utcnow().strftime('%Y%m%dT%H%M%S%fZ')+'.json')
    p20.write_once(fn,output)
    print('LFA P21 — FROZEN SECOND WAVE / NO HTTP IN REPORT')
    print('TOTALS',dict(totals),'TARGETS',len(doc['targets']))
    for r in rows:
        print(' ',r['canonical_id'],r['status'],r.get('baseline'),
              'LFA',r.get('lfa_core'),'API',r.get('api_core'),
              'GAP_S',r.get('gap_seconds'),'NONEXACT',len(r.get('outliers',[])))
    print('REPORT',fn)
    print('RESEARCH ONLY / PRODUCTION_SAFE=0')
    return output


def collect(doc):
    if os.getenv('P21_MAX_PAIRS')!='12':
        raise SystemExit('STOP: explicit P21_MAX_PAIRS=12 required')
    p20.env_guard()
    import requests
    from data_collector.api_football.client import ApiFootballClient
    from lfa_p15_shadow_v1 import key_from_env
    now, rejects=p20.lookup_fixture_teams(doc['targets'])
    by_id={r['external_id']:r for r in now}
    field_guard=('api_fixture_id','api_home_team_id','api_away_team_id','canonical_score_at_pilot')
    if (len(now)!=N or rejects or any(r['external_id'] not in by_id or
            any(r[k]!=by_id[r['external_id']][k] for k in field_guard)
            for r in doc['targets'])):
        raise SystemExit('STOP: fixture/team/score/maturity changed since P21 freeze')
    lfa_key=key_from_env()
    if not lfa_key:
        raise SystemExit('STOP: LFA key missing')
    RUN.mkdir(parents=True,exist_ok=True)
    with (RUN/'.collect.lock').open('a') as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        attempts=RUN/'attempts'
        if attempts.exists() and any(attempts.iterdir()):
            raise SystemExit('STOP: P21 already attempted; report only')
        client=ApiFootballClient(cache_dir=str(RUN/'api_cache'),max_retries=0)
        if (client.quota is None or client.quota.consumer!='historical_repair' or
            client.quota.path.resolve()!=(Path.cwd()/'logs/api_football_quota.json').resolve()):
            client.close(); raise SystemExit('STOP: protected API quota missing')
        with client.quota.state() as state:
            used=state['used'].get('historical_repair',0)
            if used+N>client.quota.limits['historical_repair']:
                client.close(); raise SystemExit('STOP: insufficient historical_repair quota for 12')
        if BASE_LFA-N < RESERVE_LFA:
            client.close(); raise SystemExit('STOP: insufficient LFA planned credit budget')
        observed=BASE_LFA
        sent_lfa=sent_api=0
        try:
            for t in doc['targets']:
                eid=t['external_id']
                p20.write_once(attempts/f'{eid}.json',
                    {'created_utc':p20.utcnow().isoformat(), 'canonical_id':t['canonical_id'],
                     'p19_cohort':p20.COHORT,'wave_sha256':doc['wave_sha256'],
                     'status':'RESERVED_NO_AUTOMATIC_RETRY'})
                started=p20.utcnow(); payload=None; err=None
                sent_lfa+=1
                try:
                    resp=requests.get('https://live-football-api.com/api/v1/live_match_details',
                        params={'api_key':lfa_key,'match_id':eid,'lang':'en'},
                        timeout=(5,30),allow_redirects=False)
                    if resp.status_code!=200: err=f'HTTP_{resp.status_code}'
                    else: payload=resp.json()
                except (requests.RequestException, ValueError) as exc:
                    err=type(exc).__name__
                ended=p20.utcnow()
                bal=payload.get('credits_remaining') if isinstance(payload,dict) else None
                write_receipt(t,'LFA',payload,started,ended,err,bal,doc['wave_sha256'])
                if (err or type(bal) is not int or bal!=observed-1 or bal<RESERVE_LFA):
                    print('STOP LFA balance/error',t['canonical_id'],err,bal,'expected',observed-1)
                    break
                observed=bal
                gate=p20.lfa_gate(t,payload)
                print('LFA',t['canonical_id'],gate,'BALANCE',observed)
                if gate!='RESEARCH_IDENTITY_VALIDATED':
                    print('STOP: LFA research identity gate; quarantined');break
                if (p20.utcnow()-ended).total_seconds()>MAX_GAP_S:
                    print('STOP: pairing window expired');break
                astarted=p20.utcnow(); adoc=None; aerr=None
                sent_api+=1
                try:
                    adoc=client.get('fixtures/statistics',
                        {'fixture':str(t['api_fixture_id'])},use_cache=False)
                except Exception as exc:
                    aerr=type(exc).__name__
                aended=p20.utcnow()
                write_receipt(t,'API',adoc,astarted,aended,aerr,None,doc['wave_sha256'])
                state,_=p20.api_evaluation(t,adoc) if adoc is not None else ('FETCH_ERROR',{})
                gap=abs((aended-ended).total_seconds())
                print('API',t['canonical_id'],state,'GAP_S',round(gap,2),
                      'API_QUOTA_REMAINING',client.daily_remaining)
                if aerr or gap>MAX_GAP_S or state not in ('API_CONFIRMED_EMPTY','API_TEAMS_VERIFIED'):
                    print('STOP: API error/identity/pairing gate');break
                if observed<=RESERVE_LFA:
                    print('STOP: LFA reserve reached');break
                time.sleep(.6)
        finally:
            client.close()
        print('P21_HTTP LFA',sent_lfa,'API',sent_api,'LAST_OBSERVED_LFA',observed)
        print('P21 collection attempted; do NOT run collect again; use P21_MODE=report')


def write_receipt(t,src,data,started,ended,error,balance=None,wave_hash=None):
    receipt={'source':src,'canonical_id':int(t['canonical_id']),
             'external_id':str(t['external_id']),
             'api_fixture_id':str(t['api_fixture_id']),
             'cohort_sha256':p20.COHORT,'wave_sha256':wave_hash,
             'target_sha256':p20.sha(t),
             'started_at_utc':started.isoformat(),'fetched_at_utc':ended.isoformat(),
             'error':error,'payload':data,
             'payload_sha256':p20.sha(data) if data is not None else None}
    if src=='LFA': receipt['credits_remaining']=balance
    p20.write_once(RUN/'receipts'/f"{t['external_id']}.{src.lower()}.json",receipt)


def main():
    mode=os.getenv('P21_MODE','plan').lower()
    if mode not in ('plan','collect','report'):
        raise SystemExit('STOP: P21_MODE must be plan|collect|report')
    p=plan()
    if mode=='plan':
        print('LFA P21 PLAN / FROZEN / NO HTTP / SELECT-only Django when creating')
        print('P19',p20.COHORT,'P21_WAVE',p['wave_sha256'],'TARGETS',len(p['targets']))
        print('BASELINES',dict(Counter('API_CORE' if x['api_raw_core'] else 'API_GAP' for x in p['targets'])))
        print('BUCKETS',dict(Counter(x['research_bucket'] for x in p['targets'])))
        for r in p['targets']:
            print(' ',r['canonical_id'],r['external_id'],r['research_bucket'],
                  'API_CORE',r['api_raw_core'],'FIXTURE',r['api_fixture_id'])
        print('MANIFEST',RUN/'wave_manifest.json')
    elif mode=='collect':
        collect(p)
    else:
        report(p)


if __name__=='__main__':
    main()
