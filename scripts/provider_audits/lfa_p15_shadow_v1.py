"""Magicscore / Live Football API P15: immutable research-only shadow sample.

Run from project root (Django 5):
    python manage.py shell < scripts/provider_audits/lfa_p15_shadow_v1.py
    LFA_SHADOW_MODE=collect python manage.py shell < scripts/provider_audits/lfa_p15_shadow_v1.py
    LFA_SHADOW_MODE=report  python manage.py shell < scripts/provider_audits/lfa_p15_shadow_v1.py

PLAN:   Django SELECTs only, zero HTTP; freezes 24 target identities and baseline.
COLLECT: <=12 HTTP requests (hard maximum), zero DB writes; immutable RAW files.
REPORT: offline quality comparison, no HTTP and no DB writes.

All match identities are REVIEW ONLY. No models, links or predictions are updated.
Avoid scheduling COLLECT until quota bookkeeping and repeated snapshots are designed.
"""
from __future__ import annotations

import hashlib
import json
import math
import os
import re
import time
from collections import Counter, defaultdict
from datetime import datetime, timezone
from pathlib import Path

CORE = ('shots', 'shots_on_target', 'corners', 'possession')
STATS = CORE + ('expected_goals',)
API_SUFFIX = {
    'shots': 'shots', 'shots_on_target': 'shots_on_goal',
    'corners': 'corners', 'possession': 'possession', 'expected_goals': 'xg',
}
MAX_SELECTION = 24
HARD_HTTP_MAX = 12
QUOTA_AT_P14C = 450  # last observed, NOT guaranteed current balance
DEFAULT_RESERVE = 438
DATE_PATTERN = re.compile(r'^\d{4}-\d{2}-\d{2}[ T]\d{2}:\d{2}:\d{2}$')
ID_PATTERN = re.compile(r'^[A-Za-z0-9_-]{8,128}$')
STAT_ALIASES = {
    'total_shots': 'shots', 'shots': 'shots',
    'shots_on_goal': 'shots_on_target', 'shots_on_target': 'shots_on_target',
    'corner_kicks': 'corners', 'corners': 'corners',
    'ball_possession': 'possession', 'possession': 'possession',
    'expected_goals': 'expected_goals', 'xg': 'expected_goals',
}


def now_utc():
    return datetime.now(timezone.utc)


def jload(path):
    return json.loads(path.read_text(encoding='utf-8'))


def digest(data):
    return hashlib.sha256(json.dumps(data, sort_keys=True, ensure_ascii=False,
                                     separators=(',', ':')).encode('utf-8')).hexdigest()


