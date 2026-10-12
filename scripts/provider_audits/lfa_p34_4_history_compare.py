#!/usr/bin/env python3
"""LFA P34.4: bounded, read-only historical form/H2H versus canonical matches.

Requires the existing P32 + P33 audit modules under scripts/provider_audits.
No API calls, no DB writes, no new identity mappings, no product/model use.
Names/dates/scores only produce candidate matches, never established identity.
"""
from __future__ import annotations

from collections import Counter, defaultdict
from datetime import date, datetime, timedelta, timezone
from hashlib import sha256
import json
import re

MAX_CANONICAL_ROWS = 30000


def parse_score(value):
    if not isinstance(value, str):
        return None
    m = re.fullmatch(r'\s*(\d{1,2})\s*[-:–]\s*(\d{1,2})\s*', value)
    return (int(m.group(1)), int(m.group(2))) if m else None


def label(value):
    if isinstance(value, dict):
        return str(value.get('name') or value.get('title') or value.get('short_name') or '')
    return str(value or '')


def snapshot_rows(data, fetched_utc):
    if not isinstance(data, dict):
        raise ValueError('H2H payload.data is not a dict')
    fetched = datetime.fromisoformat(fetched_utc.replace('Z', '+00:00'))
    if fetched.tzinfo is None:
        raise ValueError('H2H fetch timestamp is naive')
    fetched = fetched.astimezone(timezone.utc)
    observed, keyed = [], {}
    for category in ('home_form', 'away_form', 'h2h'):
        group = data.get(category)
        if not isinstance(group, list):
            raise ValueError('Malformed history list: '+category)
        for item in group:
            if not isinstance(item, dict):
                raise ValueError('Malformed history item')
            raw_date = item.get('date')
            if not isinstance(raw_date, str):
                raise ValueError('Missing history date')
            d = date.fromisoformat(raw_date)
            if d >= fetched.date():
                raise ValueError('Historical date not strictly before P32 observation')
            home, away = label(item.get('home')), label(item.get('away'))
            if not home or not away:
                raise ValueError('History item missing team names')
            score = parse_score(item.get('score'))
            fingerprint = sha256(json.dumps(item, sort_keys=True, ensure_ascii=False).encode()).hexdigest()
            observed.append(fingerprint)
            if fingerprint in keyed:
                keyed[fingerprint]['categories'].append(category)
            else:
                keyed[fingerprint] = {
                    'date': d.isoformat(), 'home': home, 'away': away,
                    'lfa_score': item.get('score'), 'parsed_score': list(score) if score else None,
                    'categories': [category], 'fingerprint_sha256': fingerprint,
                }
    return list(keyed.values()), len(observed)


def dates_sql(dates):
    valid = sorted({date.fromisoformat(x).isoformat() for x in dates})
    if not valid or len(valid) > 15:
        raise ValueError('Unexpected number of historical dates')
    # Do not scan the entire ~1.5M-match table or guess cross-midnight dates.
    clauses = []
    for d in valid:
        clauses.append("(m.start_timestamp >= TIMESTAMPTZ '" + d +
                       " 00:00:00+00' - INTERVAL '1 day' AND m.start_timestamp < TIMESTAMPTZ '" +
                       d + " 00:00:00+00' + INTERVAL '2 days')")
    return "\n OR ".join(clauses)


