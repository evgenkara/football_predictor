"""LFA P3: offline, conservative identity extension and UTC calendar audit.
Run: python manage.py shell < scripts/provider_audits/lfa_p3_reconcile.py
Reads P0 JSON + P2 audit; never calls LFA or modifies Django database.
"""
from __future__ import annotations

import json
import math
import re
import unicodedata
from collections import Counter, defaultdict
from datetime import datetime, timedelta, timezone
from difflib import SequenceMatcher
from pathlib import Path

from football.models import Match

UTC = timezone.utc
root_list = sorted(Path('artifacts/provider_audits').glob('lfa_p0_*'), reverse=True)
if not root_list:
    raise SystemExit('Missing LFA P0 receipts')
root = root_list[0]
p2file = root / 'lfa_p2_identity_audit.json'
if not p2file.is_file():
    raise SystemExit(f'Missing P2 audit: {p2file}')
p2 = json.loads(p2file.read_text(encoding='utf-8'))
files = sorted(root.glob('[0-9][0-9]_matches.json'))
if len(files) != 3:
    raise SystemExit(f'Expected exactly 3 P0 daily /matches files, found {[p.name for p in files]}')


def norm(value):
    s = unicodedata.normalize('NFKD', str(value or '').lower())
    return ' '.join(re.findall(r'[a-z0-9]+', ''.join(c for c in s if not unicodedata.combining(c))))


def similar(a, b):
    a, b = norm(a), norm(b)
    return SequenceMatcher(None, a, b).ratio() if a and b else 0.0


def num(value):
    try:
        return int(value) if value is not None and str(value).strip() else None
    except (TypeError, ValueError):
        return None


def parse_date(value):
    try:
        if isinstance(value, (int, float)):
            return datetime.fromtimestamp(value, tz=UTC)
        s = str(value).strip()
        if not s:
            return None
        if s.endswith('Z'):
            s = s[:-1] + '+00:00'
        x = datetime.fromisoformat(s)
        return x.replace(tzinfo=UTC) if x.tzinfo is None else x.astimezone(UTC)
    except (TypeError, ValueError, OverflowError, OSError):
        return None


def iso(row, day):
    clock = str(row.get('kickoff') or '')
    if not re.fullmatch(r'\d{1,2}:\d{2}(?::\d{2})?', clock):
        return None
    return parse_date(f'{day}T{clock}')


def is_finished(m):
    st = m.get('status') or {}
    if not isinstance(st, dict):
        return False
    return str(st.get('status') or '').lower() in ('finished', 'ft', 'ended') or str(st.get('state') or '').lower() == 'postgame'


def conflict(m, c):
    if not is_finished(m):
        return False
    lhs = (num((m.get('home') or {}).get('score')), num((m.get('away') or {}).get('score')))
    rhs = (c['home_score'], c['away_score'])
    return None not in lhs and None not in rhs and lhs != rhs


raw = defaultdict(list)
for fp in files:
    obj = json.loads(fp.read_text(encoding='utf-8'))
    d = obj.get('data') or {}
    assert d.get('timezone') == 'UTC', f'Unexpected timezone in {fp}'
    day = d.get('date')
    datetime.fromisoformat(day)
    for match in d.get('matches') or []:
        if isinstance(match, dict) and match.get('id'):
            raw[str(match['id'])].append((day, match))

