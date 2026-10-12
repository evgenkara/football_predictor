#!/usr/bin/env python3
"""Bounded production API-Football gap-fill: direct, causally timestamped endpoints.

Called AFTER normal Match Center live-all collection. Uses the SAME client,
SAME match_center quota ledger/cap and P36 HTTP observer. Does not mutate DB.
It collects only missing capability responses into append-only receipts.
One HTTP attempt maximum per normal timer cycle, 25/day total; never retries.

Early fixture/lineup calls are possible causal prematch observations; fixture
statistics, players, and events collected after completion are historical ONLY.
Never present post-match responses as prematch model evidence.
"""
from __future__ import annotations

from collections import Counter, defaultdict
from datetime import datetime, timezone, timedelta
import fcntl
import json
import os
from pathlib import Path
import re
import sys

ROOT = Path('/data/projects/football_predictor')
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))
ATTEMPTS = ROOT / 'artifacts/api_football/gapfill_attempts_v1'
MAX_DAILY = 25
CATEGORY_CAP = {'LINEUPS_T30': 8, 'LINEUPS_T15': 6,
                'STATISTICS': 7, 'PLAYERS': 3, 'EVENTS': 1}
ALLOWED_STATUSES = {'scheduled','notstarted','not_started','not started','ns','upcoming'}


def now_utc():
    return datetime.now(timezone.utc)


def eligible(item, now):
    """Return all eligible missing capabilities in priority order."""
    kickoff = item['kickoff']
    status = str(item['status']).lower()
    mins = (kickoff - now).total_seconds() / 60
    if status in ALLOWED_STATUSES:
        if 32 <= mins <= 44:
            return [('LINEUPS_T30', 'fixtures/lineups')]
        if 17 <= mins <= 29:
            return [('LINEUPS_T15', 'fixtures/lineups')]
        return []
    if status != 'finished' or not -2880 <= mins <= -35:
        return []
    result=[]
    if not item['has_statistics']:
        result.append(('STATISTICS', 'fixtures/statistics'))
    if not item['has_players']:
        result.append(('PLAYERS', 'fixtures/players'))
    if not item['has_events']:
        result.append(('EVENTS', 'fixtures/events'))
    return result


def usable(data, category):
    if not isinstance(data, dict) or not isinstance(data.get('response'), list):
        return False
    response = data['response']
    if category == 'STATISTICS':
        return len(response) == 2 and any(
            isinstance(row, dict) and any(
                isinstance(x, dict) and x.get('value') is not None
                for x in row.get('statistics', []) or []
            ) for row in response)
    if category == 'PLAYERS':
        return len(response) == 2 and any(
            isinstance(row, dict) and bool(row.get('players')) for row in response)
    if category == 'EVENTS':
        return len(response) > 0
    return False


def db_candidates(now):
    """Read canonical external ID and current synthetic RAW coverage, read-only."""
    import django
    manage = (ROOT / 'manage.py').read_text()
    match = re.search(r'''setdefault\s*\(\s*['"]DJANGO_SETTINGS_MODULE['"]\s*,\s*['"]([^'"]+)['"]''', manage)
    if not match:
        raise RuntimeError('Django settings module missing')
    os.environ['DJANGO_SETTINGS_MODULE'] = match.group(1)
    django.setup()
    from django.db import connection
    from football.models import RawMatchData
    sql = '''
      SELECT m.id, m.start_timestamp, m.status, e.external_id::text,
             st.data, pl.data, ev.data
      FROM public.football_match m
      JOIN public.football_externalmatchid e
        ON e.match_id=m.id AND e.provider='api_football'
      LEFT JOIN public.football_rawmatchdata st
        ON st.match_id=m.id AND st.provider='api_football' AND st.data_type=%s
      LEFT JOIN public.football_rawmatchdata pl
        ON pl.match_id=m.id AND pl.provider='api_football' AND pl.data_type=%s
      LEFT JOIN public.football_rawmatchdata ev
        ON ev.match_id=m.id AND ev.provider='api_football' AND ev.data_type=%s
      WHERE m.start_timestamp BETWEEN %s AND %s
        AND m.status IN ('finished','scheduled','notstarted','not_started','ns','upcoming')
      ORDER BY m.start_timestamp DESC
      LIMIT 1800
    '''
    with connection.cursor() as cur:
        cur.execute(sql, (
            str(RawMatchData.DataType.STATISTICS),
            str(RawMatchData.DataType.PLAYERS),
            str(RawMatchData.DataType.EVENT),
            now - timedelta(days=2), now + timedelta(hours=1),
        ))
        rows = cur.fetchall()
    result=[]
    for mid, ko, status, eid, st, pl, ev in rows:
        if not (isinstance(eid, str) and eid.isdecimal() and len(eid) <= 16):
            continue
        raw=[json.loads(x) if isinstance(x, str) else x for x in (st,pl,ev)]
        result.append({'id':mid, 'kickoff':ko, 'status':status, 'external_id':eid,
                       'has_statistics': usable(raw[0], 'STATISTICS'),
                       'has_players': usable(raw[1], 'PLAYERS'),
                       'has_events': usable(raw[2], 'EVENTS')})
    return result


