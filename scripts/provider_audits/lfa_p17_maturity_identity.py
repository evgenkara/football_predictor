#!/usr/bin/env python3
"""LFA P17: current API-Football maturity vs frozen LFA P15 cohort.

Invoke from repository root:
  python manage.py shell -c "import runpy; runpy.run_path('scripts/provider_audits/lfa_p17_maturity_identity.py', run_name='__main__')"

Only Django SELECTs, no provider HTTP, no ORM writes, no SAFE links.
Writes one JSON report under existing LFA audit artifact directory.
"""
from __future__ import annotations

import hashlib
import json
import math
import os
import re
import statistics
from collections import Counter, defaultdict
from datetime import datetime, timezone
from pathlib import Path

CORE = ('shots', 'shots_on_target', 'corners', 'possession')
STAT_ALIASES = {
    'shots': 'shots', 'total_shots': 'shots',
    'shots_on_target': 'shots_on_target', 'shots_on_goal': 'shots_on_target',
    'corners': 'corners', 'corner_kicks': 'corners',
    'possession': 'possession', 'ball_possession': 'possession',
    'expected_goals': 'expected_goals', 'xg': 'expected_goals',
}
API_SUFFIX = {
    'shots': 'shots', 'shots_on_target': 'shots_on_goal',
    'corners': 'corners', 'possession': 'possession',
    'expected_goals': 'xg',
}


def read_json(path):
    return json.loads(path.read_text(encoding='utf-8'))


def sha(obj):
    return hashlib.sha256(json.dumps(obj, sort_keys=True, ensure_ascii=False,
                                     separators=(',', ':')).encode('utf-8')).hexdigest()


def parse_dt(value, allow_naive_utc=False):
    if not isinstance(value, str):
        return None
    try:
        value = value.strip().replace('Z', '+00:00')
        d = datetime.fromisoformat(value)
    except ValueError:
        return None
    if d.tzinfo is None:
        if not allow_naive_utc:
            return None
        d = d.replace(tzinfo=timezone.utc)
    return d.astimezone(timezone.utc)


def num(value):
    if value is None or isinstance(value, bool):
        return None
    if isinstance(value, str):
        value = value.strip().replace('%', '').replace(',', '.')
        if not value or value.lower() in ('-', 'null', 'n/a'):
            return None
    try:
        v = float(value)
    except (ValueError, TypeError):
        return None
    return v if math.isfinite(v) and v >= 0 else None


def key(value):
    return re.sub('[^a-z0-9]+', '_', str(value or '').lower()).strip('_')


def lfa_paired(data):
    out = {}
    for row in data.get('stats') or []:
        if not isinstance(row, dict):
            continue
        code = STAT_ALIASES.get(key(row.get('label') or row.get('type')))
        h, a = num(row.get('home')), num(row.get('away'))
        if code and h is not None and a is not None:
            out[code] = [h, a]
    return out


def api_raw_paired(raw):
    if not isinstance(raw, dict):
        return {}
    blocks = raw.get('response') or []
    if not isinstance(blocks, list) or len(blocks) != 2:
        return {}
    team_ids, paired = set(), []
    for block in blocks:
        if not isinstance(block, dict) or not isinstance(block.get('team'), dict):
            return {}
        team_id = block['team'].get('id')
        if team_id is None or str(team_id) in team_ids:
            return {}
        team_ids.add(str(team_id))
        fields = {}
        for row in block.get('statistics') or []:
            if not isinstance(row, dict):
                continue
            code = STAT_ALIASES.get(key(row.get('type')))
            v = num(row.get('value'))
            if code and v is not None:
                fields[code] = v
        paired.append(fields)
    return {code: [paired[0][code], paired[1][code]]
            for code in API_SUFFIX if code in paired[0] and code in paired[1]}


def api_norm_paired(row):
    if not row:
        return {}
    out = {}
    for code, suffix in API_SUFFIX.items():
        h, a = num(row.get('home_' + suffix)), num(row.get('away_' + suffix))
        if h is not None and a is not None:
            out[code] = [h, a]
    return out


def full_core(pairs):
    return all(code in pairs for code in CORE)


