"""LFA P10: audit group-aware league mapping; READ ONLY for Django DB, NO HTTP.

Run: python manage.py shell < scripts/provider_audits/lfa_p10_group_resolution.py
Only output: an offline JSON report under artifacts/provider_audits/lfa_p0_*/.

This is not a provider identity importer. No link becomes SAFE or VERIFIED.
"""
import json
from collections import Counter, defaultdict
from pathlib import Path

from football.models import Match

roots = sorted(Path('artifacts/provider_audits').glob('lfa_p0_*'))
if not roots:
    raise SystemExit('Missing P0 audit directory')
root = roots[-1]


def read(name):
    return json.loads((root / name).read_text(encoding='utf-8'))

p2 = read('lfa_p2_identity_audit.json')
p3 = read('lfa_p3_reconciliation.json')
p4 = read('lfa_p4_independent_checks.json')
links = p4.get('links', [])
assert len(links) == 479, f'Unexpected P4 cohort: {len(links)}; audit the input first'

raw = defaultdict(list)
for fp in sorted(root.glob('[0-9][0-9]_matches.json')):
    data = json.loads(fp.read_text(encoding='utf-8')).get('data') or {}
    assert data.get('timezone') == 'UTC', fp
    for m in data.get('matches') or []:
        if isinstance(m, dict) and m.get('id') is not None:
            raw[str(m['id'])].append(m)

duplicate_ids = set((p3.get('duplicates') or {}).keys())
duplicate_ids |= {mid for mid, rows in raw.items() if len(rows) != 1}
assert len(duplicate_ids) == 34, f'Unexpected duplicate cohort: {len(duplicate_ids)}'

cids = {int(x['canonical_id']) for x in links if x.get('canonical_id')}
canon = {
    x['id']: x for x in Match.objects.filter(pk__in=cids).values(
        'id', 'tournament_id', 'tournament__name',
        'home_team__name', 'away_team__name', 'status',
    )
}

links_by_id = {str(x['external_id']): x for x in links}
if len(links_by_id) != len(links):
    raise SystemExit('Duplicate external IDs in P4 links; stop')

# Build league-to-group evidence from P2 anchors only. Exclude anchors with
# non-league P4 problems; do not train on P3 extensions or the target itself.
anchor_votes = defaultdict(set)
for x in p2.get('link_candidates') or []:
    mid = str(x['external_id'])
    cid = int(x['canonical_id'])
    if mid in duplicate_ids or len(raw[mid]) != 1 or cid not in canon:
        continue
    item = links_by_id.get(mid)
    if item is None or any(
        issue != 'LEAGUE_ID_CONFLICT' for issue in item.get('issues', [])
    ):
        continue
    lid = (raw[mid][0].get('league') or {}).get('id')
    tid = canon[cid]['tournament_id']
    if lid is not None and tid is not None:
        anchor_votes[(str(lid), tid)].add(mid)

league_members = defaultdict(set)
for lid, tid in anchor_votes:
    league_members[lid].add(tid)

summary = Counter()
rows_out = []
for link in links:
    mid = str(link['external_id'])
    cid = int(link['canonical_id'])
    issues = list(link.get('issues') or [])
    hard = [x for x in issues if x != 'LEAGUE_ID_CONFLICT']
    record = raw.get(mid) or []
    c = canon.get(cid)
    if mid in duplicate_ids or len(record) != 1 or not c:
        hard.append('AMBIGUOUS_OR_MISSING_IDENTITY')
    if link.get('time_delta_seconds') is None or link['time_delta_seconds'] > 900:
        hard.append('TIME_NOT_CONFIRMED')

    lid = str(((record[0].get('league') or {}).get('id')) if record else '')
    tid = c['tournament_id'] if c else None
    # Independent anchor means another seed match, never self-confirmation.
    supporting = sorted(anchor_votes.get((lid, tid), set()) - {mid})
    team_evidence = link.get('id_evidence') or {}
    teams_cross_supported = all(
        str(team_evidence.get(s, '')).startswith('SUPPORTED_')
        for s in ('home', 'away')
    )

    if hard:
        category = 'REVIEW_HARD'
    elif 'LEAGUE_ID_CONFLICT' in issues:
        category = (
            'GROUP_CROSS_SUPPORTED_CANDIDATE'
            if supporting and teams_cross_supported else
            'GROUP_COMPATIBLE_CANDIDATE'
            if supporting else 'GROUP_UNPROVEN_CANDIDATE'
        )
    elif link['status'] == 'CROSS_SUPPORTED':
        category = 'ORIGINAL_CROSS_SUPPORTED_CANDIDATE'
    else:
        category = 'ORIGINAL_CONSISTENT_CANDIDATE'

    summary[category] += 1
    rows_out.append({
        'external_id': mid,
        'canonical_id': cid,
        'lfa_league_id': lid,
        'canonical_tournament_id': tid,
        'canonical_tournament': c['tournament__name'] if c else None,
        'p4_status': link.get('status'),
        'p4_issues': issues,
        'hard_issues': sorted(set(hard)),
        'other_p2_seeds_same_group': len(supporting),
        'other_p2_seed_examples': supporting[:3],
        'number_of_canonical_groups_for_lfa_league': len(league_members[lid]),
        'two_team_ids_cross_supported': teams_cross_supported,
        'p10_category': category,
        'admitted_for_production': False,
    })

assert len(rows_out) == 479
assert sum(summary.values()) == 479
hard_rows = [x for x in rows_out if x['p10_category'] == 'REVIEW_HARD']
soft_131 = [x for x in rows_out if 'LEAGUE_ID_CONFLICT' in x['p4_issues']]
assert len(soft_131) == 131, f'League conflict cohort changed: {len(soft_131)}'

report = {
    'policy': 'ALL_QUARANTINED_NOT_SAFE_NOT_VERIFIED',
    'method': 'leave_one_match_out_P2_group_membership',
    'source_dir': str(root),
    'input_p4_links': len(links),
    'input_p4_league_conflicts': len(soft_131),
    'groups_with_multiple_canonical_tournaments': sum(
        len(v) > 1 for v in league_members.values()
    ),
    'counts': dict(summary),
    'rows': rows_out,
}
out = root / 'lfa_p10_group_aware.json'
out.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding='utf-8')
print('LFA P10 — GROUP-AWARE IDENTITY / NO HTTP / NO DATABASE WRITES')
print('P4 candidate links:', len(rows_out))
print('P4 league conflicts:', len(soft_131))
print('Multi-group LFA league IDs:', report['groups_with_multiple_canonical_tournaments'])
print('P10 categories:')
for k, v in sorted(summary.items()):
    print(f' {k:38s} {v}')
print('Hard review examples:')
for x in hard_rows[:8]:
    print(' ', x['external_id'], x['hard_issues'])
print('OUTPUT:', out)
print('PRODUCTION SAFE LINKS: 0 (intentionally)')
