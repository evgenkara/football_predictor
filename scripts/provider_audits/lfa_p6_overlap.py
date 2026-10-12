"""LFA P6: OFFLINE quality vs existing API-Football normalized statistics.

Use from the Magicscore project root:
  python manage.py shell < scripts/provider_audits/lfa_p6_overlap.py

No network calls; no database writes. Saves a local forensic JSON report.
"""
from __future__ import annotations

import json
import math
from collections import Counter, defaultdict
from datetime import datetime, timezone
from pathlib import Path
from statistics import mean

from football.models import MatchStatistics, RawMatchData

roots = sorted(Path('artifacts/provider_audits').glob('lfa_p0_*'), reverse=True)
if not roots:
    raise SystemExit('LFA P0 directory not found')
root = roots[0]
p4 = json.loads((root / 'lfa_p4_independent_checks.json').read_text(encoding='utf-8'))
p5 = json.loads((root / 'lfa_p5_stat_quality.json').read_text(encoding='utf-8'))
links = {str(row['external_id']): row for row in p4['links']}
sample = p5.get('matches') or []
if not sample:
    raise SystemExit('LFA P5 sample is empty')

FIELDS = {
    'shots': 'shots',
    'shots_on_target': 'shots_on_goal',
    'corners': 'corners',
    'possession': 'possession',
    'expected_goals': 'xg',
}
CORE = ('shots', 'shots_on_target', 'corners', 'possession')
API_FIELDS = [f'{side}_{suffix}' for suffix in FIELDS.values() for side in ('home', 'away')]


def numeric(value):
    if value is None or isinstance(value, bool):
        return None
    if isinstance(value, str):
        value = value.strip().replace('%', '').replace(',', '.')
        if not value or value == '-':
            return None
    try:
        result = float(value)
        if math.isfinite(result) and result >= 0:
            return result
    except (TypeError, ValueError):
        pass
    return None


def parse_lfa(mid):
    path = root / 'p5_details' / (mid + '.json')
    if not path.is_file():
        return None
    obj = json.loads(path.read_text(encoding='utf-8'))
    response = obj.get('response') or obj
    data = response.get('data') or {}
    if not isinstance(data, dict):
        return None
    if data.get('match_id') not in (None, mid):
        raise SystemExit('Response match ID mismatch: ' + mid)
    pairs = {}
    for row in data.get('stats') or []:
        if not isinstance(row, dict):
            continue
        name = str(row.get('type') or '').lower().strip()
        home, away = numeric(row.get('home')), numeric(row.get('away'))
        if name in FIELDS and home is not None and away is not None:
            pairs.setdefault(name, (home, away))
    return pairs


def api_pairs(row):
    pairs = {}
    if not row:
        return pairs
    for lfa_name, suffix in FIELDS.items():
        a, b = numeric(row.get('home_' + suffix)), numeric(row.get('away_' + suffix))
        if a is not None and b is not None:
            pairs[lfa_name] = (a, b)
    return pairs


ids = sorted({int(x['canonical_id']) for x in sample})
api = {}
for row in (MatchStatistics.objects.filter(match_id__in=ids, provider='api_football')
            .order_by('match_id', '-pk').values('match_id', *API_FIELDS)):
    api.setdefault(row['match_id'], row)

raw_stat_ids = set(RawMatchData.objects.filter(
    match_id__in=ids,
    provider='api_football',
    data_type=RawMatchData.DataType.STATISTICS,
).values_list('match_id', flat=True))

coverage = Counter()
field_diffs = defaultdict(list)
examples = []
all_rows = []

