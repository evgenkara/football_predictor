"""LFA P12: why 1200 unmatched identities did not expand in P11.

Run: python manage.py shell < scripts/provider_audits/lfa_p12_identity_gap.py
Reads the existing LFA P0/P10/P11 files and canonical Match table.
No HTTP, no ORM writes, no SAFE promotions. Writes an offline JSON report.
"""
import json
import re
import unicodedata
from collections import Counter, defaultdict
from datetime import datetime, timedelta, timezone
from difflib import SequenceMatcher
from pathlib import Path

from football.models import Match

roots = sorted(Path('artifacts/provider_audits').glob('lfa_p0_*'))
if not roots:
    raise SystemExit('Missing LFA P0 folder')
root = roots[-1]
p10 = json.loads((root / 'lfa_p10_group_aware.json').read_text(encoding='utf-8'))
p11 = json.loads((root / 'lfa_p11_identity_expansion.json').read_text(encoding='utf-8'))
assert p11.get('new_review_candidates') == 0, 'P11 cohort changed; audit before reuse'

raw = defaultdict(list)
dates = set()
for p in sorted(root.glob('[0-9][0-9]_matches.json')):
    data = json.loads(p.read_text(encoding='utf-8')).get('data') or {}
    if data.get('timezone') != 'UTC':
        raise SystemExit(f'Unexpected timezone: {p.name}')
    date = str(data['date'])
    dates.add(date)
    for item in data.get('matches') or []:
        if isinstance(item, dict) and item.get('id'):
            raw[str(item['id'])].append((date, item))
existing = {str(row['external_id']) for row in p10['rows']}
duplicates = {mid for mid, rows in raw.items() if len(rows) != 1}
assert (len(raw), len(existing), len(duplicates)) == (1723, 479, 34), 'Unexpected source population'


def norm(value):
    s = unicodedata.normalize('NFKD', str(value or '').lower())
    s = ''.join(c for c in s if not unicodedata.combining(c))
    return ' '.join(re.findall(r'[a-z0-9]+', s))


def sim(a, b):
    a, b = norm(a), norm(b)
    return SequenceMatcher(None, a, b).ratio() if a and b else 0.0


def kickoff(day, item):
    clock = str(item.get('kickoff') or '')
    if not re.fullmatch(r'\d{1,2}:\d{2}(?::\d{2})?', clock):
        return None
    try:
        return datetime.fromisoformat(day + 'T' + clock).replace(tzinfo=timezone.utc)
    except ValueError:
        return None

# Discover whether P10 team IDs are actually reused by UNMATCHED fixtures.
team_votes = defaultdict(lambda: defaultdict(set))
group_votes = defaultdict(lambda: defaultdict(set))
canonical = {}
for day in sorted(dates):
    t = datetime.fromisoformat(day).replace(tzinfo=timezone.utc)
    q = Match.objects.filter(
        start_timestamp__gte=t - timedelta(days=1),
        start_timestamp__lt=t + timedelta(days=2),
    ).values('id', 'start_timestamp', 'home_team_id', 'away_team_id',
             'home_team__name', 'away_team__name', 'tournament_id',
             'tournament__name')
    for row in q.iterator(chunk_size=2000):
        canonical[row['id']] = row
for entry in p10['rows']:
    if entry.get('p10_category') not in (
        'GROUP_COMPATIBLE_CANDIDATE', 'GROUP_CROSS_SUPPORTED_CANDIDATE',
        'ORIGINAL_CONSISTENT_CANDIDATE', 'ORIGINAL_CROSS_SUPPORTED_CANDIDATE',
    ):
        continue
    mid, cid = str(entry['external_id']), int(entry['canonical_id'])
    if mid in duplicates or cid not in canonical:
        continue
    item = raw[mid][0][1]
    match = canonical[cid]
    for side in ('home', 'away'):
        ext = (item.get(side) or {}).get('id')
        team = match[f'{side}_team_id']
        if ext is not None and team is not None:
            team_votes[str(ext)][team].add(mid)
    lid = (item.get('league') or {}).get('id')
    if lid is not None:
        group_votes[str(lid)][match['tournament_id']].add(mid)
unique_teams = {}
for ext, votes in team_votes.items():
    if len(votes) == 1:
        unique_teams[ext] = next(iter(votes))
reverse = defaultdict(set)
for ext, team in unique_teams.items():
    reverse[team].add(ext)
unique_teams = {ext: team for ext, team in unique_teams.items()
                if len(reverse[team]) == 1}