def match_candidates(items, canonical, similarity):
    classifications = Counter()
    result = []
    for item in items:
        d = date.fromisoformat(item['date'])
        nearby = []
        for c in canonical:
            try:
                kickoff = datetime.fromisoformat(c['kickoff'].replace('Z', '+00:00'))
                if kickoff.tzinfo is None:
                    raise ValueError('Naive canonical kickoff')
                kickoff = kickoff.astimezone(timezone.utc)
            except (ValueError, TypeError, AttributeError):
                continue
            if abs((kickoff.date() - d).days) > 1:
                continue
            hsim = similarity(item['home'], c.get('home', ''))
            asim = similarity(item['away'], c.get('away', ''))
            if hsim < .77 or asim < .77 or (hsim+asim)/2 < .84:
                continue
            cs = (c.get('home_score'), c.get('away_score'))
            has_score = all(type(x) is int for x in cs)
            lfa_score = item['parsed_score']
            same_score = (list(cs) == lfa_score) if (lfa_score is not None and has_score) else None
            nearby.append({
                'canonical_id': c['id'], 'canonical_kickoff_utc': kickoff.isoformat(),
                'canonical_home': c['home'], 'canonical_away': c['away'],
                'canonical_created_at': c.get('created_at'),
                'day_offset': (kickoff.date() - d).days,
                'name_similarity': [round(hsim, 3), round(asim, 3)],
                'score_match': same_score,
                'canonical_score': list(cs) if has_score else None,
            })
        strong = [x for x in nearby if x['score_match'] is True]
        if len(strong) == 1:
            status = 'SINGLE_NAMES_DATE_SCORE_CANDIDATE'
        elif len(strong) > 1:
            status = 'AMBIGUOUS_NAMES_DATE_SCORE'
        elif len(nearby) == 1 and nearby[0]['score_match'] is None:
            status = 'SINGLE_NAMES_DATE_SCORE_UNKNOWN'
        elif len(nearby) > 0:
            status = 'NAMES_DATE_FOUND_SCORE_UNCONFIRMED'
        else:
            status = 'NO_NAMES_DATE_CANDIDATE'
        classifications[status] += 1
        result.append({**item, 'status': status, 'candidate_count': len(nearby),
                       'candidates': nearby[:8], 'identity_verified': False})
    return result, dict(classifications)


