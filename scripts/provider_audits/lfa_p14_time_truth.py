"""LFA P14: timestamp cross-check for P13 proposals, read-only Django.

Default: 0 HTTP, 0 DB writes. Optional LFA_P14_PROBE=1: at most 12
GET /live_match_details (8 shifted + 2 zero-shift + 2 cross-date IDs).
No provider/canonical links are written or promoted.
"""
from __future__ import annotations

import getpass
import json
import os
import re
import time
from collections import Counter, defaultdict
from datetime import datetime, timedelta, timezone
from pathlib import Path

from football.models import Match

ROOTS = sorted(Path('artifacts/provider_audits').glob('lfa_p0_*'))
if not ROOTS:
    raise SystemExit('Missing LFA P0 receipts')
ROOT = ROOTS[-1]
P13 = json.loads((ROOT / 'lfa_p13_calendar_alias.json').read_text(encoding='utf-8'))
P10 = json.loads((ROOT / 'lfa_p10_group_aware.json').read_text(encoding='utf-8'))
assert len(P13['new_candidates']) == 325 and len(P10['rows']) == 479, 'Cohort changed; STOP'

raw = defaultdict(list)
for fp in sorted(ROOT.glob('[0-9][0-9]_matches.json')):
    data = json.loads(fp.read_text(encoding='utf-8')).get('data') or {}
    assert data.get('timezone') == 'UTC', f'Unexpected calendar timezone in {fp}'
    day = data.get('date')
    assert isinstance(day, str) and re.fullmatch(r'\d{4}-\d\d-\d\d', day), fp
    for m in data.get('matches') or []:
        if isinstance(m, dict) and m.get('id'):
            raw[str(m['id'])].append((day, m))
assert len(raw) == 1723, f'Changed raw universe {len(raw)}'
duplicates = {x for x, copies in raw.items() if len(copies) > 1}
assert len(duplicates) == 34, f'Unexpected duplicate count {len(duplicates)}'


def parse_iso_absolute(value):
    if not isinstance(value, str) or not value.strip():
        return None
    s = value.strip()
    if s.endswith('Z'):
        s = s[:-1] + '+00:00'
    try:
        dt = datetime.fromisoformat(s)
    except ValueError:
        return None
    if dt.tzinfo is None:
        return None
    return dt.astimezone(timezone.utc)


def parse_epoch(value):
    if isinstance(value, bool):
        return None
    if not isinstance(value, (int, float)):
        return None
    try:
        n = float(value)
        if n > 10**12:
            n /= 1000
        dt = datetime.fromtimestamp(n, tz=timezone.utc)
        return dt if 2000 <= dt.year <= 2040 else None
    except (ValueError, OverflowError, OSError):
        return None


def calendar_time(day, m):
    clock = str(m.get('kickoff') or '')
    if not re.fullmatch(r'\d{1,2}:\d\d(?::\d\d)?', clock):
        return None
    try:
        return datetime.fromisoformat(f'{day}T{clock}').replace(tzinfo=timezone.utc)
    except ValueError:
        return None


def detail_from_receipt(obj, mid):
    if not isinstance(obj, dict):
        return (None, 'INVALID_RECEIPT')
    # P5 stores {response: API response}; P14 stores same wrapper.
    response = obj.get('response') if 'response' in obj else obj
    if not isinstance(response, dict):
        return (None, 'INVALID_RESPONSE')
    data = response.get('data') or {}
    if not isinstance(data, dict):
        return (None, 'INVALID_DATA')
    if str(data.get('match_id') or '') != mid:
        return (None, 'MATCH_ID_MISMATCH')
    moment = parse_iso_absolute(data.get('match_date'))
    return (moment, 'EXPLICIT_MATCH_DATE' if moment else 'NO_ABSOLUTE_MATCH_DATE')


def file_receipt(mid):
    for folder in ('p14_time_details', 'p5_details'):
        fp = ROOT / folder / f'{mid}.json'
        if fp.is_file():
            return fp
    return None


# Available supporting absolute timestamps in previously captured receipts.
other_evidence = defaultdict(list)
for fp in sorted(ROOT.glob('[0-9][0-9]_league_fixtures.json')):
    data = json.loads(fp.read_text(encoding='utf-8')).get('data') or {}
    if data.get('timezone') != 'UTC':
        continue
    for week in data.get('weeks') or []:
        for m in (week.get('matches') or []):
            if not isinstance(m, dict) or not m.get('id'):
                continue
            day = m.get('date')
            if isinstance(day, str) and re.fullmatch(r'\d{4}-\d\d-\d\d', day):
                when = calendar_time(day, m)
                if when:
                    other_evidence[str(m['id'])].append(('league_fixtures', when))
