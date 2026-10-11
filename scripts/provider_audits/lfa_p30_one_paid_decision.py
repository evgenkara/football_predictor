#!/usr/bin/env python3
"""P30: one-paid-provider decision, LFA-only independent trial.

From Magicscore /data/projects/football_predictor:
  python -B scripts/provider_audits/lfa_p30_one_paid_decision.py plan
  python -B scripts/provider_audits/lfa_p30_one_paid_decision.py collect --limit 20
  python -B scripts/provider_audits/lfa_p30_one_paid_decision.py report

No Django, no DB, no API-Football HTTP, no promotion. Frozen P0 calendar, P15/P20/P21
cohorts are not changed. LFA research credit reserve >=280 (observed balance 418).
Permanent attempt markers prevent automated repeat charges. Each successful HTTP body
is stored as immutable RAW JSON under P30. No new credentials are stored in receipts.
"""
from __future__ import annotations
import argparse
import collections
import datetime as dt
import fcntl
import hashlib
import json
import os
import re
import sys
import time
from pathlib import Path

ROOT = Path('artifacts/provider_audits/lfa_p0_20261010T112604')
RUN = ROOT / 'p30_one_paid_decision_v1'
SEED = 'LFA_P30_INDEPENDENT_20261010'
FROZEN_LFA_BALANCE = 418
RESERVE = 280
REQUEST_BUDGET = FROZEN_LFA_BALANCE - RESERVE  # max 138 LFA requests
N_RANDOM = 100
N_DIVERSE = 20
HISTORY = (
  '2026-09-05','2026-05-16','2026-01-10','2025-10-11','2025-04-12',
  '2024-10-12','2024-04-13','2023-10-14','2023-04-15','2022-10-15',
)
BASE = 'https://live-football-api.com/api/v1/'


def load(path):
    return json.loads(Path(path).read_text(encoding='utf-8'))


def sha(x):
    return hashlib.sha256(json.dumps(x,ensure_ascii=False,sort_keys=True,separators=(',',':')).encode('utf-8')).hexdigest()


def write_once(path, obj):
    """Atomic exclusive file creation with no rewrite or stale temp overwrite."""
    path=Path(path); path.parent.mkdir(parents=True, exist_ok=True)
    payload=(json.dumps(obj,sort_keys=True,ensure_ascii=False,indent=2)+'\n').encode()
    fd=os.open(path, os.O_WRONLY|os.O_CREAT|os.O_EXCL,0o600)
    with os.fdopen(fd,'wb') as f:
        f.write(payload);f.flush();os.fsync(f.fileno())


def parse_time(v):
    if not isinstance(v,str): return None
    try:
        value=dt.datetime.fromisoformat(v.replace('Z','+00:00'))
        if value.tzinfo is None: value=value.replace(tzinfo=dt.timezone.utc)
        return value.astimezone(dt.timezone.utc)
    except (ValueError,TypeError):return None


def finished(x):
    s=x.get('status') or {}
    return isinstance(s,dict) and (str(s.get('state','')).lower()=='postgame' or str(s.get('status','')).lower() in ('finished','ft','ended'))


def prior_ids():
    ids=set()
    for p in [ROOT/'p15_shadow_v1'/'manifest.json',
              ROOT/'p19_paired_shadow_v1'/'p20_paired_pilot_v1'/'pilot_manifest.json',
              ROOT/'p19_paired_shadow_v1'/'p21_paired_wave_v1'/'wave_manifest.json']:
        if not p.is_file(): raise SystemExit(f'STOP: missing prior frozen manifest {p}')
        d=load(p)
        for r in d.get('targets',[]): ids.add(str(r['external_id']))
    return ids


def sample_candidates(rows, n_random=N_RANDOM, n_diverse=N_DIVERSE):
    """100 hash-uniform matches and 20 extra league-diverse diagnostic matches.

    Do NOT pool these strata for population estimates. Historical P0 population
    from archived October calendar only, not the whole global API universe.
    """
    order=sorted(rows,key=lambda r: sha(SEED+'|'+r['id']))
    base=order[:n_random]
    other=order[n_random:]
    used={r['id'] for r in base}
    counts=collections.Counter(r['league_id'] for r in base)
    diverse=[]
    for _ in range(n_diverse):
        opts=[r for r in other if r['id'] not in used]
        if not opts: break
        chosen=min(opts,key=lambda r:(counts[r['league_id']],sha(SEED+'|DIVERSE|'+r['id'])))
        diverse.append(chosen)
        used.add(chosen['id']); counts[chosen['league_id']]+=1
    return [dict(r, stratum='RANDOM') for r in base]+[dict(r,stratum='LEAGUE_DIVERSE') for r in diverse]