# Independent explicit timestamps: historical league schedule, team history and details.
# Treat these as extra LFA evidence, not as an independent provider verification.
evidence = defaultdict(list)
for fp in sorted(root.glob('[0-9][0-9]_*.json')):
    name = fp.stem.split('_', 1)[1]
    if name not in ('league_fixtures', 'team_matches', 'live_match_details'):
        continue
    data = (json.loads(fp.read_text(encoding='utf-8')).get('data') or {})
    if name == 'league_fixtures':
        for week in data.get('weeks') or []:
            for item in (week.get('matches') or []):
                if not isinstance(item, dict) or not item.get('id'):
                    continue
                day, clock = item.get('date'), item.get('kickoff')
                moment = parse_date(f'{day}T{clock}') if day and clock else None
                if moment:
                    evidence[str(item['id'])].append((name, moment))
    elif name == 'team_matches':
        for item in data.get('matches') or []:
            if not isinstance(item, dict) or not item.get('id'):
                continue
            moment = parse_date(item.get('timestamp')) or parse_date(item.get('date'))
            if moment:
                evidence[str(item['id'])].append((name, moment))
    elif data.get('match_id'):
        moment = parse_date(data.get('match_date'))
        if moment:
            evidence[str(data['match_id'])].append((name, moment))

unique = {}
duplicates = {}
for mid, copies in raw.items():
    if len(copies) == 1:
        unique[mid] = (copies[0][1], iso(copies[0][1], copies[0][0]))
        continue
    row_fingerprint = [(
        str((m.get('home') or {}).get('id')),
        str((m.get('away') or {}).get('id')),
        str((m.get('league') or {}).get('id')),
        str(m.get('kickoff')),
    ) for _, m in copies]
    variants = sorted({x.isoformat() for _source, x in evidence.get(mid, [])})
    candidates = [iso(m, day) for day, m in copies]
    matches_evidence = [x for x in candidates if x and any(abs((x - e).total_seconds()) <= 60 for _src, e in evidence.get(mid, []))]
    duplicates[mid] = {
        'calendar_days': [day for day, _ in copies],
        'kickoff': [m.get('kickoff') for _, m in copies],
        'same_identity_and_clock': len(set(row_fingerprint)) == 1,
        'explicit_utc': variants,
        'can_resolve_time': len(set(matches_evidence)) == 1 and bool(matches_evidence),
    }
    if duplicates[mid]['can_resolve_time'] and duplicates[mid]['same_identity_and_clock']:
        unique[mid] = (copies[0][1], matches_evidence[0])

# Time-location check: for each P2 anchor compare explicit UTC if present.
p2_candidates = p2.get('link_candidates') or []
seed = {str(x['external_id']): int(x['canonical_id']) for x in p2_candidates if x.get('external_id') and x.get('canonical_id')}

selected_days = sorted({day for copies in raw.values() for day, _ in copies})
canon = {}
for day in selected_days:
    center = datetime.fromisoformat(day).replace(tzinfo=UTC)
    for c in Match.objects.filter(
        start_timestamp__gte=center - timedelta(days=2),
        start_timestamp__lt=center + timedelta(days=3),
    ).values('id', 'start_timestamp', 'home_team_id', 'away_team_id',
             'home_team__name', 'away_team__name', 'tournament_id',
             'home_score', 'away_score').iterator(chunk_size=2000):
        canon[c['id']] = c

valid_seed = {}
seed_discrepancies = []
for mid, cid in seed.items():
    if mid not in unique or cid not in canon or unique[mid][1] is None:
        continue
    m, when = unique[mid]
    c = canon[cid]
    delta = abs((c['start_timestamp'] - when).total_seconds())
    if delta > 900 or conflict(m, c):
        seed_discrepancies.append({'external_id': mid, 'canonical_id': cid, 'delta_seconds': delta, 'score_conflict': conflict(m, c)})
        continue
    valid_seed[mid] = cid

# External ID mapping from anchors; do not train on proposed P3 links.
team_votes = defaultdict(Counter)
league_votes = defaultdict(Counter)
team_names = defaultdict(Counter)
for mid, cid in valid_seed.items():
    row, _ = unique[mid]
    c = canon[cid]
    for side in ('home', 'away'):
        sid = (row.get(side) or {}).get('id')
        if sid is not None:
            team_votes[str(sid)][c[f'{side}_team_id']] += 1
            team_names[str(sid)][c[f'{side}_team__name']] += 1
    lid = (row.get('league') or {}).get('id')
    if lid is not None:
        league_votes[str(lid)][c['tournament_id']] += 1