def ledger_gate():
    ledger_path=os.getenv('API_FOOTBALL_QUOTA_LEDGER')
    limits_env=os.getenv('API_FOOTBALL_QUOTA_BUDGETS')
    if not ledger_path or not limits_env:
        raise RuntimeError('Missing shared quota policy')
    if Path(ledger_path).resolve() != ROOT / 'logs/api_football_quota.json':
        raise RuntimeError('Unexpected shared quota ledger')
    limits=json.loads(limits_env)
    doc=json.loads(Path(ledger_path).read_text())
    today=now_utc().date().isoformat()
    if doc.get('day') != today or not isinstance(doc.get('remaining'),int):
        raise RuntimeError('Quota ledger UTC day inconsistent')
    if isinstance(doc.get('quota_header_hold'),dict) and doc['quota_header_hold'].get('day') == today:
        raise RuntimeError('Quota header anomaly hold')
    used=doc.get('used',{})
    current=used.get('match_center',0)
    cap=limits.get('match_center',0)
    if not (type(current) is int and type(cap) is int and current < cap-100):
        return False
    protected=500+sum(max(0,limits.get(x,0)-used.get(x,0))
                      for x in ('odds','odds_retry','odds_m20'))
    return doc['remaining'] > protected + 200


def attempt_key(item, category):
    return f"{item['id']}_{item['external_id']}_{category}.attempt.json"


def choose(rows, counts, today_dir, now):
    # No duplicates or external identity collisions, even across different matches.
    identities=defaultdict(set)
    for r in rows:
        identities[r['external_id']].add(r['id'])
    picks=[]
    for row in rows:
        if len(identities[row['external_id']]) != 1:
            continue
        for cat, endpoint in eligible(row, now):
            if counts[cat] >= CATEGORY_CAP[cat]:
                continue
            if (today_dir / attempt_key(row,cat)).exists():
                continue
            # Prevent repeating the same provider call on the next UTC day.
            yesterday = today_dir.parent / (now-timedelta(days=1)).date().isoformat()
            if (yesterday / attempt_key(row,cat)).exists():
                continue
            priority=list(CATEGORY_CAP).index(cat)
            picks.append((priority, abs((row['kickoff']-now).total_seconds()), row['id'], row, cat, endpoint))
    if not picks:
        return None
    picks.sort(key=lambda x:x[:3])
    return picks[0][3:]


