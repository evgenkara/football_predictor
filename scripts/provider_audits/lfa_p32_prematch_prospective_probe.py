#!/usr/bin/env python3
"""P32: bounded prospective LFA prematch probes, research-only, one fixed P31 fixture.

Run from /data/projects/football_predictor with PYTHONPATH=scripts/provider_audits:
    python -B scripts/provider_audits/lfa_p32_prematch_prospective_probe.py plan
    python -B scripts/provider_audits/lfa_p32_prematch_prospective_probe.py calendar
    python -B scripts/provider_audits/lfa_p32_prematch_prospective_probe.py context
    python -B scripts/provider_audits/lfa_p32_prematch_prospective_probe.py lineups
    python -B scripts/provider_audits/lfa_p32_prematch_prospective_probe.py report

Each call costs one credit. Four fixed requests maximum, immutable RAW receipts,
no retry, strict P30 balance ledger (288), no Django, no DB, no model/product use.
Do not run generic collection or substitute matches without a new frozen plan.
"""
from __future__ import annotations
import argparse
import datetime as dt
import fcntl
import json
import os
import sys
from pathlib import Path

import lfa_p30_one_paid_decision as p30
import lfa_p31_prematch_target_plan as p31

RUN = p30.ROOT / 'p32_prematch_prospective_v1'
TARGET = {
    'lfa_id': '8ey924wf8mtr950c60hmknxn8',
    'utc_kickoff': '2026-10-10T20:00:00+00:00',
    'home_id': '7jl63lirxg1z294w7aj2ep7v0',
    'away_id': '298125vnpqet3u0t6098x4282',
    'home': 'Maringá',
    'away': 'Floresta',
    'league_id': 'cfesxhzb83yl8b779uv3revz1',
}
BASELINE = 288
RESERVE = 280
ORDER = ('calendar','h2h','injuries','lineups')
SOURCE_PLAN = p31.EXPECTED_SHA
EXPECTED_KICKOFF = dt.datetime.fromisoformat(TARGET['utc_kickoff'])

class StopProbe(Exception):
    pass


def time_to_kickoff_minutes(now:dt.datetime, kickoff=EXPECTED_KICKOFF):
    if now.tzinfo is None:
        raise StopProbe('naive local time')
    return (kickoff - now.astimezone(dt.timezone.utc)).total_seconds()/60


def allowed_phase(phase, mins):
    # No HTTP when target is old or not causally in this experiment's window.
    return {
        'calendar': 30 <= mins <= 240,
        'h2h': 20 <= mins <= 200,
        'injuries': 20 <= mins <= 200,
        'lineups': 35 <= mins <= 75,
    }[phase]


def frozen_source_check():
    receipts = p31.validated_receipts()
    if len(receipts) != 130 or receipts[-1][1]['credits_remaining'] != BASELINE:
        raise StopProbe('P30 frozen receipt lineage/balance drift')
    entries=[]
    for fp in sorted(p30.ROOT.glob('[0-9][0-9]_matches.json')):
        payload=p30.load(fp).get('data') or {}
        if payload.get('timezone') != 'UTC':
            raise StopProbe('P0 timezone inconsistency')
        for m in payload.get('matches') or []:
            if isinstance(m,dict) and str(m.get('id')) == TARGET['lfa_id']:
                entries.append((payload.get('date'),m))
    if len(entries) != 1:
        raise StopProbe(f'P0 target occurrence count {len(entries)} != 1')
    day,m=entries[0]
    kickoff=p30.parse_time(str(day)+'T'+str(m.get('kickoff') or ''))
    if kickoff != EXPECTED_KICKOFF:
        raise StopProbe('P0 target kickoff does not match frozen target')
    h,a=m.get('home') or {},m.get('away') or {}
    if (str(h.get('id')) != TARGET['home_id'] or str(a.get('id')) != TARGET['away_id']
       or str((m.get('league') or {}).get('id')) != TARGET['league_id']
       or p30.finished(m)):
        raise StopProbe('P0 target identity/status differs from frozen P31')
    return True


def paths(phase):
    return RUN/'attempts'/f'{phase}.json', RUN/'receipts'/f'{phase}.json'


def strict_receipt(phase, doc, expected_remaining):
    if (doc.get('phase') != phase or doc.get('target') != TARGET
       or doc.get('source_plan_sha256') != SOURCE_PLAN
       or doc.get('http_status') != 200 or doc.get('error') is not None
       or not isinstance(doc.get('payload'),dict)
       or doc['payload'].get('success') is not True
       or doc.get('payload_sha256') != p30.sha(doc['payload'])
       or type(doc.get('credits_remaining')) is not int
       or doc.get('credits_remaining') != expected_remaining
       or doc['payload'].get('credits_remaining') != expected_remaining):
        raise StopProbe(f'{phase}: immutable receipt, provider balance or HTTP validation failure')
    return doc


