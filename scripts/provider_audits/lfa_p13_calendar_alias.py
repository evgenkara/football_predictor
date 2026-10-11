"""LFA P13 — investigate calendar-day drift and alias gaps; offline, SELECT only.

Run: python manage.py shell < scripts/provider_audits/lfa_p13_calendar_alias.py
This NEVER approves/creates a SAFE identity, never performs HTTP or DB writes.
P10 candidates stay untouched, duplicated source IDs stay quarantined.
"""
from __future__ import annotations

import json
import re
import unicodedata
from collections import Counter, defaultdict
from datetime import datetime, timedelta, timezone
from difflib import SequenceMatcher
from pathlib import Path

from football.models import Match

ROOTS = sorted(Path('artifacts/provider_audits').glob('lfa_p0_*'))
if not ROOTS:
    raise SystemExit('P0 receipts not found')
ROOT = ROOTS[-1]
P10 = json.loads((ROOT / 'lfa_p10_group_aware.json').read_text(encoding='utf-8'))
assert len(P10['rows']) == 479, 'Changed P10 cohort; audit before proceeding'

raw = defaultdict(list)
days = set()
for fp in sorted(ROOT.glob('[0-9][0-9]_matches.json')):
    data = json.loads(fp.read_text(encoding='utf-8')).get('data') or {}
    assert data.get('timezone') == 'UTC', f'Unexpected timezone: {fp}'
    day = str(data['date'])
    datetime.fromisoformat(day)
    days.add(day)
    for x in data.get('matches') or []:
        if isinstance(x, dict) and x.get('id'):
            raw[str(x['id'])].append((day, x))
assert len(raw) == 1723, f'Changed RAW population: {len(raw)}'
duplicates = {ext for ext, copies in raw.items() if len(copies) != 1}
assert len(duplicates) == 34, f'Changed duplicate population: {len(duplicates)}'
existing = {str(x['external_id']): x for x in P10['rows']}
reserved = {int(x['canonical_id']) for x in P10['rows']}
assert len(reserved) == len(existing) == 479, 'P10 collisions or duplicates'


def norm(s):
    s = str(s or '').lower().translate(str.maketrans({'ø':'o', 'ł':'l', 'đ':'d', 'ß':'ss'}))
    s = unicodedata.normalize('NFKD', s)
    s = ''.join(c for c in s if not unicodedata.combining(c))
    s = ' '.join(re.findall(r'[a-z0-9]+', s))
    return s


def sim(a, b):
    a, b = norm(a), norm(b)
    if not a or not b:
        return 0.0
    return max(SequenceMatcher(None, a, b).ratio(),
               SequenceMatcher(None, a.replace(' ', ''), b.replace(' ', '')).ratio())


def token_alias(a, b):
    a, b = norm(a), norm(b)
    at, bt = a.split(), b.split()
    if not at or not bt:
        return False
    # Strict containment of distinctive names such as Tokushima/Vortis;
    # matching generic FC, City, United or Motors alone is insufficient.
    short, long = (at, bt) if len(at) <= len(bt) else (bt, at)
    stop = {'fc','cf','sc','sv','sk','fk','afc','club','city','united','motors','sporting','de','la','the'}
    significant = [t for t in short if len(t) >= 4 and t not in stop]
    return bool(significant) and all(t in long for t in significant) and (
        len(significant) >= 2 or significant[0] == long[0]
    )


def utc(day, x):
    t = str(x.get('kickoff') or '')
    if not re.fullmatch(r'\d{1,2}:\d{2}(?::\d{2})?', t):
        return None
    try:
        return datetime.fromisoformat(f'{day}T{t}').replace(tzinfo=timezone.utc)
    except ValueError:
        return None


def num(v):
    try:
        return int(v) if v is not None and str(v).strip() else None
    except (ValueError, TypeError):
        return None


def finished(item):
    st = item.get('status') or {}
    return isinstance(st, dict) and (
        str(st.get('state','')).lower() == 'postgame' or
        str(st.get('status','')).lower() in {'finished','ft','ended'}
    )

canon = {}
for day in days:
    dt = datetime.fromisoformat(day).replace(tzinfo=timezone.utc)
    qs = Match.objects.filter(
        start_timestamp__gte=dt - timedelta(days=2),
        start_timestamp__lt=dt + timedelta(days=3),
    ).values(
        'id','start_timestamp','home_team_id','away_team_id',
        'home_team__name','away_team__name','tournament_id',
        'home_score','away_score','status',
    )
    for c in qs.iterator(chunk_size=2000):
        canon[c['id']] = c