def cleanmap(votes, min_votes):
    chosen = {}
    for ext, counts in votes.items():
        cid, n = counts.most_common(1)[0]
        if n >= min_votes and n == sum(counts.values()):
            chosen[ext] = cid
    # Inverse collisions are unsafe even with unanimous single evidence.
    inverse = Counter(chosen.values())
    return {ext: cid for ext, cid in chosen.items() if inverse[cid] == 1}

single_team = cleanmap(team_votes, 1)
strict_team = cleanmap(team_votes, 2)
strict_league = cleanmap(league_votes, 2)

buckets = defaultdict(list)
for c in canon.values():
    buckets[int(c['start_timestamp'].timestamp() // 300)].append(c)


def pool(t, window=900):
    key = int(t.timestamp() // 300)
    return [(c, abs((t - c['start_timestamp']).total_seconds()))
            for b in range(key - 3, key + 4)
            for c in buckets.get(b, [])
            if abs((t - c['start_timestamp']).total_seconds()) <= window]

# Score only using source team IDs, league IDs and time; team name is a fallback.
# Accept conservative extension only if both sides have support and margin.
proposed = {}
reasons = Counter()
conflicts = []
for mid, (m, t) in unique.items():
    if mid in valid_seed:
        continue
    if not t:
        reasons['MISSING_TIME'] += 1
        continue
    home, away = m.get('home') or {}, m.get('away') or {}
    hid, aid = str(home.get('id')), str(away.get('id'))
    lid = str((m.get('league') or {}).get('id'))
    mapped_h, mapped_a = single_team.get(hid), single_team.get(aid)
    mapped_league = strict_league.get(lid)
    ranked = []
    for c, delta in pool(t):
        if mapped_league is not None and c['tournament_id'] != mapped_league:
            continue
        if mapped_h is not None and c['home_team_id'] != mapped_h:
            continue
        if mapped_a is not None and c['away_team_id'] != mapped_a:
            continue
        hsim = similar(home.get('name'), c['home_team__name'])
        asim = similar(away.get('name'), c['away_team__name'])
        mapped = int(mapped_h is not None) + int(mapped_a is not None)
        # Distinguish strong two-team identity from weaker name-only rows.
        if mapped == 2:
            kind = 'TWO_TEAM_IDS'
            allowed = delta <= 600
        elif mapped == 1 and mapped_league is not None:
            kind = 'ONE_TEAM_ID_LEAGUE_NAME'
            missing_sim = asim if mapped_h is not None else hsim
            allowed = missing_sim >= 0.80 and delta <= 600
        elif mapped == 0 and mapped_league is not None:
            kind = 'LEAGUE_TWO_NAMES'
            allowed = min(hsim, asim) >= 0.85 and delta <= 600
        else:
            continue
        if not allowed:
            continue
        quality = mapped * 3 + (mapped_league is not None) * 1.5 + hsim + asim - delta / 900 * .2
        ranked.append((quality, c['id'], delta, hsim, asim, kind))
    ranked.sort(key=lambda x: x[0], reverse=True)
    if not ranked:
        reasons['NO_UNAMBIGUOUS_IDENTITY'] += 1
        continue
    best = ranked[0]
    if len(ranked) > 1 and best[0] - ranked[1][0] < 0.12:
        reasons['LOW_MARGIN'] += 1
        continue
    c = canon[best[1]]
    if conflict(m, c):
        conflicts.append({'external_id': mid, 'canonical_id': c['id'], 'lfa_score': [home.get('score'), away.get('score')], 'canonical_score': [c['home_score'], c['away_score']]})
        reasons['SCORE_CONFLICT'] += 1
        continue
    proposed[mid] = {'external_id': mid, 'canonical_id': c['id'], 'method': best[5], 'time_delta_seconds': best[2], 'home_similarity': round(best[3], 3), 'away_similarity': round(best[4], 3), 'lfa_league_id': lid, 'league_id': c['tournament_id'], 'finished': is_finished(m)}

# Global one-to-one, including existing P2 seeds, then reciprocal uniqueness.
target_counts = Counter(list(valid_seed.values()) + [p['canonical_id'] for p in proposed.values()])
final_extra = [row for row in proposed.values() if target_counts[row['canonical_id']] == 1]
rejected_collisions = len(proposed) - len(final_extra)
by_method = Counter(row['method'] for row in final_extra)

# Balanced review sample for next phase: recent, completed, across leagues.
final_all = [{'external_id': ext, 'canonical_id': cid, 'method': 'P2_SEED', 'lfa_league_id': str((unique[ext][0].get('league') or {}).get('id')), 'finished': is_finished(unique[ext][0]), 'date': unique[ext][1].date().isoformat()} for ext, cid in valid_seed.items()]
final_all += [{**x, 'date': unique[x['external_id']][1].date().isoformat()} for x in final_extra]
review = []
used_leagues = Counter()
for x in sorted((x for x in final_all if x['finished'] and x['date'] >= '2026-10-08'), key=lambda y: (used_leagues[y['lfa_league_id']], y['date']), reverse=False):
    league = x['lfa_league_id']
    if used_leagues[league] >= 2:
        continue
    review.append(x)
    used_leagues[league] += 1
    if len(review) >= 30:
        break

report = {
    'source': str(root),
    'policy': 'read_only_candidates_not_safe_for_import',
    'raw_rows': sum(len(x) for x in raw.values()),
    'unique_ids': len(raw),
    'duplicate_ids': len(duplicates),
    'duplicates': duplicates,
    'duplicates_resolved_by_explicit_lfa_timestamp': sum(x['can_resolve_time'] for x in duplicates.values()),
    'p2_seed_count': len(valid_seed),
    'p2_seed_discrepancies': seed_discrepancies,
    'single_evidence_team_ids': len(single_team),
    'strict_team_ids': len(strict_team),
    'strict_league_ids': len(strict_league),
    'extension_candidates': final_extra,
    'extensions_by_method': dict(by_method),
    'extension_conflicts': conflicts,
    'extension_collision_rejections': rejected_collisions,
    'unresolved_reasons': dict(reasons),
    'total_candidate_matches': len(valid_seed) + len(final_extra),
    'stat_probe_candidates': review,
}
out = root / 'lfa_p3_reconciliation.json'
out.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding='utf-8')
print('LFA P3 / READ ONLY / NO HTTP / NO DATABASE WRITES')
print('RAW rows:', report['raw_rows'], 'unique IDs:', report['unique_ids'])
print('Cross-date duplicate IDs:', len(duplicates), 'with explicit UTC resolution:', report['duplicates_resolved_by_explicit_lfa_timestamp'])
print('P2 seeds:', len(valid_seed), 'discrepancies:', len(seed_discrepancies))
print('Team IDs: one-evidence=', len(single_team), 'strict=', len(strict_team), '| League IDs strict=', len(strict_league))
print('P3 extra candidates:', len(final_extra), '| methods:', dict(by_method))
print('Extra score conflicts:', len(conflicts), '| collisions removed:', rejected_collisions)
print('TOTAL CANDIDATES:', report['total_candidate_matches'], '/', len(raw))
print('STAT PROBE sample (max 30):', len(review))
for item in review[:12]:
    print(' PROBE', item['external_id'], 'canonical=', item['canonical_id'], 'league=', item['lfa_league_id'], 'method=', item['method'])
for item in conflicts[:10]:
    print(' SCORE_REVIEW', item)
print('OUTPUT:', out)
print('REMAIN QUARANTINED: all candidates, especially cross-date IDs; manual/independent P4 verification required')