def check_calendar(data):
    if not isinstance(data,dict) or data.get('timezone') != 'UTC' or data.get('date') != '2026-10-10':
        raise StopProbe('fresh calendar timezone/date mismatch')
    matches=data.get('matches')
    if not isinstance(matches,list):
        raise StopProbe('fresh calendar missing match list')
    hits=[m for m in matches if isinstance(m,dict) and str(m.get('id'))==TARGET['lfa_id']]
    if len(hits)!=1:
        raise StopProbe('frozen match absent or duplicated in fresh calendar')
    m=hits[0]
    if p30.parse_time(data['date']+'T'+str(m.get('kickoff') or '')) != EXPECTED_KICKOFF:
        raise StopProbe('fresh calendar kickoff changed: no prematch requests')
    h,a=m.get('home') or {},m.get('away') or {}
    if str(h.get('id')) != TARGET['home_id'] or str(a.get('id')) != TARGET['away_id']:
        raise StopProbe('fresh calendar home/away identifiers changed')
    if str((m.get('league') or {}).get('id')) != TARGET['league_id']:
        raise StopProbe('fresh calendar competition identifier changed')
    status=m.get('status') or {}
    if p30.finished(m) or (isinstance(status,dict) and str(status.get('status','')).lower() in ('live','inplay','in progress','ht')):
        raise StopProbe('fresh calendar says match started/finished')
    return m


def check_match_endpoint(phase,data):
    if not isinstance(data,dict):
        raise StopProbe(f'{phase}: missing data dictionary')
    if data.get('match_id') is not None and str(data['match_id']) != TARGET['lfa_id']:
        raise StopProbe(f'{phase}: match ID differs from fresh calendar')
    return True


def ledger():
    completed=[]
    missed=False
    for i,phase in enumerate(ORDER):
        marker, receipt = paths(phase)
        if receipt.exists() and not marker.exists():
            raise StopProbe(f'{phase}: receipt without attempt marker')
        if marker.exists() and not receipt.exists():
            raise StopProbe(f'{phase}: previous attempt lacks receipt; NO RETRY')
        if not marker.exists():
            missed=True
            continue
        if missed:
            raise StopProbe(f'{phase}: steps completed out of order')
        mark=p30.load(marker)
        if mark.get('phase')!=phase or mark.get('target')!=TARGET or mark.get('source_plan_sha256')!=SOURCE_PLAN:
            raise StopProbe(f'{phase}: attempt marker modified')
        rec=strict_receipt(phase,p30.load(receipt),BASELINE-i-1)
        completed.append((phase,rec))
    if len(completed)>4 or BASELINE-len(completed)<RESERVE:
        raise StopProbe('credit reserve/steps exceeded')
    if completed:
        check_calendar(completed[0][1]['payload'].get('data'))
    for phase, rec in completed[1:]:
        check_match_endpoint(phase, rec['payload'].get('data'))
    return completed


def get_key():
    return p30.key_from_env()


def acquire_one(phase):
    if phase not in ORDER:
        raise StopProbe('unexpected phase')
    with (RUN/'.p32.lock').open('a') as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        frozen_source_check()
        completed=ledger()
        idx=len(completed)
        if idx >= len(ORDER) or ORDER[idx]!=phase:
            raise StopProbe(f'phase {phase} not next; completed {len(completed)}')
        mins=time_to_kickoff_minutes(dt.datetime.now(dt.timezone.utc))
        if not allowed_phase(phase,mins):
            raise StopProbe(f'{phase} outside T-minus window ({mins:.1f} min); HTTP 0')
        if BASELINE-idx-1 < RESERVE:
            raise StopProbe('reserve breach')
        key=get_key()
        if not key:
            raise StopProbe('missing LFA API key; HTTP 0')
        import requests
        params={'api_key':key,'lang':'en'}
        endpoint='matches' if phase=='calendar' else phase
        if phase=='calendar':
            params['date']='2026-10-10'
        else:
            params['match_id']=TARGET['lfa_id']
        marker, receipt=paths(phase)
        # Write before HTTP; abnormal termination never triggers automatic second charge.
        before=dt.datetime.now(dt.timezone.utc)
        p30.write_once(marker, {'phase':phase,'target':TARGET,'source_plan_sha256':SOURCE_PLAN,
                                'attempted_at_utc':before.isoformat(),
                                'minutes_until_kickoff':round(time_to_kickoff_minutes(before),3)})
        http=None;body=None;error=None
        try:
            response=requests.get(p30.BASE+endpoint,params=params,timeout=(6,25),allow_redirects=False)
            http=response.status_code
            if http==200:
                body=response.json()
            else:
                error='HTTP_NON_200'
        except Exception as exc:
            error=type(exc).__name__  # Never log URL (contains API key).
        after=dt.datetime.now(dt.timezone.utc)
        balance=body.get('credits_remaining') if isinstance(body,dict) else None
        record={'phase':phase,'target':TARGET,'source_plan_sha256':SOURCE_PLAN,
                'started_at_utc':before.isoformat(),'fetched_at_utc':after.isoformat(),
                'minutes_until_kickoff':round(time_to_kickoff_minutes(before),3),
                'http_status':http,'error':error,'payload':body,
                'payload_sha256':p30.sha(body) if body is not None else None,
                'credits_remaining':balance}
        p30.write_once(receipt,record)
        print('P32',phase,'http',http,'remaining',balance,'error',error)
        strict_receipt(phase,record,BASELINE-idx-1)
        if phase=='calendar': check_calendar(body.get('data'))
        else: check_match_endpoint(phase,body.get('data'))
        print('P32_PHASE_OK',phase,'RAW_IMMUTABLE','NO_DB','NO_SAFE')