def live():
    if Path.cwd().resolve() != ROOT:
        raise RuntimeError('Not project root')
    if os.getenv('API_FOOTBALL_QUOTA_CONSUMER') != 'match_center':
        raise RuntimeError('Only shared match_center quota consumer supported')
    if (os.getenv('MAGICSCORE_P36_MAIN_HTTP_ARCHIVE') != '1'
            or os.getenv('MAGICSCORE_P36_HTTP_OBSERVER') != '1'):
        raise RuntimeError('Immutable HTTP observer must be enabled')
    today_dir=ATTEMPTS / now_utc().date().isoformat()
    today_dir.mkdir(parents=True,exist_ok=True,mode=0o700)
    with (ATTEMPTS / '.gapfill.lock').open('a') as lock:
        fcntl.flock(lock,fcntl.LOCK_EX)
        existing=list(today_dir.glob('*.attempt.json'))
        if len(existing) >= MAX_DAILY or not ledger_gate():
            print('GAPFILL: skip (daily cap or protected quota)')
            return
        counts=Counter()
        for file in existing:
            for cat in CATEGORY_CAP:
                if file.name.endswith('_'+cat+'.attempt.json'):
                    counts[cat]+=1
        now=now_utc()
        rows=db_candidates(now)
        selection=choose(rows,counts,today_dir,now)
        if not selection:
            print('GAPFILL: no missing data due / HTTP 0')
            return
        item, category, endpoint=selection
        # Re-read the source identity and kickoff before authorizing transport.
        def guard():
            current=db_candidates(now_utc())
            exact=[x for x in current if x['id']==item['id']]
            if len(exact)!=1 or exact[0]['external_id']!=item['external_id']:
                raise RuntimeError('External fixture identity changed before transport')
            from django.db import connection
            with connection.cursor() as cursor:
                cursor.execute('''
                    SELECT DISTINCT match_id FROM public.football_externalmatchid
                    WHERE provider='api_football' AND external_id::text=%s
                    LIMIT 2
                ''', [item['external_id']])
                owners=[x[0] for x in cursor.fetchall()]
            if owners != [item['id']]:
                raise RuntimeError('Global provider fixture ID is not uniquely mapped')
            if exact[0]['status']!=item['status'] or exact[0]['kickoff']!=item['kickoff']:
                raise RuntimeError('Fixture status/kickoff changed before transport')
            if (category,endpoint) not in eligible(exact[0],now_utc()):
                raise RuntimeError('Endpoint no longer eligible at request time')
            if not ledger_gate():
                raise RuntimeError('Protected quota became unavailable')
        from data_collector.api_football.client import ApiFootballClient
        client=ApiFootballClient(max_retries=0)
        if client.quota is None or client.quota.consumer != 'match_center':
            raise RuntimeError('Shared quota manager missing')
        if not getattr(client.session,'_magicscore_p36_observer',False):
            raise RuntimeError('Immutable HTTP archive not attached')
        guard()
        target=today_dir / attempt_key(item,category)
        data={'schema':'magicscore-gapfill-attempt-v1',
              'created_utc':now_utc().isoformat(),
              'canonical_match_id':item['id'],'external_fixture_id':item['external_id'],
              'endpoint':endpoint,'category':category,'kickoff_utc':item['kickoff'].isoformat()}
        fd=os.open(target,os.O_WRONLY | os.O_CREAT | os.O_EXCL,0o600)
        with os.fdopen(fd,'w') as out:
            json.dump(data,out,sort_keys=True)
            out.flush()
            os.fsync(out.fileno())
        print('GAPFILL_REQUEST:', endpoint, 'fixture=',item['external_id'],
              'canonical=',item['id'],'category=',category,flush=True)
        try:
            # Exactly one provider request, already charged by DailyQuota.
            payload=client.get(endpoint, {'fixture':item['external_id']},
                               use_cache=False, before_request=guard)
            response=payload.get('response') if isinstance(payload,dict) else None
            n=len(response) if isinstance(response,list) else None
            if category.startswith('LINEUPS_'):
                xi=[len(t.get('startXI') or []) for t in response
                    if isinstance(t,dict)] if isinstance(response,list) else []
                useful=len(xi)==2 and all(count==11 for count in xi)
            else:
                useful=usable(payload,category)
            print('GAPFILL_COMPLETE: endpoint=',endpoint,'result_rows=',n,
                  'useful=',useful,'immutable_http=ON','DB_WRITES=0',flush=True)
        finally:
            client.session.close()


def main():
    import argparse
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument('--collect',action='store_true')
    args=p.parse_args()
    if args.collect:
        live()
    else:
        print('GAPFILL READY: call --collect only from quota-bound Match Center service')

if __name__=='__main__':
    main()