for fp in sorted(ROOT.glob('[0-9][0-9]_team_matches.json')):
    data = json.loads(fp.read_text(encoding='utf-8')).get('data') or {}
    if data.get('timezone') != 'UTC':
        continue
    for m in data.get('matches') or []:
        if isinstance(m, dict) and m.get('id'):
            when = parse_epoch(m.get('timestamp'))
            if when:
                other_evidence[str(m['id'])].append(('team_matches_epoch', when))

shifted = [x for x in P13['new_candidates'] if x['method'] == 'DAY_SHIFT_REVIEW']
controls = [x for x in P13['new_candidates'] if x['method'] == 'STRONG_NAMES_TIME'
            and x['clock_shift_hypothesis_hours'] == 0]
assert len(shifted) == 19, f'Day-shift candidate count changed: {len(shifted)}'


def pick_varied(items, k):
    """Prefer distinct leagues, then fill with remaining IDs."""
    picks, leagues, chosen = [], set(), set()
    for x in items:
        lid = str((raw[x['external_id']][0][1].get('league') or {}).get('id'))
        if lid not in leagues and x['external_id'] not in chosen:
            picks.append(x)
            leagues.add(lid)
            chosen.add(x['external_id'])
            if len(picks) == k:
                return picks
    for x in items:
        if x['external_id'] not in chosen:
            picks.append(x)
            chosen.add(x['external_id'])
            if len(picks) == k:
                break
    return picks


plus = sorted([x for x in shifted if x['clock_shift_hypothesis_hours'] > 0], key=lambda x:x['external_id'])
minus = sorted([x for x in shifted if x['clock_shift_hypothesis_hours'] < 0], key=lambda x:x['external_id'])
selected = pick_varied(plus, 4) + pick_varied(minus, 4)
selected += pick_varied(sorted(controls, key=lambda x:x['external_id']), 2)
duplicate_ids = sorted(duplicates, key=lambda x: (min(d for d,_ in raw[x]),x))[:2]
targets = [(x['external_id'],x['method'],x.get('canonical_id')) for x in selected]
targets += [(mid, 'CROSS_DATE_CONTROL', None) for mid in duplicate_ids]
assert len(targets) <= 12 and len({x[0] for x in targets}) == len(targets)

# HTTP optional, strictly capped; inspect and store full source JSON privately.
new_requests = 0
last_balance = None
if os.environ.get('LFA_P14_PROBE') == '1':
    import requests
    key = os.getenv('LIVE_FOOTBALL_API_KEY', '').strip()
    if not key and Path('.env').is_file():
        for line in Path('.env').read_text(encoding='utf-8').splitlines():
            if line.startswith('LIVE_FOOTBALL_API_KEY='):
                key = line.split('=', 1)[1].strip().strip('"\'')
                break
    if not key:
        key = getpass.getpass('LFA key (hidden): ').strip()
    if not key:
        raise SystemExit('Missing API key; no HTTP sent')
    folder = ROOT / 'p14_time_details'
    folder.mkdir(parents=True, exist_ok=True)
    folder.chmod(0o700)
    min_balance = int(os.environ.get('LFA_P14_RESERVE', '450'))
    if min_balance < 0:
        raise SystemExit('Negative reserve forbidden')
    for mid, kind, cid in targets:
        if file_receipt(mid):
            continue
        if new_requests >= 12 or (last_balance is not None and last_balance <= min_balance):
            print('STOP: request cap or balance reserve')
            break
        if not re.fullmatch(r'[A-Za-z0-9_-]{8,128}',mid):
            continue
        try:
            res = requests.get(
                'https://live-football-api.com/api/v1/live_match_details',
                params={'api_key': key, 'match_id': mid, 'lang': 'en'},
                timeout=(5, 30), allow_redirects=False,
            )
            new_requests += 1
            if res.status_code != 200:
                print('STOP HTTP',res.status_code,'ID',mid)
                break
            obj = res.json()
            if not isinstance(obj,dict) or obj.get('success') is not True:
                print('STOP invalid API response for',mid)
                break
            balance = obj.get('credits_remaining')
            if isinstance(balance,int):
                last_balance = balance
            path = folder / f'{mid}.json'
            temp = folder / f'.{mid}.tmp'
            with temp.open('x',encoding='utf-8') as f:
                os.chmod(temp, 0o600)
                json.dump({'fetched_at_utc':datetime.now(timezone.utc).isoformat(),
                           'external_id':mid,'response':obj},f,ensure_ascii=False)
            temp.replace(path)
            print('RECEIPT',kind,mid,'remaining',last_balance)
            time.sleep(0.6)
        except (requests.RequestException,ValueError, OSError) as exc:
            print('STOP network/file:',type(exc).__name__,mid)
            break