def category_markers(name):
    text = str(name or '').lower().strip()
    flags = set()
    if re.search(r'\b(?:w|women|woman|ladies|female|femenino|feminino)\b', text):
        flags.add('WOMEN')
    if re.search(r'\bu[ -]?(?:15|16|17|18|19|20|21|23)\b', text):
        flags.add('YOUTH')
    if re.search(r'(?:\sii\b|\siii\b|\sb\b|\breserves?\b|\bsecond team\b)', text):
        flags.add('RESERVE')
    return flags


def variant_warnings(canonical_home, canonical_away, lfa_home, lfa_away):
    warnings = []
    for side, canonical, lfa in (
        ('HOME', canonical_home, lfa_home),
        ('AWAY', canonical_away, lfa_away),
    ):
        c, l = category_markers(canonical), category_markers(lfa)
        for flag in sorted(c - l):
            warnings.append(f'{side}_{flag}_UNMARKED_IN_LFA')
        for flag in sorted(l - c):
            warnings.append(f'{side}_{flag}_UNMARKED_IN_CANONICAL')
    return warnings


def receipt_path(root, shadow, external_id):
    for candidate in (
        shadow / 'details' / (external_id + '.json'),
        root / 'p14_time_details' / (external_id + '.json'),
        root / 'p5_details' / (external_id + '.json'),
    ):
        if candidate.is_file():
            return candidate
    return None


def lag_hours(start, end):
    return round((end - start).total_seconds() / 3600, 2) if start and end else None


def median_or_none(xs):
    return round(statistics.median(xs), 2) if xs else None


def short(value):
    s = json.dumps(value, ensure_ascii=False, sort_keys=True)
    return s[:300] + ('…' if len(s) > 300 else '')


