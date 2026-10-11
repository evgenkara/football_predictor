#!/usr/bin/env python3
"""LFA P19 — independent, balanced, frozen paired-provider shadow cohort.

Django configured, from Magicscore project root:
  python manage.py shell -c "import runpy; runpy.run_path('scripts/provider_audits/lfa_p19_paired_cohort_plan.py', run_name='__main__')"

No provider network, no ORM writes. Creates one immutable plan JSON under LFA audit artifacts.
No SAFE links. No API credential access. The plan is intentionally independent of
P15 diagnostic (API-Football empty) sample and includes API-complete controls.

IMPORTANT: this file ONLY plans. It is not an HTTP collector. Follow-on collector
must fetch both providers in the same time window and enforce both provider quotas.
"""
from __future__ import annotations

import hashlib
import json
import os
import sys
from collections import Counter, defaultdict
from datetime import datetime, timezone
from pathlib import Path

MAX_N = 48
MIN_AGE_H = 18.0
MAX_AGE_H = 72.0
LEAGUE_CAP = 3
SOURCE_BUCKET_TARGET = {
    'P10_ORIGINAL': 14,
    'P10_GROUP': 8,
    'P13_STRONG': 12,
    'P13_ALIAS': 12,
    'P13_SHIFT': 2,
}
CORE = ('shots', 'shots_on_target', 'corners', 'possession')
BUCKETS = ('P10_ORIGINAL', 'P10_GROUP', 'P13_STRONG', 'P13_ALIAS', 'P13_SHIFT')


def read(path: Path):
    return json.loads(path.read_text(encoding='utf-8'))


def sha(obj):
    return hashlib.sha256(json.dumps(obj, ensure_ascii=False, sort_keys=True,
                    separators=(',', ':')).encode('utf-8')).hexdigest()


def hash_order(item):
    # Stable random-like ordering; never use API completeness as a priority.
    return sha('LFA_P19_INDEPENDENT_PAIRED_20261010|' + str(item['external_id']))


def stratum(x):
    return 'API_CORE' if x['api_raw_core'] else 'API_GAP'


def spread_select(rows, max_n=MAX_N, max_per_league=LEAGUE_CAP, quotas=None):
    """Deterministic round robin, opposite API coverage strata; never force a full quota."""
    quotas = dict(quotas or SOURCE_BUCKET_TARGET)
    remaining = sorted(rows, key=hash_order)
    chosen, used = [], set()
    leag_count, group_count, coverage_count = Counter(), Counter(), Counter()

    def accept(x, bound_group=True):
        if x['external_id'] in used or len(chosen) >= max_n:
            return False
        bucket, league = x['research_bucket'], x['league_key']
        if leag_count[league] >= max_per_league:
            return False
        if bound_group and group_count[bucket] >= quotas.get(bucket, 0):
            return False
        chosen.append(x)
        used.add(x['external_id'])
        leag_count[league] += 1
        group_count[bucket] += 1
        coverage_count[stratum(x)] += 1
        return True

    # Interleave API-GAP and API-CORE, and research identity methods.
    # Coverage is a stratification variable; it is not proof of provider quality.
    for coverage in ('API_CORE', 'API_GAP'):
        for bucket in BUCKETS:
            pool = [x for x in remaining if x['research_bucket'] == bucket
                    and stratum(x) == coverage]
            for x in pool:
                if group_count[bucket] >= quotas[bucket] // 2:
                    break
                accept(x)

    # Top up undersampled buckets, alternating coverage where possible.
    for bucket in BUCKETS:
        for coverage in ('API_GAP', 'API_CORE'):
            for x in remaining:
                if len(chosen) >= max_n or group_count[bucket] >= quotas[bucket]:
                    break
                if x['research_bucket'] == bucket and stratum(x) == coverage:
                    accept(x)

    # Fill unused slots without overriding diversity cap.
    for coverage in ('API_CORE', 'API_GAP'):
        for x in remaining:
            if len(chosen) >= max_n:
                break
            if stratum(x) == coverage:
                accept(x, bound_group=False)

    return chosen