def atomic_json(path, obj):
    """Immutable file receipt; temp is exclusive and private; never overwrite."""
    if path.exists():
        raise FileExistsError(f'Immutable file already exists: {path}')
    temp = path.with_name('.' + path.name + '.tmp')
    content = json.dumps(obj, ensure_ascii=False, indent=2, sort_keys=True)
    fd = os.open(str(temp), os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    try:
        with os.fdopen(fd, 'w', encoding='utf-8') as f:
            f.write(content)
            f.flush()
            os.fsync(f.fileno())
        os.link(temp, path)  # exclusive creation; cannot replace an existing receipt
    finally:
        temp.unlink(missing_ok=True)


def parse_utc(value):
    if not isinstance(value, str):
        return None
    try:
        obj = datetime.fromisoformat(value.strip().replace('Z', '+00:00'))
    except ValueError:
        return None
    return obj.astimezone(timezone.utc) if obj.tzinfo else None


def lfa_date_utc_hypothesis(value):
    if not isinstance(value, str) or not DATE_PATTERN.fullmatch(value.strip()):
        return None
    try:
        return datetime.fromisoformat(value.strip()).replace(tzinfo=timezone.utc)
    except ValueError:
        return None


def number(value):
    if isinstance(value, bool) or value is None:
        return None
    if isinstance(value, str):
        value = value.strip().replace('%', '').replace(',', '.')
        if not value or value == '-':
            return None
    try:
        n = float(value)
    except (TypeError, ValueError):
        return None
    return n if math.isfinite(n) and n >= 0 else None


def keyname(value):
    return re.sub(r'[^a-z0-9]+', '_', str(value).strip().lower()).strip('_')


def lfa_pairs(data):
    out = {}
    for item in data.get('stats') or []:
        if not isinstance(item, dict):
            continue
        name = STAT_ALIASES.get(keyname(item.get('label') or item.get('type')))
        a, b = number(item.get('home')), number(item.get('away'))
        if name and a is not None and b is not None:
            out[name] = [a, b]
    return out


def api_raw_pairs(payload):
    """Only two distinct team blocks count; no home/away identity implied."""
    if not isinstance(payload, dict):
        return {}
    blocks = payload.get('response') or []
    if not isinstance(blocks, list) or len(blocks) != 2:
        return {}
    found, team_ids = [], set()
    for item in blocks:
        if not isinstance(item, dict):
            return {}
        team_id = (item.get('team') or {}).get('id')
        if team_id is None or str(team_id) in team_ids:
            return {}
        team_ids.add(str(team_id))
        stats = {}
        for stat in item.get('statistics') or []:
            if not isinstance(stat, dict):
                continue
            name = STAT_ALIASES.get(keyname(stat.get('type')))
            val = number(stat.get('value'))
            if name and val is not None:
                stats[name] = val
        found.append(stats)
    return {name: [found[0][name], found[1][name]]
            for name in STATS if name in found[0] and name in found[1]}


def normalized_pairs(row):
    if not row:
        return {}
    out = {}
    for name, suffix in API_SUFFIX.items():
        a, b = number(row.get('home_' + suffix)), number(row.get('away_' + suffix))
        if a is not None and b is not None:
            out[name] = [a, b]
    return out


def stats_flags(pairs):
    return {'core_four': all(k in pairs for k in CORE),
            'core_count': sum(k in pairs for k in CORE),
            'xg': 'expected_goals' in pairs,
            'categories': sorted(pairs)}


def root_dir():
    roots = sorted(Path('artifacts/provider_audits').glob('lfa_p0_*'))
    if not roots:
        raise SystemExit('No P0 audit directory')
    root = roots[-1]
    for name in ('lfa_p10_group_aware.json', 'lfa_p13_calendar_alias.json',
                 'lfa_p14c_clock_reconciliation.json'):
        if not (root / name).is_file():
            raise SystemExit(f'Missing input: {root / name}')
    return root


def get_cached(root, shadow, mid):
    for folder in (shadow / 'details', root / 'p14_time_details', root / 'p5_details'):
        fp = folder / (mid + '.json')
        if fp.is_file():
            return fp
    return None


def freeze_candidates(root):
    """Uses SOURCE/CANONICAL IDs as research hints only; never maps or writes."""
    from football.models import Match, MatchStatistics, RawMatchData
    p10 = jload(root / 'lfa_p10_group_aware.json')
    p13 = jload(root / 'lfa_p13_calendar_alias.json')
    p14c = jload(root / 'lfa_p14c_clock_reconciliation.json')
    assert len(p10['rows']) == 479 and len(p13['new_candidates']) == 325
    assert p13['cross_date_quarantined'] == 34
    time_confirmed = {str(x['external_id']) for x in p14c.get('rows') or []
                      if x.get('outcome') == 'UTC_ASSUMPTION_ALIGNED_15M'}
    raw = defaultdict(list)
    for fp in sorted(root.glob('[0-9][0-9]_matches.json')):
        src = jload(fp).get('data') or {}
        if src.get('timezone') != 'UTC':
            raise SystemExit('LFA calendar timezone changed; STOP')
        for item in src.get('matches') or []:
            if isinstance(item, dict) and item.get('id'):
                raw[str(item['id'])].append((src.get('date'), item))
    assert len(raw) == 1723
    duplicates = {mid for mid, entries in raw.items() if len(entries) != 1}
    assert len(duplicates) == 34

    candidates = []
    seen_canonical = set()
    for kind, batch in (('P10', p10['rows']), ('P13', p13['new_candidates'])):
        for item in batch:
            mid, cid = str(item['external_id']), int(item['canonical_id'])
            if mid in duplicates or len(raw.get(mid, [])) != 1 or cid in seen_canonical:
                raise SystemExit(f'Identity collision or duplicate in frozen source: {mid} / {cid}')
            seen_canonical.add(cid)
            if kind == 'P10':
                category = item['p10_category']
                if category in ('REVIEW_HARD', 'GROUP_UNPROVEN_CANDIDATE'):
                    continue
                bucket = 'P10_GROUP' if category.startswith('GROUP_') else 'P10_ORIGINAL'
                shift = 0
            else:
                method = item['method']
                shift = int(item.get('clock_shift_hypothesis_hours') or 0)
                if shift and (method != 'DAY_SHIFT_REVIEW' or mid not in time_confirmed):
                    continue
                bucket = ('P13_SHIFT' if shift else 'P13_STRONG'
                          if method == 'STRONG_NAMES_TIME' else 'P13_ALIAS')
            day, src = raw[mid][0]
            candidates.append({
                'external_id': mid, 'canonical_id': cid, 'source': kind,
                'research_bucket': bucket, 'clock_shift_hypothesis_hours': shift,
                'p10_category': item.get('p10_category'), 'p13_method': item.get('method'),
                'lfa_league_id': str((src.get('league') or {}).get('id')),
                'lfa_league_name': (src.get('league') or {}).get('name'),
                'lfa_home': (src.get('home') or {}).get('name'),
                'lfa_away': (src.get('away') or {}).get('name'),
                'calendar_day': day, 'calendar_clock': src.get('kickoff'),
                'time_evidence': ('DETAIL_MATCH_DATE_UTC_HYPOTHESIS' if mid in time_confirmed
                                  else 'CALENDAR_UTC_NEAR_CANONICAL'),
            })

    ids = [x['canonical_id'] for x in candidates]
    match = {x['id']: x for x in Match.objects.filter(id__in=ids).values(
        'id','start_timestamp','status','home_team__name','away_team__name',
        'home_score','away_score')}
    fields = ['match_id'] + [f'{side}_{suffix}' for suffix in API_SUFFIX.values()
                               for side in ('home', 'away')]
    normalized = {}
    for row in MatchStatistics.objects.filter(
        match_id__in=ids, provider='api_football').order_by('match_id', '-pk').values(*fields):
        normalized.setdefault(row['match_id'], row)
    raw_stat = {}
    for row in RawMatchData.objects.filter(
        match_id__in=ids, provider='api_football',
        data_type=RawMatchData.DataType.STATISTICS,
    ).order_by('match_id', '-pk').values(
        'match_id','data','fetched_at','normalization_status'):
        raw_stat.setdefault(row['match_id'], row)

    cutoff = now_utc()
    eligible = []
    reasons = Counter()
    for c in candidates:
        m = match.get(c['canonical_id'])
        if not m or m['start_timestamp'] is None:
            reasons['MISSING_CANONICAL'] += 1
            continue
        age_h = (cutoff - m['start_timestamp']).total_seconds() / 3600
        if str(m['status']).lower() != 'finished' or age_h < 8:
            reasons['NOT_MATURE_FINISHED'] += 1
            continue
        if age_h < 0:
            reasons['FUTURE'] += 1
            continue
        raw_row = raw_stat.get(c['canonical_id'])
        raw_pairs = api_raw_pairs(raw_row['data']) if raw_row else {}
        norm_pairs = normalized_pairs(normalized.get(c['canonical_id']))
        c['canonical_utc'] = m['start_timestamp'].astimezone(timezone.utc).isoformat()
        c['canonical_home'] = m['home_team__name']
        c['canonical_away'] = m['away_team__name']
        c['canonical_status'] = m['status']
        c['age_hours_at_freeze'] = round(age_h, 1)
        c['api_raw'] = stats_flags(raw_pairs)
        c['api_normalized'] = stats_flags(norm_pairs)
        c['api_raw_status'] = raw_row['normalization_status'] if raw_row else 'ABSENT'
        c['api_raw_fetched_at'] = (raw_row['fetched_at'].isoformat()
                                   if raw_row and raw_row['fetched_at'] else None)
        # This ranking selects diagnostic gaps, NOT production-valid identities.
        gap = 4 - c['api_raw']['core_count']
        c['research_priority'] = (10 * gap + 3 * (not c['api_raw']['xg'])
                                  + (3 if c['research_bucket'] == 'P10_ORIGINAL' else 0)
                                  + (2 if age_h < 24 * 8 else 0))
        eligible.append(c)
        reasons['ELIGIBLE_' + c['research_bucket']] += 1

    buckets = defaultdict(list)
    for c in eligible:
        buckets[c['research_bucket']].append(c)
    shadow = root / 'p15_shadow_v1'
    for rows in buckets.values():
        rows.sort(key=lambda x:(get_cached(root, shadow, x['external_id']) is not None,
                                -x['research_priority'], -x['age_hours_at_freeze'], x['external_id']))
    quotas = {'P10_ORIGINAL': 7, 'P10_GROUP': 5, 'P13_STRONG': 6,
              'P13_ALIAS': 5, 'P13_SHIFT': 1}
    chosen, used, league_count = [], set(), Counter()

    def admit(c):
        if c['external_id'] in used or league_count[c['lfa_league_id']] >= 3:
            return False
        chosen.append(c)
        used.add(c['external_id'])
        league_count[c['lfa_league_id']] += 1
        return True

    for key, quota in quotas.items():
        got = 0
        for c in buckets[key]:
            if got == quota:
                break
            if admit(c):
                got += 1
    all_pool = sorted(eligible,
                      key=lambda x:(get_cached(root, shadow, x['external_id']) is not None,
                                    -x['research_priority'], x['external_id']))
    for c in all_pool:
        if len(chosen) >= MAX_SELECTION:
            break
        admit(c)
    assert len(chosen) <= MAX_SELECTION
    report = {
        'policy': 'FROZEN_RESEARCH_SHADOW_NO_SAFE_LINKS_NO_DB_WRITES',
        'created_at_utc': cutoff.isoformat(), 'p10_count': 479, 'p13_count': 325,
        'source_root': str(root), 'eligible_counts': dict(reasons),
        'selected_count': len(chosen), 'targets': chosen,
        'timestamp_note': 'naive data.match_date tested as UTC hypothesis, not guaranteed contract',
        'cohort_sha256': digest(chosen),
    }
    return report


def read_manifest(path):
    if not path.exists():
        raise SystemExit('P15 manifest absent; run default PLAN mode first')
    m = jload(path)
    if m.get('cohort_sha256') != digest(m.get('targets')):
        raise SystemExit('P15 manifest modified; STOP')
    if m.get('selected_count') != len(m['targets']):
        raise SystemExit('P15 manifest count changed; STOP')
    return m


def key_from_env():
    key = os.getenv('LIVE_FOOTBALL_API_KEY', '').strip()
    if key:
        return key
    if Path('.env').exists():
        for ln in Path('.env').read_text(encoding='utf-8').splitlines():
            if ln.startswith('LIVE_FOOTBALL_API_KEY='):
                return ln.split('=', 1)[1].strip().strip('"\'')
    return ''



def fair_collect_order(targets):
    """Round-robin the frozen cohort; preserve membership and manifest hash."""
    buckets = ('P10_ORIGINAL', 'P10_GROUP', 'P13_STRONG',
               'P13_ALIAS', 'P13_SHIFT')
    grouped = {bucket: [] for bucket in buckets}
    for row in targets:
        bucket = row.get('research_bucket')
        if bucket not in grouped:
            raise ValueError(f'Unknown research bucket: {bucket}')
        grouped[bucket].append(row)
    ordered = []
    for i in range(max(map(len, grouped.values()), default=0)):
        for bucket in buckets:
            if i < len(grouped[bucket]):
                ordered.append(grouped[bucket][i])
    assert len(ordered) == len(targets)
    return ordered


def collect(root, shadow, manifest):
    import requests
    key = key_from_env()
    if not key:
        raise SystemExit('LIVE_FOOTBALL_API_KEY required; no HTTP sent')
    max_requests = int(os.getenv('LFA_SHADOW_MAX_REQUESTS', '12'))
    reserve = int(os.getenv('LFA_SHADOW_RESERVE', str(DEFAULT_RESERVE)))
    if not 1 <= max_requests <= HARD_HTTP_MAX:
        raise SystemExit(f'Max requests must be 1..{HARD_HTTP_MAX}')
    if reserve < DEFAULT_RESERVE:
        raise SystemExit(f'Reserve cannot be below {DEFAULT_RESERVE} for this cohort')
    last_balance = jload(root / 'lfa_p14_time_truth.json').get('last_known_balance')
    if not isinstance(last_balance, int) or last_balance < reserve:
        raise SystemExit('Cannot establish >= reserve remaining credits from P14; STOP')
    # Single collection attempt per frozen cohort.
    # Prevent reusing the stale P14 credit balance.
    once = shadow / '.collect_once'
    try:
        fd = os.open(
            str(once),
            os.O_CREAT | os.O_EXCL | os.O_WRONLY,
            0o600,
        )
    except FileExistsError:
        raise SystemExit(
            "P15 collection already attempted. "
            "Use report mode; do not reuse the old quota."
        )
    with os.fdopen(fd, "w") as marker:
        marker.write(now_utc().isoformat() + "\\n")

    lock = shadow / '.collect.lock'
    fd = os.open(str(lock), os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
    os.close(fd)
    requests_made = 0
    balance = last_balance
    details = shadow / 'details'
    details.mkdir(exist_ok=True)
    details.chmod(0o700)
    try:
        for row in fair_collect_order(manifest['targets']):
            mid = str(row['external_id'])
            if get_cached(root, shadow, mid):
                print('CACHED', mid)
                continue
            if requests_made >= max_requests or balance <= reserve:
                print('STOP_QUOTA max', max_requests, 'reserve', reserve, 'known', balance)
                break
            if not ID_PATTERN.fullmatch(mid):
                print('STOP unexpected external ID', mid)
                break
            try:
                response = requests.get(
                    'https://live-football-api.com/api/v1/live_match_details',
                    params={'api_key': key, 'match_id': mid, 'lang': 'en'},
                    timeout=(5, 30), allow_redirects=False,
                )
                requests_made += 1
                if response.status_code != 200:
                    print('STOP HTTP status:', response.status_code, 'match:', mid)
                    break
                obj = response.json()
                if not isinstance(obj, dict) or obj.get('success') is not True:
                    print('STOP invalid or unsuccessful response:', mid)
                    break
                rem = obj.get('credits_remaining')
                if not isinstance(rem, int):
                    print('STOP balance missing on successful response', mid)
                    break
                balance = rem
                body = obj.get('data') or {}
                if not isinstance(body, dict):
                    print('STOP data invalid', mid)
                    break
                receipt = {
                    'fetched_at_utc': now_utc().isoformat(), 'external_id': mid,
                    'endpoint': 'live_match_details',
                    'response_sha256': digest(obj), 'response': obj,
                    'status': 'RAW_ONLY_NEVER_CANONICAL',
                }
                atomic_json(details / f'{mid}.json', receipt)
                print('CAPTURED', mid, 'remaining', balance,
                      'match_id_ok', str(body.get('match_id') or '') == mid,
                      'match_date', body.get('match_date'))
                if str(body.get('match_id') or '') != mid:
                    print('STOP match identity mismatch:', mid)
                    break
                if balance <= reserve:
                    print('STOP reserve reached')
                    break
                time.sleep(0.6)
            except (requests.RequestException, ValueError, OSError) as exc:
                print('STOP request/receipt:', type(exc).__name__, mid)
                break
    finally:
        lock.unlink(missing_ok=True)
    print('HTTP_REQUESTS_THIS_RUN', requests_made, 'LAST_OBSERVED_BALANCE', balance)


def assess(root, shadow, manifest):
    counts = Counter()
    rows = []
    for row in manifest['targets']:
        mid = str(row['external_id'])
        fp = get_cached(root, shadow, mid)
        result = dict(row)
        result.pop('research_priority', None)
        result['receipt_source'] = str(fp.relative_to(root)) if fp else None
        if not fp:
            result['identity_gate'] = 'NO_DETAIL'
            counts['no_detail'] += 1
            rows.append(result)
            continue
        try:
            rec = jload(fp)
            raw = rec.get('response') or rec
            data = raw.get('data') or {}
            if not isinstance(data, dict):
                raise ValueError('Invalid data container')
            actual_id = str(data.get('match_id') or '')
            date = lfa_date_utc_hypothesis(data.get('match_date'))
            expected = parse_utc(row.get('canonical_utc'))
            delta = round((date - expected).total_seconds() / 60, 3) if date and expected else None
            if actual_id != mid:
                gate = 'ID_MISMATCH'
            elif delta is None:
                gate = 'TIME_UNAVAILABLE'
            elif abs(delta) > 15:
                gate = 'TIME_CONFLICT'
            elif data.get('stale') is True:
                gate = 'STALE_DETAIL'
            else:
                gate = 'TIME_ALIGNED_RESEARCH_ONLY'
            pairs = lfa_pairs(data)
            fl = stats_flags(pairs)
            result.update({
                'identity_gate': gate, 'observed_match_date': data.get('match_date'),
                'detail_offset_min': delta, 'lfa': fl,
                'lfa_stats': {k:pairs[k] for k in STATS if k in pairs},
                'lfa_events_count': len(data.get('events') or []),
                'lfa_stale': data.get('stale'),
                'would_fill_api_raw_core': bool(
                    gate == 'TIME_ALIGNED_RESEARCH_ONLY' and fl['core_four']
                    and not row['api_raw']['core_four']),
                'would_fill_api_raw_xg': bool(
                    gate == 'TIME_ALIGNED_RESEARCH_ONLY' and fl['xg']
                    and not row['api_raw']['xg']),
            })
            counts['gate_'+gate] += 1
            counts['lfa_full_core'] += int(fl['core_four'])
            counts['lfa_xg'] += int(fl['xg'])
            counts['potential_raw_core_gain'] += int(result['would_fill_api_raw_core'])
            counts['potential_raw_xg_gain'] += int(result['would_fill_api_raw_xg'])
        except (OSError, ValueError, TypeError, AttributeError):
            result['identity_gate'] = 'BAD_RECEIPT'
            counts['bad_receipt'] += 1
        rows.append(result)
    out = {
        'policy': 'OBSERVATIONAL_SHADOW_NO_SAFE_NO_PRODUCTION_AND_NO_DB_WRITES',
        'cohort_sha256': manifest['cohort_sha256'], 'evaluated_at_utc': now_utc().isoformat(),
        'targets': len(rows), 'counts': dict(counts), 'rows': rows,
        'caveat': ('LFA match_date UTC assumption provisional, research links unverified; '
                   'API RAW maturity may differ from LFA fetched maturity; '
                   'gains are diagnostic, not proven provider superiority'),
    }
    # Report may change as new receipts arrive; version by time, never overwrite.
    outdir = shadow / 'reports'
    outdir.mkdir(exist_ok=True)
    outdir.chmod(0o700)
    timestamp = now_utc().strftime('%Y%m%dT%H%M%S%fZ')
    path = outdir / f'lfa_p15_report_{timestamp}.json'
    atomic_json(path, out)
    print('P15 SHADOW / all REVIEW ONLY / 0 DB writes')
    print('TARGETS', len(rows), 'RECEIPTS', len(rows)-counts['no_detail'])
    print('OUTCOMES', dict(counts))
    for r in rows:
        if r.get('receipt_source'):
            print(' ', r['canonical_id'],r['external_id'],r['identity_gate'],
                  'LFA_CORE',r.get('lfa',{}).get('core_four'),
                  'LFA_XG',r.get('lfa',{}).get('xg'),
                  'API_RAW_CORE',r['api_raw']['core_four'])
    print('REPORT', path)
    print('PRODUCTION SAFE LINKS: 0')


def main():
    root = root_dir()
    mode = os.getenv('LFA_SHADOW_MODE', 'plan').lower()
    if mode not in ('plan', 'collect', 'report'):
        raise SystemExit('LFA_SHADOW_MODE must be plan|collect|report')
    shadow = root / 'p15_shadow_v1'
    shadow.mkdir(exist_ok=True)
    shadow.chmod(0o700)
    manifest_path = shadow / 'manifest.json'
    if mode == 'plan':
        if manifest_path.exists():
            manifest = read_manifest(manifest_path)
            print('REUSED existing frozen manifest; no DB queries required')
        else:
            manifest = freeze_candidates(root)
            atomic_json(manifest_path, manifest)
            print('FROZEN new manifest; SELECT-only Django queries')
        print('LFA P15 SHADOW PLAN | NO HTTP | NO DATABASE WRITES')
        print('TARGETS', manifest['selected_count'], 'COHORT_HASH',manifest['cohort_sha256'])
        print('ELIGIBLE',manifest['eligible_counts'])
        print('SELECTED_BUCKETS',dict(Counter(x['research_bucket'] for x in manifest['targets'])))
        for x in manifest['targets']:
            print(' ',x['external_id'],'canon',x['canonical_id'],
                  x['research_bucket'],'age_h',x['age_hours_at_freeze'],
                  'RAW_CORE',x['api_raw']['core_count'],'RAW_XG',x['api_raw']['xg'],
                  'cached',bool(get_cached(root,shadow,x['external_id'])))
        print('MANIFEST',manifest_path)
        print('Next: LFA_SHADOW_MODE=collect (up to 12 HTTP, reserve >=438)')
    else:
        manifest = read_manifest(manifest_path)
        if mode == 'collect':
            print('EXPLICIT SHADOW COLLECTION | max 12 HTTP | reserve >=438 | NO DB WRITES')
            collect(root, shadow, manifest)
        assess(root,shadow,manifest)


if __name__ == '__main__':
    main()