buckets = defaultdict(list)
exact_pairs = defaultdict(list)
for row in canonical.values():
    dt = row['start_timestamp']
    if dt is None:
        continue
    buckets[int(dt.timestamp() // 300)].append(row)
    pair = (norm(row['home_team__name']), norm(row['away_team__name']))
    exact_pairs[pair].append(row)

counts = Counter()
examples = defaultdict(list)
unmatched_leagues = Counter()
for mid, rows in raw.items():
    if mid in duplicates or mid in existing:
        continue
    day, item = rows[0]
    dt = kickoff(day, item)
    home, away = item.get('home') or {}, item.get('away') or {}
    if dt is None or not home.get('name') or not away.get('name'):
        counts['MISSING_TIME_OR_NAMES'] += 1
        continue
    lid = str((item.get('league') or {}).get('id'))
    lname = str((item.get('league') or {}).get('name') or lid)
    unmatched_leagues[lname] += 1
    hm = str(home.get('id')) in unique_teams
    am = str(away.get('id')) in unique_teams
    counts[f'REUSABLE_TEAM_IDS_{int(hm) + int(am)}'] += 1
    counts['KNOWN_LEAGUE_FAMILY' if lid in group_votes else 'UNKNOWN_LEAGUE_FAMILY'] += 1

    tick = int(dt.timestamp() // 300)
    options = []
    for t in range(tick - 3, tick + 4):
        for c in buckets.get(t, ()):
            delta = abs((c['start_timestamp'] - dt).total_seconds())
            if delta <= 900:
                hs = sim(home['name'], c['home_team__name'])
                av = sim(away['name'], c['away_team__name'])
                options.append((min(hs, av), (hs + av) / 2, -delta, c, hs, av))
    if not options:
        reason = 'NO_CANONICAL_KICKOFF_15M'
    else:
        best = max(options, key=lambda x: (x[0], x[1], x[2]))
        h, a, c = best[4], best[5], best[3]
        counts['BEST_BOTH_NAMES_GE_086' if min(h, a) >= .86 else 'BEST_BOTH_NAMES_LT_086'] += 1
        if min(h, a) >= .86:
            reason = 'STRONG_NAMES_BUT_REJECTED'
        elif max(h, a) >= .86:
            reason = 'ONE_TEAM_NAME_MATCH'
        else:
            reason = 'NEITHER_TEAM_NAME_MATCH'
        known_group = c['tournament_id'] in group_votes.get(lid, {})
        counts['BEST_CANDIDATE_KNOWN_GROUP' if known_group else 'BEST_CANDIDATE_OTHER_GROUP'] += 1
    counts[reason] += 1
    if len(examples[reason]) < 12:
        example = {'lfa_id': mid, 'source_date': day, 'kickoff': item['kickoff'],
                   'league': lname, 'home': home['name'], 'away': away['name'],
                   'reused_home_id': hm, 'reused_away_id': am}
        if options:
            example.update({'best_canonical': c['id'],
                            'best_home': c['home_team__name'], 'best_away': c['away_team__name'],
                            'home_similarity': round(h, 3), 'away_similarity': round(a, 3),
                            'kickoff_delta_minutes': round(-best[2] / 60, 1)})
        examples[reason].append(example)

    # A same-name match displaced by >15 minutes indicates a clock/date issue.
    pair = (norm(home['name']), norm(away['name']))
    offsets = sorted((abs((c['start_timestamp'] - dt).total_seconds()), c['id'])
                     for c in exact_pairs.get(pair, ()) if c['start_timestamp'] is not None)
    if offsets:
        closest_seconds, other_id = offsets[0]
        if 900 < closest_seconds <= 36 * 3600:
            counts['EXACT_NAME_PAIR_OUTSIDE_15M_WITHIN_36H'] += 1
            if len(examples['EXACT_NAME_PAIR_OUTSIDE_15M_WITHIN_36H']) < 15:
                examples['EXACT_NAME_PAIR_OUTSIDE_15M_WITHIN_36H'].append({
                    'lfa_id': mid, 'canonical_id': other_id,
                    'time_offset_hours': round(closest_seconds / 3600, 2),
                    'home': home['name'], 'away': away['name'],
                })

report = {'policy': 'READ_ONLY_DIAGNOSIS_NO_HTTP_NO_SAFE', 'source': str(root),
          'unmatched_population_expected': 1210, 'counts': dict(counts),
          'top_unmatched_lfa_leagues': unmatched_leagues.most_common(25),
          'examples': dict(examples)}
assert counts['MISSING_TIME_OR_NAMES'] + counts['NO_CANONICAL_KICKOFF_15M'] + counts['STRONG_NAMES_BUT_REJECTED'] + counts['ONE_TEAM_NAME_MATCH'] + counts['NEITHER_TEAM_NAME_MATCH'] == 1210, 'Population not accounted for'
out = root / 'lfa_p12_identity_gap_diagnostics.json'
out.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding='utf-8')
print('LFA P12 — UNRESOLVED REASON AUDIT / NO HTTP / NO DB WRITES')
print('Existing 479, cross-date 34, remaining examined 1210')
for key, val in sorted(counts.items()):
    print(f'{key:47s} {val:5d}')
print('TOP UNRESOLVED LEAGUES:', unmatched_leagues.most_common(12))
for reason, sample in examples.items():
    print('\nEXAMPLES:', reason)
    for x in sample[:5]:
        print(' ', x)
print('REPORT:', out)