def safe_create(path, payload):
    if path.exists():
        existing = read(path)
        if sha(existing.get('targets')) != existing.get('cohort_sha256'):
            raise SystemExit('Existing frozen P19 manifest checksum INVALID; stop')
        print('EXISTING frozen cohort reused:', path)
        return existing
    path.parent.mkdir(parents=True, exist_ok=True)
    fd = os.open(str(path), os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(fd, 'w', encoding='utf-8') as f:
        json.dump(payload, f, ensure_ascii=False, sort_keys=True, indent=2)
        f.write('\n')
        f.flush()
        os.fsync(f.fileno())
    return payload


def root_dir():
    roots = sorted(Path('artifacts/provider_audits').glob('lfa_p0_*'))
    if not roots:
        raise SystemExit('Missing LFA P0 artifacts')
    root = roots[-1]
    for fn in ('lfa_p10_group_aware.json', 'lfa_p13_calendar_alias.json',
               'lfa_p14c_clock_reconciliation.json', 'p15_shadow_v1/manifest.json'):
        if not (root / fn).is_file():
            raise SystemExit(f'Missing {root/fn}')
    return root


def build_candidates(root):
    from football.models import Match, MatchStatistics, RawMatchData
    # runpy.run_path() does not guarantee the script directory is importable.
    script_dir = str(Path(__file__).resolve().parent)
    if script_dir not in sys.path:
        sys.path.insert(0, script_dir)
    from lfa_p17_maturity_identity import (api_raw_paired, api_norm_paired,
                                           full_core, variant_warnings)

    p10 = read(root / 'lfa_p10_group_aware.json')
    p13 = read(root / 'lfa_p13_calendar_alias.json')
    p14 = read(root / 'lfa_p14c_clock_reconciliation.json')
    p15 = read(root / 'p15_shadow_v1/manifest.json')
    if sha(p15.get('targets')) != p15.get('cohort_sha256'):
        raise SystemExit('P15 manifest corrupted')
    assert len(p10['rows']) == 479 and len(p13['new_candidates']) == 325
    assert p13['cross_date_quarantined'] == 34
    prior = {str(row['external_id']) for row in p15['targets']}
    prior_canonical = {int(row['canonical_id']) for row in p15['targets']}
    confirmed = {str(row['external_id']) for row in p14.get('rows') or []
                 if row.get('outcome') == 'UTC_ASSUMPTION_ALIGNED_15M'}

    calendar = defaultdict(list)
    for fp in sorted(root.glob('[0-9][0-9]_matches.json')):
        doc = read(fp).get('data') or {}
        if doc.get('timezone') != 'UTC':
            raise SystemExit(f'Unexpected LFA calendar timezone {fp}')
        for item in doc.get('matches') or []:
            if isinstance(item, dict) and item.get('id'):
                calendar[str(item['id'])].append(item)
    if len(calendar) != 1723:
        raise SystemExit('LFA distinct IDs changed; research freeze invalid')
    duplicates = {mid for mid, values in calendar.items() if len(values) != 1}
    if len(duplicates) != 34:
        raise SystemExit('LFA duplicate identity cohort changed')

    rejected = Counter()
    candidates = []
    cid_seen, mid_seen = set(), set()
    for from_kind, items in (('P10', p10['rows']), ('P13', p13['new_candidates'])):
        for item in items:
            mid, cid = str(item['external_id']), int(item['canonical_id'])
            if mid in mid_seen or cid in cid_seen:
                rejected['COLLISION'] += 1
                continue
            mid_seen.add(mid); cid_seen.add(cid)
            if mid in prior or cid in prior_canonical:
                rejected['PRIOR_P15_SAMPLE'] += 1
                continue
            if mid in duplicates or len(calendar.get(mid, [])) != 1:
                rejected['CROSS_DATE_OR_MISSING'] += 1
                continue
            if from_kind == 'P10':
                flag = item['p10_category']
                if flag in ('REVIEW_HARD', 'GROUP_UNPROVEN_CANDIDATE'):
                    rejected['IDENTITY_REVIEW'] += 1
                    continue
                bucket = 'P10_GROUP' if flag.startswith('GROUP_') else 'P10_ORIGINAL'
                shift = 0
            else:
                flag = str(item['method'])
                shift = int(item.get('clock_shift_hypothesis_hours') or 0)
                if shift and (flag != 'DAY_SHIFT_REVIEW' or mid not in confirmed):
                    rejected['UNVERIFIED_DAY_SHIFT'] += 1
                    continue
                bucket = 'P13_SHIFT' if shift else ('P13_STRONG' if flag == 'STRONG_NAMES_TIME'
                                                     else 'P13_ALIAS')
            item0 = calendar[mid][0]
            candidates.append({
                'external_id': mid, 'canonical_id': cid,
                'research_bucket': bucket,
                'league_key': str((item0.get('league') or {}).get('id')),
                'lfa_league': str((item0.get('league') or {}).get('name')),
                'lfa_home': str((item0.get('home') or {}).get('name') or ''),
                'lfa_away': str((item0.get('away') or {}).get('name') or ''),
                'lfa_home_id': str((item0.get('home') or {}).get('id') or ''),
                'lfa_away_id': str((item0.get('away') or {}).get('id') or ''),
                'calendar_shift_h': shift,
                'detail_time_previously_confirmed': mid in confirmed,
            })

    ids = [c['canonical_id'] for c in candidates]
    matches = {m['id']: m for m in Match.objects.filter(id__in=ids).values(
        'id','start_timestamp','status','home_score','away_score',
        'home_team__name','away_team__name')}
    raws = {}
    for x in RawMatchData.objects.filter(
        provider='api_football', data_type=RawMatchData.DataType.STATISTICS,
        match_id__in=ids).order_by('match_id', '-pk').values(
            'match_id','data','fetched_at','normalization_status'):
        raws.setdefault(x['match_id'], x)
    fields = ['match_id'] + [f'{side}_{suffix}' for suffix in
             ('shots', 'shots_on_goal', 'corners', 'possession', 'xg')
             for side in ('home','away')]
    norms = {}
    for x in MatchStatistics.objects.filter(
        provider='api_football', match_id__in=ids).order_by('match_id','-pk').values(*fields):
        norms.setdefault(x['match_id'], x)

    cutoff = datetime.now(timezone.utc)
    selected_pool = []
    for c in candidates:
        m = matches.get(c['canonical_id'])
        if not m or not m.get('start_timestamp'):
            rejected['NO_CANONICAL'] += 1
            continue
        age = (cutoff - m['start_timestamp']).total_seconds() / 3600
        if str(m.get('status')).lower() != 'finished' or not MIN_AGE_H <= age <= MAX_AGE_H:
            rejected['OUTSIDE_FINISHED_18_TO_72H'] += 1
            continue
        warnings = variant_warnings(m['home_team__name'], m['away_team__name'],
                                     c['lfa_home'], c['lfa_away'])
        if warnings:
            rejected['VARIANT_IDENTITY_QUARANTINE'] += 1
            continue
        baseline = raws.get(c['canonical_id'])
        rawpairs = api_raw_paired(baseline['data']) if baseline else {}
        normpairs = api_norm_paired(norms.get(c['canonical_id']))
        c.update({
            'canonical_kickoff_utc': m['start_timestamp'].astimezone(timezone.utc).isoformat(),
            'canonical_home': m['home_team__name'],
            'canonical_away': m['away_team__name'],
            'age_h_at_plan': round(age, 2),
            'api_raw_core': full_core(rawpairs),
            'api_norm_core': full_core(normpairs),
            'api_raw_core_count': sum(k in rawpairs for k in CORE),
            'api_raw_xg': 'expected_goals' in rawpairs,
            'api_fetched_at_utc': baseline['fetched_at'].isoformat() if baseline and baseline['fetched_at'] else None,
            'api_raw_status_at_plan': baseline.get('normalization_status') if baseline else 'ABSENT',
            'canonical_score_at_plan': [m.get('home_score'), m.get('away_score')],
            'identity_gate': 'RESEARCH_ONLY_PENDING_DETAIL_CONFIRMATION',
        })
        selected_pool.append(c)
        rejected['ELIGIBLE_' + stratum(c)] += 1
    return selected_pool, rejected, cutoff


def main():
    root = root_dir()
    target = root / 'p19_paired_shadow_v1' / 'manifest.json'
    if target.is_file():
        frozen = safe_create(target, {})
    else:
        pool, rejected, at = build_candidates(root)
        chosen = spread_select(pool)
        chosen = sorted(chosen, key=lambda r: (r['research_bucket'],r['external_id']))
        if not chosen:
            raise SystemExit('P19 no eligible candidate; nothing frozen')
        payload = {
            'policy': 'RESEARCH_ONLY_NO_HTTP_NO_DB_WRITES_NO_SAFE',
            'plan_created_utc': at.isoformat(),
            'source_p15_cohort': read(root/'p15_shadow_v1'/'manifest.json')['cohort_sha256'],
            'cutoff_min_maturity_h': MIN_AGE_H, 'cutoff_max_maturity_h': MAX_AGE_H,
            'quota_goal': MAX_N, 'max_three_per_lfa_league': LEAGUE_CAP,
            'eligible_total': len(pool), 'exclusion_counts': dict(rejected),
            'targets': chosen, 'cohort_sha256': sha(chosen),
            'next_step': 'Pair API-Football and LFA on same fixture with capture gap <=15m; collector not included',
        }
        frozen = safe_create(target, payload)
        print('FROZEN NEW P19 MANIFEST')

    targets = frozen['targets']
    buckets = Counter(row['research_bucket'] for row in targets)
    coverage = Counter(stratum(row) for row in targets)
    print('LFA P19 — PAIRED SHADOW COHORT / NO HTTP / SELECT-ONLY')
    print('TARGETS',len(targets),'HASH',frozen['cohort_sha256'])
    print('ELIGIBLE',frozen['eligible_total'],'EXCLUSIONS',frozen['exclusion_counts'])
    print('BUCKETS', dict(buckets),'API_BASELINE',dict(coverage))
    print('DISTINCT_LEAGUES',len(set(row['league_key'] for row in targets)))
    for r in targets:
        print(' ',r['canonical_id'],r['external_id'],r['research_bucket'],
              'age_h',r['age_h_at_plan'],'API_CORE',r['api_raw_core'],
              'LFA_LEAGUE',r['lfa_league'][:35])
    print('MANIFEST',target)
    print('PRODUCTION_SAFE 0 / NO HTTP / NO DB WRITES')

if __name__ == '__main__':
    main()