for item in sample:
    mid = str(item['external_id'])
    cid = int(item['canonical_id'])
    identity = links.get(mid)
    if not identity or int(identity['canonical_id']) != cid:
        raise SystemExit(f'P4/P5 identity mismatch for {mid} / {cid}')
    lfa = parse_lfa(mid)
    if lfa is None:
        raise SystemExit('Missing P5 cached detail: ' + mid)
    existing = api_pairs(api.get(cid))
    lfa_core = all(x in lfa for x in CORE)
    api_core = all(x in existing for x in CORE)
    lfa_xg = 'expected_goals' in lfa
    api_xg = 'expected_goals' in existing
    coverage['sample'] += 1
    coverage['identity_' + identity['status']] += 1
    coverage['lfa_core_four'] += int(lfa_core)
    coverage['api_core_four'] += int(api_core)
    coverage['both_core_four'] += int(lfa_core and api_core)
    coverage['lfa_core_only'] += int(lfa_core and not api_core)
    coverage['api_core_only'] += int(api_core and not lfa_core)
    coverage['neither_core_four'] += int(not lfa_core and not api_core)
    coverage['lfa_xg'] += int(lfa_xg)
    coverage['api_xg'] += int(api_xg)
    coverage['lfa_xg_only'] += int(lfa_xg and not api_xg)
    coverage['api_xg_only'] += int(api_xg and not lfa_xg)
    coverage['api_normalized_row'] += int(cid in api)
    coverage['api_raw_stat_row'] += int(cid in raw_stat_ids)
    diffs = {}
    for field in FIELDS:
        if field in lfa and field in existing:
            lh, la = lfa[field]
            ah, aa = existing[field]
            delta_h, delta_a = abs(lh - ah), abs(la - aa)
            field_diffs[field].extend((delta_h, delta_a))
            diffs[field] = {
                'lfa': [lh, la], 'api_football': [ah, aa],
                'delta': [round(delta_h, 3), round(delta_a, 3)]
            }
    line = {
        'lfa_id': mid, 'canonical_match_id': cid,
        'identity_status': identity['status'],
        'lfa_core_four': lfa_core, 'api_core_four': api_core,
        'lfa_pair_count': len(lfa), 'api_pair_count': len(existing),
        'api_normalized_row': cid in api,
        'api_raw_stat_row': cid in raw_stat_ids,
        'lfa_xg': lfa_xg, 'api_xg': api_xg,
        'common_field_differences': diffs,
    }
    all_rows.append(line)
    if (lfa_core and not api_core) or (lfa_xg and not api_xg):
        examples.append(line)

issues = Counter()
for item in p4.get('issues') or []:
    issues.update(item.get('issues') or [])

print('=' * 98)
print('LFA P6 — ACTUAL CORE / xG OVERLAP VS API-FOOTBALL (OFFLINE)')
print('Sample:', len(sample), '| LFA credits spent: 0 | DB writes: 0')
print('=' * 98)
for key, label in (
    ('identity_CROSS_SUPPORTED', 'Identity cross-supported'),
    ('identity_CONSISTENT_UNPROVEN', 'Identity consistent but unproven'),
    ('lfa_core_four', 'LFA four core pairs'),
    ('api_core_four', 'API-Football four core pairs (normalized)'),
    ('both_core_four', 'Both four core pairs'),
    ('lfa_core_only', 'LFA four / API missing at least one'),
    ('api_core_only', 'API four / LFA missing at least one'),
    ('neither_core_four', 'Neither four core pairs'),
    ('lfa_xg', 'LFA xG pair'),
    ('api_xg', 'API-Football xG pair (normalized)'),
    ('lfa_xg_only', 'LFA xG / API xG missing'),
    ('api_xg_only', 'API xG / LFA xG missing'),
    ('api_normalized_row', 'API normalized record present'),
    ('api_raw_stat_row', 'API raw statistics record present'),
):
    print(f'{label:49} {coverage[key]:3d} / {len(sample)}')

print('\nPAIRED VALUE COMPARISON (only where both providers have the field)')
for field, differences in field_diffs.items():
    if differences:
        large_threshold = {'shots': 3, 'shots_on_target': 2,
                           'corners': 2, 'possession': 5, 'expected_goals': .5}[field]
        large = sum(x >= large_threshold for x in differences)
        print(f'{field:19} values={len(differences):3d} '
              f'exact={sum(x == 0 for x in differences):3d} '
              f'MAE={mean(differences):.3f} large={large}')

print('\nP4 ISSUES BY TYPE')
for key, value in issues.most_common():
    print(f'{key:35} {value}')
print('\nPOTENTIAL INCREMENTAL EXAMPLES (not yet production verified)')
for e in examples[:15]:
    print(e['canonical_match_id'], e['lfa_id'], 'identity=', e['identity_status'],
          'LFA-core=', e['lfa_core_four'], 'API-core=', e['api_core_four'],
          'LFA-xG=', e['lfa_xg'], 'API-xG=', e['api_xg'],
          'API-raw=', e['api_raw_stat_row'])

output = {
    'purpose': 'exploratory_retrospective_coverage_not_production_admitted',
    'created_at_utc': datetime.now(timezone.utc).isoformat(),
    'sample_size': len(sample), 'counts': dict(coverage),
    'p4_issue_types': dict(issues),
    'field_comparison': {
        field: {
            'compared_side_values': len(xs), 'exact': sum(v == 0 for v in xs),
            'mae': mean(xs),
        } for field, xs in field_diffs.items() if xs
    },
    'rows': all_rows,
}
path = root / 'lfa_p6_vs_api_football.json'
path.write_text(json.dumps(output, ensure_ascii=False, indent=2), encoding='utf-8')
print('\nREPORT:', path)
print('NO HTTP / NO DB WRITES / NO CLAIM OF RETROSPECTIVE PREMATCH AVAILABILITY')
