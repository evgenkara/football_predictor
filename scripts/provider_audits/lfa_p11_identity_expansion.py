"""LFA P11 — group-aware identity discovery using existing P0/P10 evidence.

Run: python manage.py shell < scripts/provider_audits/lfa_p11_identity_expansion.py
Zero HTTP requests; SELECT queries only, no DB writes. Generates review-only JSON.
Never creates ProviderMatchLink / SAFE or VERIFIED identity.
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
    raise SystemExit('P0 data not found')
ROOT = ROOTS[-1]
P10 = json.loads((ROOT / 'lfa_p10_group_aware.json').read_text(encoding='utf-8'))
P4 = json.loads((ROOT / 'lfa_p4_independent_checks.json').read_text(encoding='utf-8'))
assert len(P10['rows']) == 479 and len(P4['links']) == 479, 'Input cohort changed: stop'

# Calendar date is not guaranteed to equal match date around midnight.
# Cross-date IDs stay out of the resolver until absolute UTC is established.
raw = defaultdict(list)
dates = set()
for path in sorted(ROOT.glob('[0-9][0-9]_matches.json')):
    d = json.loads(path.read_text(encoding='utf-8')).get('data') or {}
    assert d.get('timezone') == 'UTC', path
    day = str(d['date'])
    datetime.fromisoformat(day)
    dates.add(day)
    for row in d.get('matches') or []:
        if isinstance(row, dict) and row.get('id'):
            raw[str(row['id'])].append((day, row))
assert len(raw) == 1723, f'Unexpected LFA IDs: {len(raw)}'
duplicates = {mid for mid, copies in raw.items() if len(copies) != 1}
assert len(duplicates) == 34, f'Cross-date IDs changed: {len(duplicates)}'


def norm(s):
    s = unicodedata.normalize('NFKD', str(s or '').lower())
    s = ''.join(x for x in s if not unicodedata.combining(x))
    return ' '.join(re.findall(r'[a-z0-9]+', s))


def similarity(a, b):
    a, b = norm(a), norm(b)
    return SequenceMatcher(None, a, b).ratio() if a and b else 0.0


def numeric(v):
    try:
        return int(v) if v is not None and str(v).strip() else None
    except (TypeError, ValueError):
        return None


def kickoff(day, row):
    clock = str(row.get('kickoff') or '')
    if not re.fullmatch(r'\d{1,2}:\d{2}(?::\d{2})?', clock):
        return None
    try:
        return datetime.fromisoformat(f'{day}T{clock}').replace(tzinfo=timezone.utc)
    except ValueError:
        return None


def is_finished_lfa(m):
    status = m.get('status') or {}
    if not isinstance(status, dict):
        return False
    return str(status.get('state', '')).lower() == 'postgame' or str(status.get('status', '')).lower() in {'finished', 'ft', 'ended'}


canon = {}
for day in sorted(dates):
    center = datetime.fromisoformat(day).replace(tzinfo=timezone.utc)
    qs = Match.objects.filter(
        start_timestamp__gte=center - timedelta(days=1),
        start_timestamp__lt=center + timedelta(days=2),
    ).values(
        'id', 'start_timestamp', 'home_team_id', 'away_team_id',
        'home_team__name', 'away_team__name', 'tournament_id',
        'tournament__name', 'home_score', 'away_score', 'status',
    )
    for c in qs.iterator(chunk_size=2000):
        canon[c['id']] = c

buckets = defaultdict(list)
for c in canon.values():
    t = c['start_timestamp']
    if t is not None:
        buckets[int(t.timestamp() // 300)].append(c)

p10_rows = {str(x['external_id']): x for x in P10['rows']}
reserved_canon = {int(x['canonical_id']) for x in P10['rows']}
assert len(p10_rows) == 479 and len(reserved_canon) == 479

# Derive one-to-one team evidence from known P10 candidates, NEVER the
# match being discovered. Do not treat inferred mappings as verified identity.
team_votes = defaultdict(lambda: defaultdict(set))
league_groups = defaultdict(lambda: defaultdict(set))
train_categories = {
    'GROUP_COMPATIBLE_CANDIDATE',
    'GROUP_CROSS_SUPPORTED_CANDIDATE',
    'ORIGINAL_CONSISTENT_CANDIDATE',
    'ORIGINAL_CROSS_SUPPORTED_CANDIDATE',
}
for entry in P10['rows']:
    if entry['p10_category'] not in train_categories:
        continue
    mid = str(entry['external_id'])
    cid = int(entry['canonical_id'])
    if mid in duplicates or cid not in canon:
        continue
    day, lfa = raw[mid][0]
    c = canon[cid]
    if kickoff(day, lfa) is None:
        continue
    for side in ('home', 'away'):
        ext_team = (lfa.get(side) or {}).get('id')
        own_team = c[f'{side}_team_id']
        if ext_team is not None and own_team is not None:
            team_votes[str(ext_team)][own_team].add(mid)
    lid = (lfa.get('league') or {}).get('id')
    tid = c['tournament_id']
    if lid is not None and tid is not None:
        league_groups[str(lid)][tid].add(mid)

clean_teams = {}
for ext, votes in team_votes.items():
    if len(votes) == 1:
        team, mids = next(iter(votes.items()))
        clean_teams[ext] = (team, len(mids))
reverse = defaultdict(set)
for ext, (team, count) in clean_teams.items():
    reverse[team].add(ext)
clean_teams = {ext: v for ext, v in clean_teams.items() if len(reverse[v[0]]) == 1}

outcomes = Counter()
proposals = []
reviews = []
for mid, copies in raw.items():
    if mid in duplicates:
        outcomes['CROSS_DATE_QUARANTINE'] += 1
        continue
    if mid in p10_rows:
        outcomes['EXISTING_P10'] += 1
        continue
    day, item = copies[0]
    dt = kickoff(day, item)
    home = item.get('home') or {}
    away = item.get('away') or {}
    league = item.get('league') or {}
    if not dt or not home.get('name') or not away.get('name'):
        outcomes['MISSING_IDENTITY_OR_KICKOFF'] += 1
        continue

    h_id = str(home.get('id'))
    a_id = str(away.get('id'))
    hmap, amap = clean_teams.get(h_id), clean_teams.get(a_id)
    lid = str(league.get('id'))
    known_groups = league_groups.get(lid, {})
    tick = int(dt.timestamp() // 300)
    ranking = []
    time_candidates = 0
    for t in range(tick - 3, tick + 4):
        for c in buckets.get(t, ()):
            delta = abs((c['start_timestamp'] - dt).total_seconds())
            if delta > 900:
                continue
            time_candidates += 1
            if c['id'] in reserved_canon:
                continue
            if hmap and c['home_team_id'] != hmap[0]:
                continue
            if amap and c['away_team_id'] != amap[0]:
                continue
            hs = similarity(home.get('name'), c['home_team__name'])
            ass = similarity(away.get('name'), c['away_team__name'])
            members = bool(known_groups.get(c['tournament_id']))
            n_ids = int(bool(hmap)) + int(bool(amap))
            if n_ids == 2:
                # An inferred 1-vote mapping is weak; support with names.
                method = 'TWO_TEAM_ID_GRAPH'
                admissible = min(hs, ass) >= .48 and (members or min(hs, ass) >= .78)
            elif n_ids == 1:
                mapped = hmap if hmap else amap
                missing_sim = ass if hmap else hs
                method = 'ONE_TEAM_ID_GROUP_NAME'
                admissible = mapped[1] >= 2 and members and missing_sim >= .88 and delta <= 600
            else:
                method = 'GROUP_NAME_MATCH'
                admissible = members and min(hs, ass) >= .91 and delta <= 600
            if not admissible:
                continue
            if (is_finished_lfa(item) and str(c['status']).lower() == 'finished'
                and None not in (numeric(home.get('score')), numeric(away.get('score')),
                                 c['home_score'], c['away_score'])
                and (numeric(home.get('score')), numeric(away.get('score')))
                    != (c['home_score'], c['away_score'])):
                reviews.append({'external_id': mid, 'canonical_id': c['id'],
                                'issue': 'BOTH_FINAL_SCORE_CONFLICT'})
                continue
            quality = (n_ids * 2.5 + (1.2 if members else 0)
                       + hs + ass - delta / 900 * .20)
            ranking.append((quality, c['id'], method, hs, ass, delta, members))
    if not ranking:
        outcomes['NO_TIME_CANDIDATE' if time_candidates == 0 else 'NO_STRONG_IDENTITY'] += 1
        continue
    ranking.sort(key=lambda x: (-x[0], x[1]))
    best = ranking[0]
    margin = best[0] - ranking[1][0] if len(ranking) > 1 else None
    if margin is not None and margin < .16:
        outcomes['AMBIGUOUS_MARGIN'] += 1
        continue
    proposals.append({
        'external_id': mid,
        'canonical_id': best[1],
        'method': best[2],
        'home_name_similarity': round(best[3], 3),
        'away_name_similarity': round(best[4], 3),
        'kickoff_delta_seconds': best[5],
        'known_group_support': best[6],
        'home_team_id_evidence_matches': hmap[1] if hmap else 0,
        'away_team_id_evidence_matches': amap[1] if amap else 0,
        'margin': round(margin, 3) if margin is not None else None,
        'league_id': lid,
        'category': 'REVIEW_CANDIDATE_NOT_SAFE',
    })

# Reciprocal uniqueness: one canonical fixture ↔ one LFA fixture.
by_canon = defaultdict(list)
for x in proposals:
    by_canon[x['canonical_id']].append(x)
accepted = []
for x in proposals:
    if len(by_canon[x['canonical_id']]) != 1:
        outcomes['CANONICAL_COLLISION_REVIEW'] += 1
        continue
    accepted.append(x)
    outcomes['NEW_' + x['method']] += 1

report = {
    'policy': 'REVIEW_ONLY_NO_SAFE_NO_DB_WRITES',
    'source': str(ROOT),
    'total_distinct_lfa_ids': len(raw),
    'training_p10_candidates': sum(x['p10_category'] in train_categories for x in P10['rows']),
    'clean_team_id_mappings': len(clean_teams),
    'lfa_leagues_with_training_groups': len(league_groups),
    'old_p10_candidates': 479,
    'new_review_candidates': len(accepted),
    'combined_review_candidates': 479 + len(accepted),
    'outcomes': dict(outcomes),
    'score_conflict_examples': reviews[:25],
    'new_candidates': accepted,
}
output = ROOT / 'lfa_p11_identity_expansion.json'
output.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding='utf-8')
print('=' * 90)
print('LFA P11 — GROUP-AWARE IDENTITY EXPANSION / READ ONLY / NO HTTP')
print('Distinct LFA IDs:', len(raw), '| cross-date quarantined:', len(duplicates))
print('Training P10 candidates:', report['training_p10_candidates'])
print('Clean team mappings:', len(clean_teams))
print('League families with group evidence:', len(league_groups))
print('P10 existing:', 479, '| P11 additional:', len(accepted),
      '| combined:', 479 + len(accepted))
print('P11 outcomes:')
for name, count in sorted(outcomes.items()):
    print(f'  {name:36s} {count}')
print('Score conflict candidates:', len(reviews))
for x in accepted[:12]:
    print('  NEW', x['external_id'], 'canonical=', x['canonical_id'],
          x['method'], 'group=', x['known_group_support'])
print('REPORT:', output)
print('PRODUCTION SAFE: 0 / NO HTTP / NO DATABASE WRITES')