# Evaluate ALL 19 shifted records, not just sampled HTTP targets.
canonical_ids = {int(x['canonical_id']) for x in shifted + controls}
canon = {m['id']:m for m in Match.objects.filter(id__in=canonical_ids).values(
    'id','start_timestamp','home_team__name','away_team__name', 'status',
)}
statuses = Counter()
rows = []
for x in shifted + controls:
    mid = str(x['external_id'])
    cid = int(x['canonical_id'])
    when = canon.get(cid,{}).get('start_timestamp')
    fp = file_receipt(mid)
    stamp, note = (None, 'NO_STORED_DETAIL')
    if fp:
        stamp, note = detail_from_receipt(json.loads(fp.read_text(encoding='utf-8')),mid)
    delta = round((stamp - when).total_seconds()/60, 1) if stamp and when else None
    status = ('ABSOLUTE_ALIGNED' if delta is not None and abs(delta) <= 15 else
              'ABSOLUTE_CONFLICT' if delta is not None else 'ABSOLUTE_UNAVAILABLE')
    statuses[status] += 1
    source_day, source_item = raw[mid][0]
    source_start = calendar_time(source_day,source_item)
    rows.append({
        'external_id':mid,'canonical_id':cid,'method':x['method'],
        'p13_shift_h':x['clock_shift_hypothesis_hours'],
        'lfa_calendar_utc_guess':source_start.isoformat() if source_start else None,
        'lfa_explicit_match_date_utc':stamp.isoformat() if stamp else None,
        'canonical_kickoff_utc':when.isoformat() if when else None,
        'absolute_minus_canonical_minutes':delta,'absolute_status':status,
        'detail_status':note,
        'supporting_source_timestamps':[{'source':src,'utc':dt.isoformat()} for src,dt in other_evidence.get(mid,[])],
        'policy':'REVIEW_ONLY_NO_SAFE',
    })

dup_rows = []
for mid in sorted(duplicates):
    fp = file_receipt(mid)
    stamp,note = (None, 'NO_STORED_DETAIL')
    if fp:
        stamp,note = detail_from_receipt(json.loads(fp.read_text(encoding='utf-8')),mid)
    dup_rows.append({
        'external_id':mid,'date_variants':[{'day':day,'clock':item.get('kickoff'),
            'assumed_utc':(calendar_time(day,item).isoformat() if calendar_time(day,item) else None)}
            for day,item in raw[mid]],
        'explicit_match_date_utc':stamp.isoformat() if stamp else None,
        'matched_variant_days':[day for day,item in raw[mid] if stamp and calendar_time(day,item) and
            abs((stamp-calendar_time(day,item)).total_seconds())<=900],
        'status':note,'policy':'QUARANTINE',
    })

report = {
    'policy':'P14_DIAGNOSTIC_ONLY_NO_DB_WRITES_NO_SAFE_PROMOTION',
    'root':str(ROOT),'p13_shifted_count':len(shifted),
    'p13_zero_shift_controls_count':len(controls),
    'total_p13_candidates':325,'total_p10_candidates':479,
    'new_requests_this_run':new_requests,'last_known_balance':last_balance,
    'selected_probe_targets':targets,'absolute_outcomes':dict(statuses),
    'rows':rows,'cross_date_duplicates':dup_rows,
}
out = ROOT / 'lfa_p14_time_truth.json'
out.write_text(json.dumps(report,ensure_ascii=False,indent=2),encoding='utf-8')
print('LFA P14 — CLOCK TRUTH / ZERO DB WRITES / ALL REVIEW ONLY')
print('New HTTP requests:',new_requests,'known balance:',last_balance)
print('P13 day-shift candidates:',len(shifted),'other zero-shift controls:',len(controls))
print('Cross-date IDs still quarantined:',len(dup_rows))
print('ABSOLUTE OUTCOMES:',dict(statuses))
for r in rows:
    if r['method']=='DAY_SHIFT_REVIEW':
        print(' SHIFT',r['external_id'],'hyp=',r['p13_shift_h'],
              'verified_offset_min=',r['absolute_minus_canonical_minutes'],
              r['absolute_status'],r['detail_status'])
for r in dup_rows:
    if r['explicit_match_date_utc']:
        print(' DUPLICATE',r['external_id'],'actual=',r['explicit_match_date_utc'],
              'matching_calendar_days=',r['matched_variant_days'])
print('REPORT:',out)
print('PRODUCTION SAFE LINKS: 0')
if os.environ.get('LFA_P14_PROBE') != '1':
    print('To probe <=12 requests: LFA_P14_PROBE=1 python manage.py shell < script')