def summarise_data(phase,data):
    if phase=='calendar':
        m=check_calendar(data)
        return {'verified_id':str(m['id']),'kickoff':TARGET['utc_kickoff'],'identity':'SOURCE_ID_ONLY'}
    if not isinstance(data,dict):
        return {'available':False,'reason':'MISSING_DATA'}
    if phase=='lineups':
        vals={}
        for side in ('home','away'):
            v=data.get(side) or {}
            if not isinstance(v,dict):
                vals[f'{side}_starting']=None
            else:
                start=next((v[x] for x in ('starting','starting_xi','lineup') if isinstance(v.get(x),list)),None)
                vals[f'{side}_starting']=len(start) if start is not None else None
                vals[f'{side}_formation']=v.get('formation')
        return vals
    if phase=='h2h':
        return {k:len(data[k]) if isinstance(data.get(k),list) else None for k in ('h2h','home_form','away_form')}
    if phase=='injuries':
        return {k:len(data[k]) if isinstance(data.get(k),list) else None for k in ('home','away')}
    return {}


def report():
    frozen_source_check()
    stages=ledger()
    print('LFA P32 — PREMATCH PROSPECTIVE RESEARCH / IMMUTABLE RAW')
    print('FROZEN_P30',SOURCE_PLAN,'TARGET',TARGET['lfa_id'],TARGET['home'],'-',TARGET['away'])
    print('EXPECTED_KICKOFF_UTC',TARGET['utc_kickoff'])
    print('COMPLETED',len(stages),'/4','LAST_RECORDED_BALANCE', BASELINE-len(stages),
          'ACTUAL_BALANCE_NOT_LIVE_VERIFIED')
    for phase,rec in stages:
        print('STAGE',phase,'T_MINUS_MIN',rec['minutes_until_kickoff'],
              'COVERAGE',json.dumps(summarise_data(phase,rec['payload'].get('data')),
                                    ensure_ascii=False,sort_keys=True))
    upcoming=ORDER[len(stages)] if len(stages)<4 else None
    print('NEXT',upcoming or 'PROSPECTIVE_PROBE_COMPLETE')
    print('IMPORTANT: Lineups are a time-stamped one-match observation, not population coverage.')
    print('HTTP 0 / DB 0 / MODEL 0 / SAFE 0 / PRODUCT 0')


def main():
    parser=argparse.ArgumentParser()
    parser.add_argument('action',choices=('plan','calendar','context','lineups','report'))
    args=parser.parse_args()
    try:
        if args.action in ('plan','report'):
            report()
            if args.action=='plan':
                print('NOW_UTC',dt.datetime.now(dt.timezone.utc).isoformat(),
                      'T_MINUS_MIN',round(time_to_kickoff_minutes(dt.datetime.now(dt.timezone.utc)),1))
                print('CALENDAR_WINDOW_T_MINUS_MIN', '30..240')
                print('CONTEXT_WINDOW_T_MINUS_MIN','20..200')
                print('LINEUP_WINDOW_T_MINUS_MIN','35..75')
        else:
            RUN.mkdir(parents=True,exist_ok=True)
            if args.action=='context':
                acquire_one('h2h')
                acquire_one('injuries')
            else:
                acquire_one(args.action)
            report()
    except (StopProbe,ValueError,KeyError,FileExistsError,TypeError) as exc:
        print('P32 STOP:',str(exc),file=sys.stderr)
        return 2
    return 0

if __name__=='__main__':
    sys.exit(main())