def main():
    import lfa_p32_prematch_prospective_probe as p32
    from lfa_p33_6_crossprovider_forensic import similarity
    from lfa_p33_10_production_readonly_crossmatch import psql_json_rows
    _, receipt_path = p32.paths('h2h')
    source_bytes = receipt_path.read_bytes()
    rec = json.loads(source_bytes)
    if (rec.get('phase') != 'h2h' or rec.get('target') != p32.TARGET
            or rec.get('source_plan_sha256') != p32.SOURCE_PLAN
            or rec.get('http_status') != 200 or rec.get('error') is not None
            or rec.get('payload_sha256') != p32.p30.sha(rec.get('payload'))
            or rec.get('payload', {}).get('success') is not True):
        raise RuntimeError('P32 immutable H2H receipt validation failed')
    p32.strict_receipt('h2h', rec, 286)
    cutoff = rec['fetched_at_utc']
    fetched = datetime.fromisoformat(cutoff.replace('Z', '+00:00'))
    kickoff = datetime.fromisoformat(p32.TARGET['utc_kickoff'].replace('Z', '+00:00'))
    if fetched.tzinfo is None or kickoff.tzinfo is None or fetched >= kickoff:
        raise RuntimeError('P32 H2H observation is not pre-match')
    items, n_rows = snapshot_rows(rec['payload']['data'], cutoff)
    if len(items) != 11 or n_rows != 13:
        raise RuntimeError(f'Frozen P32 history changed: observed={n_rows} unique={len(items)}')
    where = dates_sql([i['date'] for i in items])
    # Only bounded day windows; each row is a small metadata projection.
    sql = f"""
SELECT json_build_object(
 'id',m.id, 'kickoff',m.start_timestamp,'created_at',m.created_at,
 'home',h.name,'away',a.name,'home_score',m.home_score,
 'away_score',m.away_score,'status',m.status
)::text
FROM public.football_match m
JOIN public.football_team h ON h.id=m.home_team_id
JOIN public.football_team a ON a.id=m.away_team_id
WHERE {where}
ORDER BY m.start_timestamp,m.id
LIMIT {MAX_CANONICAL_ROWS+1};
"""
    rows = psql_json_rows(sql)
    if len(rows) > MAX_CANONICAL_ROWS:
        raise RuntimeError('Canonical date windows exceed cap; refusing partial result')
    classified, counts = match_candidates(items, rows, similarity)
    for row in classified:
        for c in row['candidates']:
            created = c.get('canonical_created_at')
            if created is None:
                c['canonical_record_existed_at_lfa_observation'] = None
            else:
                created_dt = datetime.fromisoformat(created.replace('Z', '+00:00'))
                if created_dt.tzinfo is None:
                    raise RuntimeError('Canonical created_at has no timezone')
                c['canonical_record_existed_at_lfa_observation'] = (
                    created_dt.astimezone(timezone.utc) <= fetched.astimezone(timezone.utc))
    # Evidence of when stored API-Football fixture RAW was fetched, not of when
    # the historic match originally became knowable to a model.
    ids = sorted({c['canonical_id'] for row in classified for c in row['candidates']})
    raw_by_id = {}
    if ids:
        if len(ids) > 100:
            raise RuntimeError('Excessive history candidate IDs')
        values = ','.join(str(int(x)) for x in ids)
        cutoff_sql = fetched.astimezone(timezone.utc).strftime('%Y-%m-%d %H:%M:%S+00')
        raw_sql = f"""
SELECT json_build_object('match_id',match_id,
 'total_fixture_raw',COUNT(*),
 'fixture_raw_fetched_by_lfa_observation',COUNT(*) FILTER (
  WHERE fetched_at <= TIMESTAMPTZ '{cutoff_sql}'),
 'oldest_fixture_raw',MIN(fetched_at)
)::text
FROM public.football_rawmatchdata
WHERE match_id IN ({values}) AND provider='api_football' AND data_type='fixture'
GROUP BY match_id ORDER BY match_id;
"""
        raw_by_id = {r['match_id']: r for r in psql_json_rows(raw_sql)}
    for r in classified:
        for c in r['candidates']:
            c['api_football_fixture_raw'] = raw_by_id.get(c['canonical_id'], {
                'total_fixture_raw': 0, 'fixture_raw_fetched_by_lfa_observation': 0,
                'oldest_fixture_raw': None})
    report = {
        'protocol': 'LFA_P34_4_HISTORY_VS_CANONICAL_READONLY',
        'h2h_receipt_sha256': sha256(source_bytes).hexdigest(),
        'h2h_fetched_at_utc': fetched.astimezone(timezone.utc).isoformat(),
        'p32_target_lfa_id': p32.TARGET['lfa_id'],
        'lfa_observations': n_rows, 'lfa_distinct_exact_rows': len(items),
        'canonical_rows_examined_bounded': len(rows),
        'classification_counts': counts, 'history': classified,
        'limits': ['LFA -> canonical identity UNVERIFIED',
                   'Date-only LFA history may be off by one day',
                   'Matching score/names/date is candidate evidence only',
                   'Current canonical existence != availability at prior forecast time',
                   'Fixture RAW fetched before P32 != available at earlier historical model T24',
                   '11 exact-distinct rows not proof of 11 distinct fixtures',
                   'Canonical record created_at <= LFA observation is not historical feature causality'],
        'restrictions': ['HTTP 0', 'PRODUCTION POSTGRESQL READ ONLY',
                         'DB WRITES 0', 'NO MAPPINGS', 'MODEL 0', 'PRODUCT 0'],
    }
    print('===== LFA P34.4 / HISTORY VS CANONICAL =====')
    print('H2H receipt SHA OK; LFA observed before kickoff:', cutoff)
    print('LFA rows:', n_rows, 'exact-distinct:', len(items))
    print('Canonical scanned (bounded day windows):', len(rows))
    print('Classifications:', counts)
    for r in classified:
        brief = [(c['canonical_id'],c['day_offset'],c['score_match'],
                  c['api_football_fixture_raw']['fixture_raw_fetched_by_lfa_observation'],
                  c.get('canonical_record_existed_at_lfa_observation'))
                 for c in r['candidates'][:3]]
        print(r['date'],r['home'],'-',r['away'],r['lfa_score'],
              '|', '/'.join(r['categories']),r['status'],brief)
    dest = p32.RUN.parent / 'p34_incremental_v1' / 'p34_4_history_comparison_v1.json'
    if dest.exists():
        raise RuntimeError('Immutable report already exists; refusing overwrite: '+str(dest))
    dest.parent.mkdir(parents=True,exist_ok=True)
    p32.p30.write_once(dest,report)
    print('IMMUTABLE REPORT:',dest)
    print('HTTP 0 / PRODUCTION READ ONLY / RAW UNCHANGED / MODEL 0 / PRODUCT 0')


if __name__ == '__main__':
    main()
