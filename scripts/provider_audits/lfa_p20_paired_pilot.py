#!/usr/bin/env python3
"""LFA P20: quota-protected eight-pair pilot on immutable P19 research cohort.

From project root, with Django configured:
  P20_MODE=plan python manage.py shell -c "import runpy;runpy.run_path('scripts/provider_audits/lfa_p20_paired_pilot.py',run_name='__main__')"
  P20_MODE=collect P20_MAX_PAIRS=8 python manage.py shell -c "import runpy;runpy.run_path('scripts/provider_audits/lfa_p20_paired_pilot.py',run_name='__main__')"
  P20_MODE=report python manage.py shell -c "import runpy;runpy.run_path('scripts/provider_audits/lfa_p20_paired_pilot.py',run_name='__main__')"

Research-only.  No ORM writes / canonical changes / model imports. No network in plan/report.
Network only with explicit collect + preexisting API quota policy. Once attempted, pair is
never retried automatically. All RAW receipts stored immutable. A failed attempt is quarantined.
"""
from __future__ import annotations

import fcntl
import hashlib
import json
import math
import os
import re
import sys
import time
from collections import Counter
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path('artifacts/provider_audits/lfa_p0_20261010T112604')
P19 = ROOT / 'p19_paired_shadow_v1'
RUN = P19 / 'p20_paired_pilot_v1'
COHORT = '10a22cbfc10b40818fd2d7b70b09d3cea68374a0dd46007836810e814cec30c3'
_SCRIPT_DIR = str(Path(__file__).resolve().parent)
if _SCRIPT_DIR not in sys.path:
    sys.path.insert(0, _SCRIPT_DIR)
PILOT_N = 8
MAX_GAP_SECONDS = 900
LFA_LAST_VERIFIED_BALANCE = 438
LFA_RESERVE = 430
MIN_AGE_H, MAX_AGE_H = 18, 72
CORE = ('shots', 'shots_on_target', 'corners', 'possession')
ID_RE = re.compile(r'^[A-Za-z0-9_-]{8,128}$')
API_RE = re.compile(r'^\d{1,20}$')


def utcnow():
    return datetime.now(timezone.utc)


def load(path):
    return json.loads(Path(path).read_text(encoding='utf-8'))


def sha(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True, ensure_ascii=False,
                                     separators=(',', ':')).encode()).hexdigest()