buckets = defaultdict(list)
exact_pairs = defaultdict(list)
for c in canon.values():
    if c['start_timestamp'] is None:
        continue
    buckets[int(c['start_timestamp'].timestamp() // 300)].append(c)
    exact_pairs[(norm(c['home_team__name']), norm(c['away_team__name']))].append(c)

training = {
    'GROUP_COMPATIBLE_CANDIDATE','GROUP_CROSS_SUPPORTED_CANDIDATE',
    'ORIGINAL_CONSISTENT_CANDIDATE','ORIGINAL_CROSS_SUPPORTED_CANDIDATE',
}
team_votes = defaultdict(lambda: defaultdict(set))
groups = defaultdict(lambda: defaultdict(set))
for link in P10['rows']:
    mid, cid = str(link['external_id']), int(link['canonical_id'])
    if link['p10_category'] not in training or mid in duplicates or cid not in canon:
        continue
    x, c = raw[mid][0][1], canon[cid]
    for side in ('home','away'):
        ext = (x.get(side) or {}).get('id')
        if ext is not None:
            team_votes[str(ext)][c[f'{side}_team_id']].add(mid)
    lid = (x.get('league') or {}).get('id')
    if lid is not None:
        groups[str(lid)][c['tournament_id']].add(mid)

mapped = {ext: next(iter(vote)) for ext, vote in team_votes.items() if len(vote) == 1}
rev = Counter(mapped.values())
mapped = {ext: tid for ext, tid in mapped.items() if rev[tid] == 1}

counts = Counter()
offsets = Counter()
examples = defaultdict(list)
proposals = []

for mid, copies in raw.items():
    if mid in duplicates:
        counts['DUPLICATE_DAY_QUARANTINE'] += 1
        continue
    if mid in existing:
        counts['P10_EXISTING'] += 1
        continue
    day, item = copies[0]
    dt = utc(day, item)
    h, a = item.get('home') or {}, item.get('away') or {}
    if not dt or not h.get('name') or not a.get('name'):
        counts['MISSING_TIME_OR_NAMES'] += 1
        continue

    lid = str((item.get('league') or {}).get('id'))
    family = groups.get(lid, {})
    hid = mapped.get(str(h.get('id')))
    aid = mapped.get(str(a.get('id')))

    # First diagnose the size and *direction* of exact-name day drift.
    exact_offsets = [
        ((c['start_timestamp'] - dt).total_seconds(), c)
        for c in exact_pairs.get((norm(h['name']), norm(a['name'])), ())
        if abs((c['start_timestamp'] - dt).total_seconds()) <= 36 * 3600
    ]
    if exact_offsets:
        sec, c = min(exact_offsets, key=lambda z: (abs(z[0]), z[1]['id']))
        bucket = f'{round(sec / 3600, 1):+g}h'
        offsets[bucket] += 1
        if len(examples['OFFSETS']) < 16 and abs(sec) > 900:
            examples['OFFSETS'].append({
                'external_id':mid,'canonical_id':c['id'],
                'signed_hours':round(sec / 3600, 2),
                'lfa_date':day,'lfa_kickoff':item.get('kickoff'),
                'canonical_kickoff_utc':c['start_timestamp'].isoformat(),
                'home':h['name'],'away':a['name'],
            })

    hits = []
    # Hypotheses are alternatives, NOT an assumed +24h correction.
    for shift in (0, -24, 24):
        assumed = dt + timedelta(hours=shift)
        tick = int(assumed.timestamp() // 300)
        for k in range(tick - 3, tick + 4):
            for c in buckets.get(k, ()):
                sec = abs((c['start_timestamp'] - assumed).total_seconds())
                if sec > 900 or c['id'] in reserved:
                    continue
                if hid is not None and c['home_team_id'] != hid:
                    continue
                if aid is not None and c['away_team_id'] != aid:
                    continue
                hs = sim(h['name'], c['home_team__name'])
                av = sim(a['name'], c['away_team__name'])
                h_alias = token_alias(h['name'], c['home_team__name'])
                a_alias = token_alias(a['name'], c['away_team__name'])
                group = bool(family.get(c['tournament_id']))
                known = int(hid is not None) + int(aid is not None)

                if shift != 0:
                    # Quarantine date-shift proposals even if names are exact.
                    viable = min(hs, av) >= .95 or (known == 2 and min(hs, av) >= .82)
                    method = 'DAY_SHIFT_REVIEW'
                elif min(hs, av) >= .86:
                    viable = True
                    method = 'STRONG_NAMES_TIME'
                elif known == 2 and min(hs, av) >= .45:
                    viable = True
                    method = 'TWO_TEAM_IDS_TIME'
                elif (group or known == 1) and (
                    (hs >= .93 and a_alias and av >= .45) or
                    (av >= .93 and h_alias and hs >= .45)
                ):
                    viable = True
                    method = 'ONE_SIDE_ALIAS_GROUP'
                elif ((hs >= .97 and a_alias and av >= .65) or
                      (av >= .97 and h_alias and hs >= .65)):
                    viable = True
                    method = 'ONE_SIDE_ALIAS_TIME'
                else:
                    viable = False
                    method = 'NO_MATCH'
                if not viable:
                    continue
                if (finished(item) and str(c['status']).lower() == 'finished'
                    and None not in (num(h.get('score')),num(a.get('score')),
                                     c['home_score'],c['away_score'])
                    and (num(h.get('score')),num(a.get('score')))
                        != (c['home_score'],c['away_score'])):
                    counts['FINAL_SCORE_CONFLICT_REVIEW'] += 1
                    continue
                score = hs + av + 0.2 * int(group) + 0.4 * known - sec / 900 * .1
                if shift != 0:
                    score -= 0.8
                hits.append((score, c['id'], method, shift, hs, av, sec, group))

    if not hits:
        counts['NO_RESCUE'] += 1
        continue
    hits.sort(key=lambda v: (-v[0], v[1]))
    top = hits[0]
    runner = hits[1][0] if len(hits) > 1 else None
    margin = top[0] - runner if runner is not None else None
    if margin is not None and margin < .10:
        counts['AMBIGUOUS_MULTIPLE_MATCHES'] += 1
        continue
    result = {
        'external_id':mid,'canonical_id':top[1],
        'method':top[2], 'source_day':day,
        'clock_shift_hypothesis_hours':top[3],
        'home_similarity':round(top[4], 3),
        'away_similarity':round(top[5], 3),
        'delta_seconds_after_shift':round(top[6]),
        'league_group_seed_support':bool(top[7]),
        'team_id_seed_support':int(hid is not None) + int(aid is not None),
        'margin':round(margin, 3) if margin is not None else None,
        'status':'REVIEW_ONLY_NOT_SAFE',
    }
    proposals.append(result)

by_canonical = Counter(x['canonical_id'] for x in proposals)
selected = []
for x in proposals:
    if by_canonical[x['canonical_id']] != 1:
        counts['CANONICAL_COLLISION_QUARANTINE'] += 1
        continue
    selected.append(x)
    counts['NEW_' + x['method']] += 1
    if len(examples[x['method']]) < 12:
        examples[x['method']].append(x)

report = {
    'policy':'OFFLINE_REVIEW_ONLY_NO_SAFE_NO_HTTP_NO_DB_WRITES',
    'source':str(ROOT),
    'p10_existing':479,'cross_date_quarantined':len(duplicates),
    'raw_unique_ids':len(raw),'clean_team_seed_mappings':len(mapped),
    'league_ids_with_group_seeds':len(groups),
    'counts':dict(counts),
    'exact_name_signed_offset_histogram':dict(offsets),
    'new_candidates':selected,
    'examples':dict(examples),
}
out = ROOT / 'lfa_p13_calendar_alias.json'
out.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding='utf-8')
print('LFA P13 — CALENDAR DAY / TEAM ALIAS DIAGNOSTICS | NO HTTP | NO DB WRITES')
print('Distinct LFA IDs:',len(raw),'P10 existing:',len(existing),'cross-date quarantined:',len(duplicates))
print('NEW REVIEW candidates:',len(selected),'P10 + P13:',len(existing)+len(selected))
for k, v in sorted(counts.items()):
    print(f'  {k:40s} {v:5d}')
print('Exact-name signed time offset histogram:', dict(sorted(offsets.items())))
for kind in ('DAY_SHIFT_REVIEW','STRONG_NAMES_TIME','ONE_SIDE_ALIAS_GROUP','ONE_SIDE_ALIAS_TIME'):
    for x in examples.get(kind, [])[:5]:
        print(' EXAMPLE',kind,x['external_id'],x['canonical_id'],'shift_h=',x['clock_shift_hypothesis_hours'], 'names=',x['home_similarity'],x['away_similarity'])
for x in examples.get('OFFSETS',[])[:8]:
    print(' CLOCK-DATE EXAMPLE:',x)
print('REPORT:',out)
print('PRODUCTION SAFE: 0; P10 and duplicate ID quarantine unchanged')