def run():
    from football.models import Match, MatchStatistics, RawMatchData
    roots = sorted(Path('artifacts/provider_audits').glob('lfa_p0_*'))
    if not roots:
        raise SystemExit('Missing LFA P0 artifact')
    root = roots[-1]
    shadow = root / 'p15_shadow_v1'
    manifest = read_json(shadow / 'manifest.json')
    targets = manifest.get('targets') or []
    if sha(targets) != manifest.get('cohort_sha256') or len(targets) != 24:
        raise SystemExit('Frozen P15 manifest is invalid; STOP')
    ids = [int(row['canonical_id']) for row in targets]
    mids = [str(row['external_id']) for row in targets]
    if len(ids) != len(set(ids)) or len(mids) != len(set(mids)):
        raise SystemExit('Duplicate identities within manifest; STOP')

    # All queries below are SELECTs. No managers' save/create/update methods.
    matches = {x['id']: x for x in Match.objects.filter(pk__in=ids).values(
        'id', 'start_timestamp', 'status', 'home_score', 'away_score',
        'home_team__name', 'away_team__name')}
    raws = {}
    for r in RawMatchData.objects.filter(
        match_id__in=ids, provider='api_football',
        data_type=RawMatchData.DataType.STATISTICS,
    ).order_by('match_id', '-pk').values(
        'match_id', 'data', 'fetched_at', 'normalization_status', 'normalized_at'):
        raws.setdefault(r['match_id'], r)
    flds = ['match_id'] + [f'{side}_{suffix}' for suffix in API_SUFFIX.values()
                           for side in ('home', 'away')]
    norms = {}
    for x in MatchStatistics.objects.filter(
        match_id__in=ids, provider='api_football',
    ).order_by('match_id', '-pk').values(*flds):
        norms.setdefault(x['match_id'], x)

    counters = Counter()
    buckets = defaultdict(Counter)
    lag_api, lag_lfa, lag_difference = [], [], []
    details = []

    for row in targets:
        cid, mid = int(row['canonical_id']), str(row['external_id'])
        recpath = receipt_path(root, shadow, mid)
        if not recpath:
            counters['NO_RECEIPT'] += 1
            continue
        rec = read_json(recpath)
        raw_response = rec.get('response') or rec
        if 'response_sha256' in rec and sha(raw_response) != rec['response_sha256']:
            raise SystemExit(f'P15 receipt checksum differs: {mid}')
        data = raw_response.get('data') if isinstance(raw_response, dict) else None
        if not isinstance(data, dict) or str(data.get('match_id') or '') != mid:
            counters['BAD_LFA_ID_OR_DATA'] += 1
            continue
        m = matches.get(cid)
        if not m:
            counters['NO_CANONICAL_MATCH'] += 1
            continue
        kickoff = m['start_timestamp']
        canonical_expected = parse_dt(row['canonical_utc'])
        actual = parse_dt(data.get('match_date'), allow_naive_utc=True)
        delta = round((actual - kickoff).total_seconds()/60, 3) if actual and kickoff else None
        if (not canonical_expected or not kickoff or canonical_expected != kickoff
            or delta is None or abs(delta) > 15 or data.get('stale') is True):
            counters['TIME_OR_STALE_REVIEW'] += 1
            continue

        current_raw = raws.get(cid)
        current_norm = norms.get(cid)
        current_raw_pairs = api_raw_paired(current_raw['data']) if current_raw else {}
        current_norm_pairs = api_norm_paired(current_norm)
        lfa_pairs = lfa_paired(data)
        lfa_full = full_core(lfa_pairs)
        raw_full = full_core(current_raw_pairs)
        norm_full = full_core(current_norm_pairs)
        frozen_raw = bool((row.get('api_raw') or {}).get('core_four'))
        frozen_norm = bool((row.get('api_normalized') or {}).get('core_four'))

        warnings = variant_warnings(
            m['home_team__name'], m['away_team__name'],
            row.get('lfa_home'), row.get('lfa_away'))
        # Use `header` only as diagnostic display; its subfields aren't
        # independently validated provider identifiers.
        header = data.get('header') or {}
        if not isinstance(header, dict):
            header = {}
        current_raw_fetched = current_raw.get('fetched_at') if current_raw else None
        orig_fetch = parse_dt(row.get('api_raw_fetched_at'))
        lfa_fetch = parse_dt(rec.get('fetched_at_utc'))
        orig_lag = lag_hours(kickoff, orig_fetch)
        lfa_lag = lag_hours(kickoff, lfa_fetch)
        if orig_lag is not None:
            lag_api.append(orig_lag)
        if lfa_lag is not None:
            lag_lfa.append(lfa_lag)
        if orig_fetch and lfa_fetch:
            lag_difference.append(lag_hours(orig_fetch, lfa_fetch))
        counters['ALIGNED'] += 1
        counters['P16_LFA_CORE'] += int(lfa_full)
        counters['P16_LFA_XG'] += int('expected_goals' in lfa_pairs)
        counters['CURRENT_API_RAW_CORE'] += int(raw_full)
        counters['CURRENT_API_NORMALIZED_CORE'] += int(norm_full)
        counters['CURRENT_API_RAW_XG'] += int('expected_goals' in current_raw_pairs)
        counters['CURRENT_API_NORM_XG'] += int('expected_goals' in current_norm_pairs)
        counters['API_RAW_GAIN_SINCE_FREEZE'] += int(raw_full and not frozen_raw)
        counters['API_NORM_GAIN_SINCE_FREEZE'] += int(norm_full and not frozen_norm)
        if lfa_full and not raw_full:
            counters['POTENTIAL_CURRENT_RAW_CORE_GAIN'] += 1
        if lfa_full and not norm_full:
            counters['POTENTIAL_CURRENT_NORMALIZED_CORE_GAIN'] += 1
        if warnings:
            counters['VARIANT_MARKER_REVIEW'] += 1
        if lfa_full and not raw_full and not warnings:
            counters['POTENTIAL_GAIN_NO_VARIANT_MARKER'] += 1
        bucket = row['research_bucket']
        buckets[bucket]['n'] += 1
        buckets[bucket]['lfa_core'] += int(lfa_full)
        buckets[bucket]['api_now_core'] += int(raw_full)
        buckets[bucket]['potential_now_gain'] += int(lfa_full and not raw_full)
        details.append({
            'canonical_id': cid, 'external_id': mid, 'bucket': bucket,
            'league': row.get('lfa_league_name'),
            'lfa_home': row.get('lfa_home'), 'lfa_away': row.get('lfa_away'),
            'canonical_home': m['home_team__name'], 'canonical_away': m['away_team__name'],
            'variant_review': warnings,
            'lfa_utc_time_assumption_offset_min': delta,
            'lfa_core_four': lfa_full, 'lfa_xg': 'expected_goals' in lfa_pairs,
            'frozen_api_raw_core_four': frozen_raw, 'frozen_api_norm_core_four': frozen_norm,
            'current_api_raw_core_four': raw_full, 'current_api_norm_core_four': norm_full,
            'current_api_raw_status': current_raw.get('normalization_status') if current_raw else 'ABSENT',
            'current_api_raw_xg': 'expected_goals' in current_raw_pairs,
            'current_api_normalized_xg': 'expected_goals' in current_norm_pairs,
            'current_raw_fetched_at': current_raw_fetched.isoformat() if current_raw_fetched else None,
            'frozen_api_raw_hours_after_kickoff': orig_lag,
            'lfa_hours_after_kickoff': lfa_lag,
            'hours_between_api_freeze_fetch_and_lfa_fetch': lag_hours(orig_fetch, lfa_fetch),
            'lfa_header_home_preview': short(header.get('home')),
            'lfa_header_away_preview': short(header.get('away')),
            'lfa_header_status_preview': short(header.get('status')),
        })

    stamp = datetime.now(timezone.utc).strftime('%Y%m%dT%H%M%S%fZ')
    out = {
        'policy': 'READ_ONLY_DB_SELECT_NO_HTTP_NO_SAFE_LINKS',
        'cohort_sha256': manifest['cohort_sha256'], 'generated_at_utc': datetime.now(timezone.utc).isoformat(),
        'summary': dict(counters), 'buckets': {k:dict(v) for k,v in buckets.items()},
        'median_frozen_api_raw_hours_after_kickoff': median_or_none(lag_api),
        'median_lfa_hours_after_kickoff': median_or_none(lag_lfa),
        'median_fetch_time_gap_hours': median_or_none(lag_difference),
        'rows': details,
        'limitations': [
            'Research candidates have no independent SAFE provider identity.',
            'Naive LFA match_date was interpreted as UTC, provisionally.',
            'One-sided category-marker warnings are evidence gaps, not proven mismatches.',
            'A complete later API RAW does not prove its original absence or immutable history.',
            'Current API-Football comparison is not necessarily timestamp-matched to LFA.',
        ],
    }
    path = shadow / 'reports' / f'lfa_p17_maturity_identity_{stamp}.json'
    path.parent.mkdir(parents=True, exist_ok=True)
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(fd, 'w', encoding='utf-8') as f:
        json.dump(out, f, ensure_ascii=False, indent=2)
    print('LFA P17 — CURRENT API RAW + IDENTITY / 0 HTTP / SELECT-ONLY DB')
    print('COHORT', manifest['cohort_sha256'], 'TARGETS', len(targets))
    print('COUNTS', dict(counters))
    print('BUCKETS', {k:dict(v) for k,v in buckets.items()})
    print('MEDIAN_API_FROZEN_FETCH_HOURS_AFTER_KICKOFF', out['median_frozen_api_raw_hours_after_kickoff'])
    print('MEDIAN_LFA_FETCH_HOURS_AFTER_KICKOFF', out['median_lfa_hours_after_kickoff'])
    print('MEDIAN_LFA_MINUS_API_FETCH_HOURS', out['median_fetch_time_gap_hours'])
    print('VARIANT_WARNINGS:')
    for d in details:
        if d['variant_review']:
            print(' ', d['canonical_id'], d['external_id'], d['variant_review'],
                  'league=', d['league'], 'LFA=', d['lfa_home'], '/', d['lfa_away'])
            print('   HEADER', d['lfa_header_home_preview'], d['lfa_header_away_preview'])
    print('PER_MATCH:')
    for d in details:
        print(' ', d['canonical_id'], d['bucket'], 'LFA_CORE', d['lfa_core_four'],
              'API_NOW_RAW_CORE', d['current_api_raw_core_four'],
              'API_NOW_NORM_CORE', d['current_api_norm_core_four'],
              'DELTA_H', d['hours_between_api_freeze_fetch_and_lfa_fetch'],
              'VARIANT_WARNINGS', len(d['variant_review']))
    print('REPORT', path)
    print('PRODUCTION_SAFE 0; READ ONLY')

if __name__ == '__main__':
    run()
