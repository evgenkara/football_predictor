#!/usr/bin/env python3
"""P36.2: API-Football historical cutoff coverage & RAW write coupling.

READ ONLY on production (via P36.0 sudo/psql read-only gate).
No HTTP, no Django imports, no API quota charges. Only --report writes a JSON.
Coverage numbers are timestamp evidence, NOT payload availability proofs.
"""
from __future__ import annotations

import argparse
from datetime import datetime, timezone
import json
from pathlib import Path

import p36_api_football_full_audit as p0

DAYS = 14
CUTOFFS = {
    'T24': (1440, 1800),    # cutoff minutes before kickoff, oldest freshness in minutes
    'T6': (360, 480),
    'T1': (60, 120),
    'T30': (30, 45),
    'T15': (15, 30),
}
TABLES = (
    'predictions_apifootballoddssnapshot',
    'predictions_apifootballpredictionsnapshot',
    'predictions_apifootballinjurysnapshot',
)


def bounded_days(days: int):
    if type(days) is not int or not 1 <= days <= 30:
        raise ValueError('days must be 1..30')
    return days


def status_query(meta: dict, days: int = DAYS) -> str:
    bounded_days(days)
    m = meta.get('football_match', [])
    if not {'id', 'start_timestamp', 'status'}.issubset(m):
        raise ValueError('Missing match columns for status audit')
    has_links = {'match_id','provider'}.issubset(meta.get('football_externalmatchid', []))
    if has_links:
        cte = """, api_links AS MATERIALIZED (
 SELECT DISTINCT e.match_id FROM public.football_externalmatchid e
 JOIN cohort c ON c.id=e.match_id WHERE e.provider='api_football'
)"""
        join = "LEFT JOIN api_links a ON a.match_id=m.id"
        linked = "count(a.match_id)"
    else:
        cte = ''
        join = ''
        linked = 'NULL::bigint'
    return f"""
WITH cohort AS MATERIALIZED (
 SELECT id, status FROM public.football_match
 WHERE start_timestamp >= now()-interval '{days} days'
   AND start_timestamp < now()
){cte}
SELECT json_build_object(
 'kind','cohort_status','status',coalesce(m.status::text,'<NULL>'),
 'matches',count(*),'api_football_linked',{linked}
)::text
FROM cohort m {join}
GROUP BY m.status ORDER BY count(*) DESC;
"""


def snapshot_coverage_query(table: str, columns: list[str], days: int = DAYS) -> str:
    bounded_days(days)
    if table not in TABLES:
        raise ValueError('Unapproved snapshot table')
    if not {'match_id','captured_at'}.issubset(columns):
        raise ValueError(f'{table}: match_id/captured_at not available')
    t = p0.ident(table)
    # Restrict early capture to 7 days before the earliest kickoff, to bound scan.
    # T24/T6/T1/T30/T15 cuts all fit within the 7-day pre-kickoff horizon.
    per_cutoff = []
    summary = []
    for label, (cut_min, oldest_min) in CUTOFFS.items():
        per_cutoff.append(
            f"bool_or(s.captured_at <= s.start_timestamp - interval '{cut_min} minutes') AS eligible_{label.lower()},\n"
            f"bool_or(s.captured_at BETWEEN s.start_timestamp - interval '{oldest_min} minutes' "
            f"AND s.start_timestamp - interval '{cut_min} minutes') AS fresh_{label.lower()}"
        )
        summary.append(
            f"'eligible_{label.lower()}',count(*) FILTER (WHERE eligible_{label.lower()}),\n"
            f"'fresh_{label.lower()}',count(*) FILTER (WHERE fresh_{label.lower()})"
        )
    agg_fields = ',\n'.join(per_cutoff)
    summary_fields = ',\n'.join(summary)
    return f"""
WITH cohort AS MATERIALIZED (
 SELECT id, start_timestamp
 FROM public.football_match
 WHERE start_timestamp >= now()-interval '{days} days'
   AND start_timestamp < now()
), scoped AS MATERIALIZED (
 SELECT s.match_id, s.captured_at, c.start_timestamp
 FROM public.{t} s
 JOIN cohort c ON c.id=s.match_id
 WHERE s.captured_at >= now()-interval '{days + 7} days'
   AND s.captured_at < now()
), per_match AS MATERIALIZED (
 SELECT s.match_id, count(*) AS n,
        bool_or(s.captured_at < s.start_timestamp) AS pre_kickoff,
        bool_or(s.captured_at >= s.start_timestamp) AS post_kickoff,
        {agg_fields}
 FROM scoped s GROUP BY s.match_id
)
SELECT json_build_object(
 'table','{table}','cohort_days',{days},
 'cohort_matches',(SELECT count(*) FROM cohort),
 'matched_snapshots',(SELECT count(*) FROM scoped),
 'matches_with_any_snapshot',count(*),
 'matches_with_pre_kickoff_snapshot',count(*) FILTER (WHERE pre_kickoff),
 'matches_with_post_kickoff_snapshot',count(*) FILTER (WHERE post_kickoff),
 'max_snapshots_per_match',coalesce(max(n),0),
 'avg_snapshots_per_match',round(coalesce(avg(n),0),2),
 {summary_fields}
)::text FROM per_match;
"""


