"""LFA P8B: league identity conflict and API-Football normalization gate audit.
Run: python manage.py shell < scripts/provider_audits/lfa_p8b_diagnostics.py
NO HTTP / NO DATABASE WRITES.
"""
import json
from collections import Counter, defaultdict
from pathlib import Path

from football.models import Match, RawMatchData, MatchStatistics, ExternalTeamId

roots = sorted(Path('artifacts/provider_audits').glob('lfa_p0_*'))
if not roots:
    raise SystemExit('No LFA audit directory')
root = roots[-1]
p2 = json.loads((root / 'lfa_p2_identity_audit.json').read_text(encoding='utf-8'))
p4 = json.loads((root / 'lfa_p4_independent_checks.json').read_text(encoding='utf-8'))

raw = defaultdict(list)
for fp in sorted(root.glob('[0-9][0-9]_matches.json')):
    data = json.loads(fp.read_text(encoding='utf-8')).get('data') or {}
    for m in data.get('matches') or []:
        if isinstance(m, dict) and m.get('id'):
            raw[str(m['id'])].append(m)

seed = p2.get('link_candidates') or []
links = p4.get('links') or []
issues = p4.get('issues') or []
cids = {int(x['canonical_id']) for x in seed + links if x.get('canonical_id')}
canon = {m['id']: m for m in Match.objects.filter(pk__in=cids).values(
    'id', 'tournament_id', 'tournament__name',
    'home_team_id', 'away_team_id', 'home_team__name', 'away_team__name',
)}

votes = defaultdict(Counter)
anchors = defaultdict(list)
for x in seed:
    mid = str(x.get('external_id') or '')
    cid = int(x.get('canonical_id') or 0)
    if len(raw.get(mid, [])) != 1 or cid not in canon:
        continue
    league = raw[mid][0].get('league') or {}
    lid = str(league.get('id') or '')
    if not lid:
        continue
    target = canon[cid]['tournament_id']
    votes[lid][target] += 1
    anchors[lid].append((mid, cid, target))

league_issues = [x for x in issues if 'LEAGUE_ID_CONFLICT' in (x.get('issues') or [])]
groups = defaultdict(list)
for x in league_issues:
    rr = raw.get(str(x.get('external_id')))
    if rr:
        lid = str((rr[0].get('league') or {}).get('id') or '')
        groups[lid].append(x)

print('=' * 100)
print('LFA P8B — ACTUAL LEAGUE ID CONFLICTS / OFFLINE')
print('P4 issues total:', len(issues))
print('P4 league conflicts:', len(league_issues))
print('Distinct conflicting LFA league IDs:', len(groups))
print('Seed LFA league IDs mapping to >1 canonical tournament:',
      sum(len(v) > 1 for v in votes.values()))
print('=' * 100)

for lid, records in sorted(groups.items(), key=lambda z: (-len(z[1]), z[0]))[:12]:
    exemplar = raw[str(records[0]['external_id'])][0]
    lname = (exemplar.get('league') or {}).get('name')
    print(f'\nLEAGUE external={lid} name={lname!r} conflicts={len(records)}')
    print(' P2 ANCHOR VOTES:')
    for cid, n in votes[lid].most_common(8):
        ct = next((c['tournament__name'] for c in canon.values() if c['tournament_id'] == cid), '?')
        print(f'  canonical tournament={cid} {ct!r} votes={n}')
    if not votes[lid]:
        print('  no usable P2 seed votes')
    for x in records[:2]:
        mid = str(x['external_id'])
        canonical_id = int(x['canonical_id'])
        source = raw[mid][0]
        match = canon.get(canonical_id) or {}
        print('  EXAMPLE', mid, 'canonical match', canonical_id,
              'expected tournament', match.get('tournament_id'), match.get('tournament__name'))
        print('   LFA:', (source.get('home') or {}).get('name'), '-', (source.get('away') or {}).get('name'))
        print('   DB :', match.get('home_team__name'), '-', match.get('away_team__name'))
        print('   independent league evidence:', (x.get('id_evidence') or {}).get('league'))

print('\n' + '=' * 100)
print('API-FOOTBALL: TWO FULL RAW RECORDS WITHOUT NORMALIZATION')
print('=' * 100)

for mid in (1506149, 1506150):
    obj = Match.objects.select_related('home_team', 'away_team').get(pk=mid)
    receipt = RawMatchData.objects.filter(
        match_id=mid, provider='api_football',
        data_type=RawMatchData.DataType.STATISTICS,
    ).first()
    normalized = MatchStatistics.objects.filter(match_id=mid, provider='api_football').exists()
    print(f'\nMATCH {mid}: {obj.home_team.name} - {obj.away_team.name}')
    if not receipt:
        print(' NO RAW STATISTICS')
        continue
    status = receipt.normalization_status
    attempts = receipt.normalization_attempts
    eligibility = (
        status == RawMatchData.NormalizationStatus.PENDING
        or (status == RawMatchData.NormalizationStatus.ERROR and attempts < 3)
    )
    print(' raw_id:', receipt.pk,
          'status:', status, 'attempts:', attempts,
          'normalized_at:', receipt.normalized_at)
    print(' normalization_error:', repr(receipt.normalization_error or '')[:250])
    print(' normalized_row:', normalized, 'eligible_for_global_normalizer:', eligibility)
    source = (receipt.data or {}).get('response') or []
    src_ids = [(str((r.get('team') or {}).get('id')),
                len(r.get('statistics') or [])) for r in source if isinstance(r, dict)]
    tmap = dict(ExternalTeamId.objects.filter(
        provider='api_football', team_id__in=[obj.home_team_id, obj.away_team_id]
    ).values_list('team_id', 'external_id'))
    print(' API source team IDs / statistics:', src_ids)
    print(' canonical home team mapping:', obj.home_team_id, '->', tmap.get(obj.home_team_id))
    print(' canonical away team mapping:', obj.away_team_id, '->', tmap.get(obj.away_team_id))

print('\nREAD ONLY / ZERO HTTP / ZERO DATABASE WRITES')