def population(now=None):
    now=now or dt.datetime.now(dt.timezone.utc)
    cal=collections.defaultdict(list)
    for fp in sorted(ROOT.glob('[0-9][0-9]_matches.json')):
        d=load(fp).get('data') or {}
        day=d.get('date')
        if d.get('timezone')!='UTC' or not isinstance(day,str):
            raise SystemExit('STOP: invalid P0 calendar timezone/day')
        for item in d.get('matches') or []:
            if isinstance(item,dict) and item.get('id'):
                cal[str(item['id'])].append((day,item))
    if len(cal)!=1723:
        raise SystemExit(f'STOP: P0 source calendar drift {len(cal)} != 1723')
    prior=prior_ids()
    excluded=collections.Counter(); out=[]
    for mid,copies in cal.items():
        if len(copies)!=1: excluded['DUPLICATED_SOURCE_ID']+=1;continue
        if mid in prior: excluded['PREVIOUSLY_TESTED']+=1;continue
        day,item=copies[0]
        if not finished(item): excluded['NOT_FINISHED']+=1;continue
        h,a=item.get('home') or {},item.get('away') or {}
        if not all([h.get('id'),a.get('id'),h.get('name'),a.get('name'),
                    item.get('kickoff'), (item.get('league') or {}).get('id')]):
            excluded['MISSING_IDENTIFIERS']+=1;continue
        kickoff=parse_time(day+'T'+str(item['kickoff']))
        if kickoff is None or (now-kickoff).total_seconds()<12*3600:
            excluded['UNMATURE_OR_CLOCK']+=1;continue
        out.append(dict(id=mid,calendar_day=day,kickoff=str(item['kickoff']),
                        league_id=str(item['league']['id']),
                        league_name=str(item['league'].get('name') or ''),
                        home_id=str(h['id']),away_id=str(a['id']),
                        home_score=h.get('score'),away_score=a.get('score')))
    return out,dict(excluded),len(cal)


def frozen_plan():
    file=RUN/'manifest.json'
    if file.exists():
        d=load(file)
        if d.get('plan_sha256')!=sha(d.get('targets')) or d.get('seed')!=SEED:
            raise SystemExit('STOP: existing P30 manifest mismatch')
        return d
    rows,exclusions,universe=population()
    selected=sample_candidates(rows)
    if len(selected)<60:
        raise SystemExit(f'STOP: too few matured independent LFA fixtures {len(selected)}; do not consume credits')
    targets=[dict(kind='detail',key=r['id'],**r) for r in selected]
    targets += [dict(kind='history', key=d, date=d) for d in HISTORY]
    if len(targets)>REQUEST_BUDGET: raise SystemExit('STOP: request budget would be exceeded')
    manifest=dict(type='P30_LFA_INDEPENDENT_NO_PRODUCTION', seed=SEED,
                  targets=targets, plan_sha256=sha(targets),
                  eligible_population=len(rows), archived_calendar_ids=universe,
                  exclusions=exclusions, known_last_balance=FROZEN_LFA_BALANCE,
                  min_credit_reserve=RESERVE, max_requests=len(targets))
    write_once(file,manifest)
    return manifest


def key_from_env():
    key=os.getenv('LIVE_FOOTBALL_API_KEY','').strip()
    if key:return key
    if Path('.env').is_file():
        for ln in Path('.env').read_text(encoding='utf-8').splitlines():
            if ln.startswith('LIVE_FOOTBALL_API_KEY='):
                return ln.split('=',1)[1].strip().strip('"\'')
    return ''


def receipt_path(t):
    return RUN/'receipts'/f"{t['kind']}_{t['key']}.json"


def marker_path(t):
    return RUN/'attempts'/f"{t['kind']}_{t['key']}.json"