def raw_coupling_query(days: int = DAYS) -> str:
    bounded_days(days)
    return f"""
WITH cohort AS MATERIALIZED (
 SELECT id FROM public.football_match
 WHERE start_timestamp >= now()-interval '{days} days'
   AND start_timestamp < now()
), paired AS MATERIALIZED (
 SELECT r.match_id,
        max(r.fetched_at) FILTER (WHERE r.data_type='fixture') AS fixture_ts,
        max(r.fetched_at) FILTER (WHERE r.data_type='lineups') AS lineup_ts,
        max(r.fetched_at) FILTER (WHERE r.data_type='players') AS players_ts,
        max(r.created_at) FILTER (WHERE r.data_type='fixture') AS fixture_created,
        max(r.created_at) FILTER (WHERE r.data_type='lineups') AS lineup_created
 FROM public.football_rawmatchdata r JOIN cohort c ON c.id=r.match_id
 WHERE r.provider='api_football' AND r.data_type IN ('fixture','lineups','players')
 GROUP BY r.match_id
)
SELECT json_build_object(
 'kind','raw_write_coupling',
 'pairs_fixture_lineups',count(*) FILTER (WHERE fixture_ts IS NOT NULL AND lineup_ts IS NOT NULL),
 'pairs_fetched_within_5_seconds',count(*) FILTER (WHERE fixture_ts IS NOT NULL AND lineup_ts IS NOT NULL
     AND abs(extract(epoch FROM (fixture_ts-lineup_ts))) <= 5),
 'pairs_created_within_5_seconds',count(*) FILTER (WHERE fixture_created IS NOT NULL AND lineup_created IS NOT NULL
     AND abs(extract(epoch FROM (fixture_created-lineup_created))) <= 5),
 'triples_fetched_within_5_seconds',count(*) FILTER (
     WHERE fixture_ts IS NOT NULL AND lineup_ts IS NOT NULL AND players_ts IS NOT NULL
       AND abs(extract(epoch FROM (fixture_ts-lineup_ts))) <= 5
       AND abs(extract(epoch FROM (fixture_ts-players_ts))) <= 5)
)::text FROM paired;
"""


def collect(days: int = DAYS):
    bounded_days(days)
    meta = p0.db_metadata()
    required_raw = {'match_id','provider','data_type','created_at','fetched_at'}
    result = {
        'audit':'P36.2', 'generated_utc':datetime.now(timezone.utc).isoformat(),
        'cohort_days':days, 'safety':{'http':0,'db_writes':0,'quota_debits':0},
        'limitations':[
            'A snapshot timestamp is not proof the underlying payload was complete at capture.',
            'Each cutoff: eligible means stored captured_at <= cutoff; fresh means within a fixed lookback window.',
            'Status cohort groups are descriptive; only independently verified final states qualify for model settlement.',
            'RAW created_at/fetched_at are not immutable capture history; coupling only suggests common writes.',
            'Cohort is kickoff in the last N days; snapshots are scoped to [now-(N+7)d, now).',
        ], 'status_cohort':[], 'raw_write_coupling':None, 'snapshots':[]
    }
    result['status_cohort'] = p0.db_json(status_query(meta, days))
    if required_raw.issubset(meta.get('football_rawmatchdata', [])):
        r = p0.db_json(raw_coupling_query(days))
        if len(r) != 1:
            raise RuntimeError('RAW coupling query returned unexpected shape')
        result['raw_write_coupling'] = r[0]
    else:
        result['raw_write_coupling'] = {'status':'SKIPPED_SCHEMA'}
    for t in TABLES:
        cols = meta.get(t, [])
        if not {'match_id','captured_at'}.issubset(cols):
            result['snapshots'].append({'table':t,'status':'SKIPPED_SCHEMA','required':['match_id','captured_at']})
            continue
        rows = p0.db_json(snapshot_coverage_query(t, cols, days))
        if len(rows) != 1:
            raise RuntimeError(f'Unexpected aggregate response for {t}')
        result['snapshots'].append({'status':'OK',**rows[0]})
    return result


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument('--days',type=int,default=DAYS)
    ap.add_argument('--report',default=None)
    args = ap.parse_args(argv)
    try:
        root=p0.root_from_script(Path(__file__))
        if Path.cwd().resolve() != root:
            raise ValueError('Run from Magicscore project root')
        r = collect(args.days)
    except (ValueError, RuntimeError) as exc:
        raise SystemExit(f'P36.2 FAIL CLOSED: {exc}')
    print('===== P36.2 API-FOOTBALL CAUSAL WINDOW AUDIT =====')
    print('UTC:',r['generated_utc'],'DAYS:',r['cohort_days'])
    for x in r['status_cohort']:
        print('COHORT_STATUS:',json.dumps(x,sort_keys=True,ensure_ascii=False))
    print('RAW_COUPLING:',json.dumps(r['raw_write_coupling'],sort_keys=True,ensure_ascii=False))
    for x in r['snapshots']:
        print('SNAPSHOT_CUTOFFS:',json.dumps(x,sort_keys=True,ensure_ascii=False))
    print('WARNING: Timestamp coverage != data completeness or immutable provenance')
    print('HTTP 0 / DB WRITE 0 / QUOTA CHARGE 0 / NO PRODUCT CHANGE')
    if args.report:
        path=Path(args.report)
        if not path.is_absolute(): path=root/path
        path.parent.mkdir(parents=True,exist_ok=True)
        path.write_text(json.dumps(r,sort_keys=True,indent=2,ensure_ascii=False)+'\n')
        print('REPORT:',path)

if __name__=='__main__':
    main()