def write_once(path, data):
    """Immutable JSON via fsynced temp and hard-link O_EXCL semantics."""
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name('.' + path.name + '.writing')
    fd = os.open(str(tmp), os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    try:
        with os.fdopen(fd, 'w', encoding='utf-8') as f:
            json.dump(data, f, ensure_ascii=False, sort_keys=True, indent=2)
            f.write('\n'); f.flush(); os.fsync(f.fileno())
        os.link(tmp, path)   # fails if receipt already exists
    finally:
        tmp.unlink(missing_ok=True)


def require_manifest():
    p = load(P19 / 'manifest.json')
    targets = p.get('targets')
    if (not isinstance(targets, list) or len(targets) != 48 or
        p.get('cohort_sha256') != COHORT or sha(targets) != COHORT or
        len({x['external_id'] for x in targets}) != 48 or
        len({int(x['canonical_id']) for x in targets}) != 48):
        raise SystemExit('STOP: P19 manifest checksum / uniqueness mismatch')
    return p


def lookup_fixture_teams(rows):
    """SELECT-only, fail closed on all ambiguous provider mappings."""
    from football.models import ExternalMatchId, ExternalTeamId, Match
    ids = [int(r['canonical_id']) for r in rows]
    matches = {m['id']: m for m in Match.objects.filter(pk__in=ids).values(
        'id','status','start_timestamp','home_team_id','away_team_id','home_score','away_score')}
    fixtures = {}
    for r in ExternalMatchId.objects.filter(provider='api_football',match_id__in=ids).values('match_id','external_id'):
        fixtures.setdefault(r['match_id'], set()).add(str(r['external_id']))
    tids = {tid for m in matches.values() for tid in (m['home_team_id'],m['away_team_id'])}
    teams = {}
    for r in ExternalTeamId.objects.filter(provider='api_football',team_id__in=tids).values('team_id','external_id'):
        teams.setdefault(r['team_id'], set()).add(str(r['external_id']))
    good, rejects = [], Counter()
    for r in rows:
        mid = int(r['canonical_id'])
        m = matches.get(mid)
        if not m or m['status'] != 'finished' or not m['start_timestamp']:
            rejects['NOT_FINISHED'] += 1; continue
        stamp = parse_date(r['canonical_kickoff_utc'])
        if stamp != m['start_timestamp'].astimezone(timezone.utc):
            rejects['KICKOFF_CHANGED'] += 1; continue
        age = (utcnow() - stamp).total_seconds()/3600
        if not MIN_AGE_H <= age <= MAX_AGE_H:
            rejects['OUTSIDE_CURRENT_AGE_WINDOW'] += 1; continue
        fi = fixtures.get(mid, set())
        if len(fi) != 1 or not API_RE.fullmatch(next(iter(fi),'')):
            rejects['API_FIXTURE_AMBIGUOUS'] += 1; continue
        h, a = teams.get(m['home_team_id'],set()),teams.get(m['away_team_id'],set())
        if (len(h) != 1 or len(a) != 1 or
            not API_RE.fullmatch(next(iter(h),'')) or not API_RE.fullmatch(next(iter(a),'')) or h == a):
            rejects['API_TEAM_AMBIGUOUS'] += 1; continue
        if not (ID_RE.fullmatch(str(r['external_id'])) and ID_RE.fullmatch(str(r['lfa_home_id']))
                and ID_RE.fullmatch(str(r['lfa_away_id'])) and r['lfa_home_id'] != r['lfa_away_id']):
            rejects['LFA_IDS_INVALID'] += 1; continue
        x = {**r, 'api_fixture_id':next(iter(fi)), 'api_home_team_id':next(iter(h)),
             'api_away_team_id':next(iter(a)), 'canonical_score_at_pilot': [m['home_score'],m['away_score']]}
        good.append(x)
    return good, dict(rejects)


def pilot_selection(rows, n=PILOT_N):
    """Deterministic 4/4 coverage, maximize distinct bucket + league."""
    chosen = []
    used_league, buckets = set(), Counter()
    ordered = sorted(rows, key=lambda r: sha('P20_PAIRED_V1|' + str(r['external_id'])))
    for core in (True, False):
        candidates = [r for r in ordered if bool(r['api_raw_core']) == core]
        count = n//2
        for unique_bucket in (True, False):
            for unique_league in (True, False):
                for r in candidates:
                    if count == 0: break
                    if r in chosen: continue
                    if unique_bucket and buckets[r['research_bucket']] > 0: continue
                    if unique_league and r['league_key'] in used_league: continue
                    chosen.append(r); count -= 1
                    buckets[r['research_bucket']] += 1
                    used_league.add(r['league_key'])
        if count:
            raise SystemExit('STOP: insufficient balanced P19 fixtures for pilot')
    return chosen


def parse_date(s, naive_utc=False):
    if not isinstance(s,str): return None
    try: d=datetime.fromisoformat(s.strip().replace('Z','+00:00'))
    except ValueError: return None
    if d.tzinfo is None:
        if not naive_utc: return None
        d=d.replace(tzinfo=timezone.utc)
    return d.astimezone(timezone.utc)


def lfa_gate(target, doc):
    """No inference from names alone: must validate IDs, kickoff and score."""
    if not isinstance(doc,dict) or doc.get('success') is not True:
        return 'LFA_RESPONSE_FAILED'
    data = doc.get('data')
    if not isinstance(data,dict) or str(data.get('match_id')) != str(target['external_id']):
        return 'LFA_MATCH_ID_MISMATCH'
    details = data.get('header') or {}
    h, a = details.get('home') or {}, details.get('away') or {}
    if (str(h.get('id')) != str(target['lfa_home_id']) or
        str(a.get('id')) != str(target['lfa_away_id'])):
        return 'LFA_TEAM_ID_MISMATCH'
    kickoff = parse_date(target['canonical_kickoff_utc'])
    observed = parse_date(data.get('match_date'),naive_utc=True)
    if not observed or not kickoff or abs((observed-kickoff).total_seconds()) > 900:
        return 'LFA_TIME_MISMATCH'
    if data.get('stale') is True:
        return 'LFA_STALE'
    frozen_score = target.get('canonical_score_at_pilot')
    if isinstance(frozen_score,list) and len(frozen_score)==2 and all(x is not None for x in frozen_score):
        try:
            scores = (int(h['score']),int(a['score']))
        except (ValueError,TypeError,KeyError):
            return 'LFA_SCORE_UNVERIFIABLE'
        if scores != tuple(frozen_score):
            return 'LFA_SCORE_MISMATCH'
    return 'RESEARCH_IDENTITY_VALIDATED'


def api_evaluation(target, doc):
    """EMPTY_RESPONSE is a valid data-availability observation, not a network error."""
    if not isinstance(doc,dict): return ('API_BAD_PAYLOAD',{})
    params=doc.get('parameters') or {}
    if params.get('fixture') is not None and str(params.get('fixture')) != str(target['api_fixture_id']):
        return ('API_FIXTURE_MISMATCH',{})
    if doc.get('errors'):
        return ('API_APPLICATION_ERROR',{})
    blocks=doc.get('response')
    if blocks == [] and doc.get('results') == 0:
        return ('API_CONFIRMED_EMPTY',{})
    # Import proven normalizer, including strict home/away external team-ID checks.
    from lfa_p18c_api_maturity_recheck import api_pairs
    paired,status=api_pairs(doc,target['api_home_team_id'],target['api_away_team_id'])
    if status != 'TEAM_IDS_VERIFIED':
        return ('API_UNVERIFIED_'+status,{})
    return ('API_TEAMS_VERIFIED',paired)


def env_guard():
    """Same LIVE_RESEARCH quota protections as successful P18C; fail closed."""
    if os.getenv('API_FOOTBALL_QUOTA_CONSUMER') != 'historical_repair':
        raise SystemExit('STOP: consumer historical_repair required')
    if os.getenv('API_FOOTBALL_BUDGET_MODE') != 'LIVE_RESEARCH':
        raise SystemExit('STOP: quota LIVE_RESEARCH not set')
    if not os.getenv('API_FOOTBALL_API_KEY'):
        raise SystemExit('STOP: API_FOOTBALL_API_KEY missing')
    file=os.getenv('API_FOOTBALL_QUOTA_LEDGER','')
    expected=(Path.cwd()/'logs/api_football_quota.json').resolve()
    if not file or Path(file).resolve()!=expected:
        raise SystemExit('STOP: shared quota ledger mismatch')
    try:
        budgets=json.loads(os.environ['API_FOOTBALL_QUOTA_BUDGETS'])
        reserve=int(os.getenv('API_FOOTBALL_DAILY_RESERVE','100'))
    except (ValueError,KeyError,TypeError):
        raise SystemExit('STOP: bad quota settings')
    if not (isinstance(budgets,dict) and budgets.get('historical_repair')==100 and
            budgets.get('historical')==0 and
            all(type(v) is int and v>=0 for v in budgets.values()) and
            sum(budgets.values())<=7000 and reserve>=100):
        raise SystemExit('STOP: historical_repair quota policy mismatch')
    if not Path(file).is_file():
        raise SystemExit('STOP: API quota ledger missing')


def lfa_balance_known():
    """Most recent LFA P15 observed credit balance, never guess current server balance."""
    detail_files=sorted((ROOT/'p15_shadow_v1'/'details').glob('*.json'))
    observations=[]
    for fp in detail_files:
        obj=load(fp)
        resp=obj.get('response') or {}
        if obj.get('response_sha256') != sha(resp):
            raise SystemExit('STOP: previous P15 receipt checksum invalid')
        bal=resp.get('credits_remaining')
        if isinstance(bal,int) and not isinstance(bal,bool):
            fetched=parse_date(obj.get('fetched_at_utc'))
            if fetched: observations.append((fetched,bal))
    if not observations:
        raise SystemExit('STOP: no prior LFA balance receipts')
    return sorted(observations)[-1][1]


def write_receipt(target,source,body,started,ended,error=None,observed_balance=None):
    payload={'source':source,'canonical_id':int(target['canonical_id']),
             'external_id':str(target['external_id']), 'api_fixture_id':str(target['api_fixture_id']),
             'started_at_utc':started.isoformat(),'fetched_at_utc':ended.isoformat(),
             'cohort_sha256':COHORT,'error':error,'payload':body,
             'payload_sha256':sha(body) if body is not None else None}
    if source=='LFA': payload['credits_remaining']=observed_balance
    path=RUN/'receipts'/f"{target['external_id']}.{source.lower()}.json"
    write_once(path,payload)
    return path


def receipt_file(t, source):
    return RUN/'receipts'/f"{t['external_id']}.{source.lower()}.json"


def choose_plan():
    frozen=require_manifest()
    path=RUN/'pilot_manifest.json'
    if path.is_file():
        p=load(path)
        targets=p.get('targets')
        if (p.get('p19_cohort') != COHORT or not isinstance(targets,list) or
            len(targets) != PILOT_N or sha(targets) != p.get('pilot_sha256')):
            raise SystemExit('STOP: pilot manifest corrupted')
        source={x['external_id']:x for x in frozen['targets']}
        fields=('canonical_id','research_bucket','canonical_kickoff_utc',
                'lfa_home_id','lfa_away_id','api_raw_core','league_key')
        if (len({x['external_id'] for x in targets}) != PILOT_N or
            len({x['api_fixture_id'] for x in targets}) != PILOT_N or
            any(x['external_id'] not in source or
                any(x[k] != source[x['external_id']][k] for k in fields)
                for x in targets)):
            raise SystemExit('STOP: pilot identities differ from P19 freeze')
        return p
    valid, rejected=lookup_fixture_teams(frozen['targets'])
    chosen=pilot_selection(valid)
    if len({r['api_fixture_id'] for r in chosen}) != PILOT_N:
        raise SystemExit('STOP: API fixture ID collision')
    payload={'purpose':'LFA_P20_RESEARCH_ONLY_PAIRED_PILOT','p19_cohort':COHORT,
             'plan_created_utc':utcnow().isoformat(),'exclusions':rejected,
             'targets':chosen,'pilot_sha256':sha(chosen)}
    write_once(path,payload)
    return payload


def collect(p):
    import requests
    from data_collector.api_football.client import ApiFootballClient
    from lfa_p15_shadow_v1 import key_from_env
    try: cap=int(os.environ.get('P20_MAX_PAIRS','0'))
    except ValueError: raise SystemExit('STOP: invalid P20_MAX_PAIRS')
    if cap!=PILOT_N:
        raise SystemExit('STOP: for this frozen pilot require P20_MAX_PAIRS=8')
    env_guard()
    current,rejected=lookup_fixture_teams(p['targets'])
    if len(current) != PILOT_N or rejected:
        raise SystemExit('STOP: current fixture/team mapping or maturity changed: '+str(rejected))
    by_id={x['external_id']:x for x in current}
    mapping_fields=('api_fixture_id','api_home_team_id','api_away_team_id',
                    'canonical_score_at_pilot')
    if any(any(t[k]!=by_id[t['external_id']][k] for k in mapping_fields)
           for t in p['targets']):
        raise SystemExit('STOP: pilot API ID mapping or score changed; no HTTP')
    lfa_key=key_from_env()
    if not lfa_key: raise SystemExit('STOP: LIVE_FOOTBALL_API_KEY missing')
    balance=lfa_balance_known()
    if balance < LFA_LAST_VERIFIED_BALANCE:
        raise SystemExit(f'STOP: known LFA credit balance lower than {LFA_LAST_VERIFIED_BALANCE}')
    if balance-PILOT_N < LFA_RESERVE:
        raise SystemExit('STOP: P20 LFA credit reserve would be violated')
    RUN.mkdir(parents=True,exist_ok=True)
    with (RUN/'.collect.lock').open('a') as fd:
        fcntl.flock(fd,fcntl.LOCK_EX)
        if (RUN/'attempts').exists() and any((RUN/'attempts').iterdir()):
            raise SystemExit('STOP: pilot already attempted; report, do not retry')
        client=ApiFootballClient(cache_dir=str(RUN/'api_cache'), max_retries=0)
        if (client.quota is None or client.quota.consumer!='historical_repair' or
            client.quota.path.resolve() != (Path.cwd()/'logs/api_football_quota.json').resolve()):
            client.close(); raise SystemExit('STOP: quota policy not activated')
        with client.quota.state() as state:
            if state['used'].get('historical_repair',0)>=client.quota.limits['historical_repair']:
                client.close()
                raise SystemExit('STOP: historical_repair daily budget exhausted')
        sent_lfa=sent_api=0
        try:
            for t in p['targets']:
                # Flight marker before any HTTP. Never automatically replay after crash.
                mark=RUN/'attempts'/f"{t['external_id']}.json"
                write_once(mark,{'created_utc':utcnow().isoformat(), 'canonical_id':t['canonical_id'],
                                 'p19_cohort':COHORT,'pilot_sha256':p['pilot_sha256'],
                                 'status':'RESERVED_PAIR_NO_RETRY'})
                lfa_started=utcnow(); doc=None; err=None
                sent_lfa+=1
                try:
                    resp=requests.get('https://live-football-api.com/api/v1/live_match_details',
                        params={'api_key':lfa_key,'match_id':t['external_id'],'lang':'en'},
                        timeout=(5,30), allow_redirects=False)
                    if resp.status_code != 200: err=f'HTTP_{resp.status_code}'
                    else: doc=resp.json()
                except (requests.RequestException,ValueError) as exc:
                    err=type(exc).__name__
                lfa_ended=utcnow()
                bal=doc.get('credits_remaining') if isinstance(doc,dict) else None
                write_receipt(t,'LFA',doc,lfa_started,lfa_ended,err,bal)
                if err or not isinstance(bal,int) or isinstance(bal,bool) or bal< LFA_RESERVE:
                    print('STOP: LFA failed, missing credits or reserve exhausted',t['canonical_id'],err,bal)
                    break
                balance=bal
                gate=lfa_gate(t,doc)
                print('LFA',t['canonical_id'],gate,'balance',bal)
                if gate!='RESEARCH_IDENTITY_VALIDATED':
                    print('STOP: LFA identity/time/score quarantine; no API request for this pair')
                    break
                if (utcnow()-lfa_ended).total_seconds()>MAX_GAP_SECONDS:
                    print('STOP: paired measurement age expired before API request')
                    break
                api_started=utcnow(); api_doc=None; api_err=None
                sent_api+=1
                try:
                    api_doc=client.get('fixtures/statistics',{'fixture':str(t['api_fixture_id'])},use_cache=False)
                except Exception as exc:
                    api_err=type(exc).__name__
                api_ended=utcnow()
                write_receipt(t,'API',api_doc,api_started,api_ended,api_err)
                api_gate,_=api_evaluation(t,api_doc) if api_doc is not None else ('API_FETCH_ERROR',{})
                elapsed=abs((api_ended-lfa_ended).total_seconds())
                print('API',t['canonical_id'],api_gate,'gap_s',round(elapsed,1),'quota_remaining',client.daily_remaining)
                if api_err or elapsed>MAX_GAP_SECONDS:
                    print('STOP: API error or paired capture gap exceeded'); break
                if balance <= LFA_RESERVE:
                    print('STOP: LFA reserve reached'); break
                time.sleep(.6)
        finally:
            client.close()
        print('P20_HTTP LFA',sent_lfa,'API',sent_api, 'LAST_LFA_BALANCE',balance)
        print('P20 paired pilot: use P20_MODE=report; NO DB WRITES / NO SAFE')


def evaluate(p):
    from lfa_p18c_api_maturity_recheck import lfa_pairs
    counts=Counter()
    rows=[]
    for t in p['targets']:
        result={'canonical_id':t['canonical_id'],'lfa_id':t['external_id'],
                'bucket':t['research_bucket'],'baseline':'API_CORE' if t['api_raw_core'] else 'API_GAP'}
        marker=RUN/'attempts'/f"{t['external_id']}.json"
        lfa_fp=receipt_file(t,'LFA'); api_fp=receipt_file(t,'API')
        result['attempted']=marker.is_file()
        if not (lfa_fp.is_file() and api_fp.is_file()):
            counts['NO_PAIRED_RECEIPT']+=1
            result['status']='NO_PAIRED_RECEIPT';rows.append(result);continue
        rec_l,rec_a=load(lfa_fp),load(api_fp)
        for rec,s in ((rec_l,'LFA'),(rec_a,'API')):
            if (rec.get('source')!=s or rec.get('cohort_sha256')!=COHORT or
                rec.get('external_id')!=t['external_id'] or
                rec.get('canonical_id')!=t['canonical_id'] or
                rec.get('payload_sha256') != (sha(rec.get('payload')) if rec.get('payload') is not None else None)):
                raise SystemExit('STOP: altered/mismatched P20 receipt: '+str(t['external_id']))
        gate=lfa_gate(t,rec_l['payload'])
        started=parse_date(rec_l.get('fetched_at_utc'))
        finished=parse_date(rec_a.get('fetched_at_utc'))
        gap=abs((finished-started).total_seconds()) if started and finished else math.inf
        api_status,api_vals=api_evaluation(t,rec_a.get('payload'))
        result.update({'gap_seconds':round(gap,1) if math.isfinite(gap) else None,
                       'lfa_gate':gate,'api_status':api_status})
        if (gate!='RESEARCH_IDENTITY_VALIDATED' or gap>MAX_GAP_SECONDS or
            api_status not in ('API_CONFIRMED_EMPTY','API_TEAMS_VERIFIED') or
            rec_l.get('error') or rec_a.get('error')):
            result['status']='QUARANTINE';counts['QUARANTINE']+=1;rows.append(result);continue
        lfa=rec_l['payload']['data']
        lfa_vals=lfa_pairs(lfa)
        lf=all(k in lfa_vals for k in CORE)
        af=all(k in api_vals for k in CORE)
        counts['VALID_PAIRS']+=1
        counts['LFA_CORE']+=int(lf)
        counts['API_CORE']+=int(af)
        counts['LFA_XG']+=int('expected_goals' in lfa_vals)
        counts['API_XG']+=int('expected_goals' in api_vals)
        counts['API_CONFIRMED_EMPTY']+=int(api_status=='API_CONFIRMED_EMPTY')
        counts['LFA_ONLY']+=int(lf and not af)
        counts['API_ONLY']+=int(af and not lf)
        counts['BOTH_CORE']+=int(af and lf)
        counts['NEITHER_CORE']+=int(not af and not lf)
        result.update({'status':'VALID_RESEARCH_PAIR','lfa_core':lf,'api_core':af,
            'lfa_xg':'expected_goals' in lfa_vals,'api_xg':'expected_goals' in api_vals,
            'overlap':{k:{'lfa':list(lfa_vals[k]),'api':list(api_vals[k])} for k in set(lfa_vals)&set(api_vals)}})
        rows.append(result)
        counts['VALID_BASELINE_'+result['baseline']]+=1
    print('LFA P20 — PAIRED SHADOW PILOT / ALL RESEARCH ONLY')
    print('P19',COHORT,'PILOT',p['pilot_sha256'])
    print('TOTALS',dict(counts),'TARGETS',len(p['targets']))
    for r in rows:
        print(' ',r['canonical_id'],r['baseline'],r['bucket'],r['status'],
              'LFA',r.get('lfa_core'),'API',r.get('api_core'),'gap_s',r.get('gap_seconds'))
    print('MAX_PAIR_GAP_SECONDS',MAX_GAP_SECONDS,'LFA_RESERVE',LFA_RESERVE)
    report={'type':'P20_RESEARCH_ONLY_NO_PROMOTION','created_utc':utcnow().isoformat(),
            'p19_cohort':COHORT,'pilot_sha256':p['pilot_sha256'],
            'counts':dict(counts),'rows':rows,
            'notes':['P19 balanced stratified cohort pilot; not representative of all leagues.',
                     'LFA match_date is naive and treated as UTC as a provisional assumption.',
                     'Identity links remain research-only; hard guard on LFA team IDs/time/score.',
                     'API-Football results=0 response=[] is verified absence of stats in response.',
                     'No production metrics, canonical writes, or model feature injection.']}
    file=RUN/'reports'/('p20_report_'+utcnow().strftime('%Y%m%dT%H%M%S%fZ')+'.json')
    write_once(file,report)
    print('REPORT',file)


def main():
    mode=os.getenv('P20_MODE','plan').lower()
    if mode not in ('plan','collect','report'):
        raise SystemExit('STOP: P20_MODE must be plan|collect|report')
    if mode=='plan':
        p=choose_plan()
        print('LFA P20 PLAN / NO HTTP / SELECT-only Django when creating pilot')
        print('P19 COHORT',COHORT,'PILOT',p['pilot_sha256'],'TARGETS',len(p['targets']),
              'EXCLUSIONS',p.get('exclusions'))
        print('BASELINES',dict(Counter('API_CORE' if x['api_raw_core'] else 'API_GAP' for x in p['targets'])))
        print('BUCKETS',dict(Counter(x['research_bucket'] for x in p['targets'])))
        for r in p['targets']:
            print(' ',r['canonical_id'],r['external_id'],r['research_bucket'],
                  'API_CORE',r['api_raw_core'],'fixture',r['api_fixture_id'])
        print('MANIFEST',RUN/'pilot_manifest.json')
    else:
        p=choose_plan()
        if mode=='collect': collect(p)
        else: evaluate(p)

if __name__=='__main__':
    main()