def collect(manifest, limit):
    if not 1<=limit<=len(manifest['targets']):raise SystemExit('STOP: --limit invalid')
    key=key_from_env()
    if not key: raise SystemExit('STOP: LIVE_FOOTBALL_API_KEY missing, no HTTP')
    import requests
    RUN.mkdir(parents=True,exist_ok=True)
    with (RUN/'.collect.lock').open('a') as lf:
        fcntl.flock(lf,fcntl.LOCK_EX)
        all_targets=manifest['targets']
        completed=[t for t in all_targets if marker_path(t).exists()]
        attempts=len(completed)
        # Every prior attempt must have an intact, successful, descending receipt.
        for i, old in enumerate(completed):
            rp=receipt_path(old)
            if not rp.exists(): raise SystemExit('STOP: orphan attempt marker; no retry')
            prev=load(rp)
            if (prev.get('plan_sha256')!=manifest['plan_sha256'] or
                prev.get('target')!=old or
                prev.get('payload_sha256')!=sha(prev.get('payload')) or
                not isinstance(prev.get('payload'),dict) or
                prev['payload'].get('success') is not True or
                prev.get('credits_remaining')!=FROZEN_LFA_BALANCE-i-1):
                raise SystemExit('STOP: prior receipt or credit continuity invalid')
        if attempts+limit>REQUEST_BUDGET:
            raise SystemExit(f'STOP: attempts ({attempts}) + batch ({limit}) > {REQUEST_BUDGET}')
        if attempts+limit>FROZEN_LFA_BALANCE-RESERVE:
            raise SystemExit('STOP: reserved LFA credits would be breached')
        pending=[t for t in all_targets if not marker_path(t).exists()]
        if not pending:print('P30 collection complete; run report');return
        sent=0;balance=None
        for t in pending[:limit]:
            if attempts+sent>=REQUEST_BUDGET:break
            # One attempt per frozen target, *before* network, even on connection errors.
            write_once(marker_path(t),{'type':'NO_RETRY_NETWORK_ATTEMPT',
                       'plan_sha256':manifest['plan_sha256'],'target':t,
                       'marked_utc':dt.datetime.now(dt.timezone.utc).isoformat()})
            started=dt.datetime.now(dt.timezone.utc).isoformat()
            args={'api_key':key,'lang':'en'}
            path='live_match_details' if t['kind']=='detail' else 'matches'
            if t['kind']=='detail':args['match_id']=t['key']
            else:args['date']=t['key']
            status=None;body=None;err=None
            try:
                response=requests.get(BASE+path,params=args,timeout=(6,25),allow_redirects=False)
                status=response.status_code
                if response.status_code==200:
                    body=response.json()
                else:err='HTTP_NON_200'
            except Exception as exc:
                err=type(exc).__name__   # never print URL / API key
            ended=dt.datetime.now(dt.timezone.utc).isoformat()
            b=body.get('credits_remaining') if isinstance(body,dict) else None
            write_once(receipt_path(t),dict(target=t, plan_sha256=manifest['plan_sha256'],
                      started_at_utc=started,fetched_at_utc=ended,status=status,error=err,
                      payload=body,payload_sha256=sha(body) if body is not None else None,
                      credits_remaining=b))
            sent+=1
            print('P30',t['kind'],t['key'],'http',status,'remaining',b,'error',err,flush=True)
            if err or not isinstance(b,int) or isinstance(b,bool):
                print('STOP: network, JSON or missing credit balance; no automatic retry');break
            if balance is None:
                expected=FROZEN_LFA_BALANCE-attempts-1
                if b!=expected:
                    print('STOP: credit ledger changed since prior receipt (expected',expected,'observed',b,')');break
            elif b!=balance-1:
                print('STOP: credit balance not monotonically descending by one');break
            balance=b
            if b<=RESERVE:
                print('STOP: LFA reserve reached');break
            if body.get('success') is not True:
                print('STOP: LFA application reported failure');break
            time.sleep(0.25)
        print('P30_BATCH_HTTP',sent,'RESERVE',RESERVE,'LAST_OBSERVED_BALANCE',balance)


def stat_coverage(data):
    labels={}
    for s in data.get('stats') or []:
        if not isinstance(s,dict):continue
        l=re.sub('[^a-z0-9]+','_',str(s.get('label') or s.get('type') or '').lower()).strip('_')
        if l not in ('total_shots','shots_on_target','corners','possession','expected_goals_xg','expected_goals','xg'):continue
        h,a=s.get('home'),s.get('away')
        try:
            hv=float(str(h).rstrip('%'));av=float(str(a).rstrip('%'))
            if not (0<=hv<1e7 and 0<=av<1e7): continue
        except (TypeError,ValueError):continue
        labels[l]=(hv,av)
    core=all(k in labels for k in ('total_shots','shots_on_target','corners','possession'))
    xg=next((labels[k] for k in ('expected_goals_xg','expected_goals','xg') if k in labels),None)
    return core, bool(xg is not None and xg!=(0,0)), bool(xg==(0,0)),tuple(sorted(labels))


def research_link_ids():
    p10=load(ROOT/'lfa_p10_group_aware.json')
    p13=load(ROOT/'lfa_p13_calendar_alias.json')
    return ({str(r['external_id']) for r in p10['rows']} |
            {str(r['external_id']) for r in p13['new_candidates']})


def report(manifest):
    mapped=research_link_ids()
    overall=collections.Counter()
    by_stratum=collections.defaultdict(collections.Counter)
    matched=[]
    for t in manifest['targets']:
        rec=receipt_path(t)
        if not rec.exists():overall['MISSING_RECEIPT']+=1;continue
        r=load(rec)
        if r.get('plan_sha256')!=manifest['plan_sha256'] or r.get('target')!=t or r.get('payload_sha256')!=sha(r.get('payload')):
            raise SystemExit('STOP: corrupted receipt '+str(rec))
        doc=r.get('payload')
        if not isinstance(doc,dict) or doc.get('success') is not True:
            overall['FAILED_RESPONSE']+=1;continue
        if t['kind']=='history':
            d=doc.get('data') or {}
            matches=d.get('matches') or []
            if not isinstance(matches,list):overall['HISTORY_INVALID']+=1;continue
            overall['HISTORY_OBSERVED']+=1
            matched.append((t['key'],len(matches),len({str((v.get('league') or {}).get('id')) for v in matches if isinstance(v,dict)})))
            continue
        s=by_stratum[t['stratum']];s['RESPONSES']+=1; overall['DETAIL_RESPONSES']+=1
        s['RESEARCH_LINK_CANDIDATE']+=int(t['key'] in mapped)
        data=doc.get('data') or {}
        if not isinstance(data,dict) or str(data.get('match_id'))!=str(t['id']):
            s['ID_MISMATCH']+=1;continue
        h=(data.get('header') or {}).get('home') or {}
        a=(data.get('header') or {}).get('away') or {}
        if str(h.get('id'))!=t['home_id'] or str(a.get('id'))!=t['away_id']:
            s['TEAM_MISMATCH']+=1;continue
        s['ID_VALIDATED']+=1
        core,xg,xg_zero,labels=stat_coverage(data)
        s['CORE_FOUR']+=int(core)
        s['XG_USABLE']+=int(xg)
        s['XG_ZERO_ZERO_REVIEW']+=int(xg_zero)
        s['STALE']+=int(data.get('stale') is True)
        if t.get('home_score') is not None and t.get('away_score') is not None:
            if (str(h.get('score')),str(a.get('score')))!=(str(t['home_score']),str(t['away_score'])):
                s['SCORE_MISMATCH']+=1
        earlier=parse_time(t['calendar_day']+'T'+t['kickoff'])
        d=parse_time(data.get('match_date'))
        if earlier and d and abs((d-earlier).total_seconds())>900:
            s['CALENDAR_CLOCK_MISMATCH']+=1
    print('LFA P30 — ONE PAID PROVIDER INDEPENDENT COVERAGE RESEARCH')
    print('FROZEN',manifest['plan_sha256'],'ELIGIBLE',manifest['eligible_population'], 'TARGETS',len(manifest['targets']))
    print('COUNTS',dict(overall))
    print('RANDOM_SAMPLE',dict(by_stratum['RANDOM']))
    print('LEAGUE_DIVERSE_DIAGNOSTIC',dict(by_stratum['LEAGUE_DIVERSE']))
    print('HISTORY_DATES',matched)
    print('WARNING: RESEARCH_LINK_CANDIDATE is not a verified SAFE match')
    print('IMPORTANT: coverage is conditional on P0 finished LFA fixtures; no extrapolation to all canonical matches.')
    print('NO DB / NO CANONICAL / NO SAFE / NO PRODUCT / NO API-FOOTBALL HTTP')


def main():
    p=argparse.ArgumentParser()
    p.add_argument('mode',choices=['plan','collect','report'])
    p.add_argument('--limit',type=int,default=15)
    args=p.parse_args()
    m=frozen_plan()
    if args.mode=='plan':
        print('LFA P30 PLAN / NO HTTP / NO DATABASE')
        print('TARGETS',len(m['targets']),'RANDOM',sum(t.get('stratum')=='RANDOM' for t in m['targets']),
              'LEAGUE_DIVERSE',sum(t.get('stratum')=='LEAGUE_DIVERSE' for t in m['targets']),
              'HISTORY',sum(t['kind']=='history' for t in m['targets']))
        print('ELIGIBLE',m['eligible_population'],'EXCLUSIONS',m['exclusions'])
        print('PLAN_SHA256',m['plan_sha256'],'RESERVE',RESERVE,'KNOWN_LAST_BALANCE',FROZEN_LFA_BALANCE)
        print('PLAN_FILE',RUN/'manifest.json')
    elif args.mode=='collect':collect(m,args.limit)
    else:report(m)

if __name__=='__main__':main()
