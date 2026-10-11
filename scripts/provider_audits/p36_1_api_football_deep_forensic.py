#!/usr/bin/env python3
"""P36.1: API-Football RAW lifecycle, lineup provenance, snapshot timing.

Uses P36.0's fail-closed PostgreSQL read-only gateway and schema discovery.
NO HTTP, no production DB writes, no Django imports, no quota charges.
A JSON report is written only with an explicit --report argument.
"""
from __future__ import annotations

import argparse
from datetime import datetime, timezone
import json
from pathlib import Path
import sys

import p36_api_football_full_audit as p0


DAYS = 14
WATCHED_TYPES = ('fixture', 'event', 'statistics', 'lineups', 'players')
SNAPSHOT_NAMES = (
    'predictions_apifootballoddssnapshot',
    'predictions_apifootballpredictionsnapshot',
    'predictions_apifootballinjurysnapshot',
)
CANDIDATE_CAPTURE_COLUMNS = ('captured_at', 'collected_at', 'fetched_at')


def table_columns(meta: dict, table: str, required: set[str]) -> bool:
    return required.issubset(set(meta.get(table, ())))


def raw_lifecycle_sql(days: int = DAYS) -> str:
    assert isinstance(days, int) and 1 <= days <= 30
    return f"""
WITH cohort AS MATERIALIZED (
 SELECT id, start_timestamp
 FROM public.football_match
 WHERE start_timestamp >= now()-interval '{days} days'
   AND start_timestamp < now()
), raw AS MATERIALIZED (
 SELECT r.match_id, r.data_type, r.created_at, r.fetched_at,
        c.start_timestamp, r.data::jsonb AS payload
 FROM public.football_rawmatchdata r
 JOIN cohort c ON c.id = r.match_id
 WHERE r.provider='api_football'
)
SELECT json_build_object(
 'kind','raw_lifecycle', 'data_type',data_type,
 'rows',count(*), 'unique_matches',count(DISTINCT match_id),
 'created_before_kickoff',count(*) FILTER (WHERE created_at < start_timestamp),
 'current_fetched_before_kickoff',count(*) FILTER (WHERE fetched_at < start_timestamp),
 'created_pre_fetched_post',count(*) FILTER (
    WHERE created_at < start_timestamp AND fetched_at >= start_timestamp),
 'updated_more_than_5m',count(*) FILTER (
    WHERE fetched_at > created_at + interval '5 minutes'),
 'updated_more_than_1h',count(*) FILTER (
    WHERE fetched_at > created_at + interval '1 hour'),
 'updated_more_than_24h',count(*) FILTER (
    WHERE fetched_at > created_at + interval '24 hours'),
 'get_fixture_lineups_marker',count(*) FILTER (WHERE payload->>'get'='fixtures/lineups'),
 'response_nonarray',count(*) FILTER (WHERE jsonb_typeof(payload->'response') IS DISTINCT FROM 'array'),
 'response_nonempty',count(*) FILTER (WHERE CASE WHEN jsonb_typeof(payload->'response')='array'
      THEN jsonb_array_length(payload->'response')>0 ELSE false END)
)::text
FROM raw GROUP BY data_type ORDER BY data_type;
"""


def lineup_shape_sql(days: int = DAYS) -> str:
    assert isinstance(days, int) and 1 <= days <= 30
    return f"""
WITH c AS MATERIALIZED (
 SELECT id, start_timestamp FROM public.football_match
 WHERE start_timestamp >= now()-interval '{days} days'
   AND start_timestamp < now()
), l AS MATERIALIZED (
 SELECT r.match_id, r.data::jsonb AS payload, r.created_at, r.fetched_at,
        c.start_timestamp
 FROM public.football_rawmatchdata r JOIN c ON c.id=r.match_id
 WHERE r.provider='api_football' AND r.data_type='lineups'
), shaped AS MATERIALIZED (
 SELECT l.*, x.team_count, x.complete_xi_11_count,
        x.starters_total, x.teams_with_id
 FROM l LEFT JOIN LATERAL (
   SELECT count(*) AS team_count,
          count(*) FILTER (
              WHERE CASE WHEN jsonb_typeof(team->'startXI')='array'
                    THEN jsonb_array_length(team->'startXI')=11 ELSE false END
          ) AS complete_xi_11_count,
          coalesce(sum(CASE WHEN jsonb_typeof(team->'startXI')='array'
               THEN jsonb_array_length(team->'startXI') ELSE 0 END),0) AS starters_total,
          count(*) FILTER (WHERE team->'team'->>'id' IS NOT NULL) AS teams_with_id
   FROM jsonb_array_elements(
      CASE WHEN jsonb_typeof(l.payload->'response')='array'
         THEN l.payload->'response' ELSE '[]'::jsonb END
   ) AS team
 ) x ON true
)
SELECT json_build_object(
 'kind','lineup_shape', 'rows',count(*),
 'empty_response',count(*) FILTER (WHERE team_count=0),
 'one_team',count(*) FILTER (WHERE team_count=1),
 'two_teams',count(*) FILTER (WHERE team_count=2),
 'full_11x2',count(*) FILTER (WHERE team_count=2 AND complete_xi_11_count=2 AND teams_with_id=2),
 'partial_two_teams',count(*) FILTER (WHERE team_count=2 AND complete_xi_11_count<2),
 'more_than_two_teams',count(*) FILTER (WHERE team_count>2),
 'get_marker_lineups',count(*) FILTER (WHERE payload->>'get'='fixtures/lineups'),
 'nonempty_created_pre_kickoff',count(*) FILTER (
     WHERE starters_total>0 AND created_at<start_timestamp),
 'full_11x2_current_fetched_pre_kickoff',count(*) FILTER (
     WHERE team_count=2 AND complete_xi_11_count=2 AND teams_with_id=2
       AND fetched_at<start_timestamp),
 'full_11x2_created_pre_fetched_post',count(*) FILTER (
     WHERE team_count=2 AND complete_xi_11_count=2 AND teams_with_id=2
       AND created_at<start_timestamp AND fetched_at>=start_timestamp)
)::text FROM shaped;
"""


def snapshot_sql(table: str, cols: list[str], days: int = DAYS) -> tuple[str, str]:
    """Generate bounded descriptive snapshot coverage, conditional on actual schema.

    We never use created_at as an authoritative capture timestamp.
    """
    if not (table.startswith('predictions_apifootball') and
            table in SNAPSHOT_NAMES):
        raise ValueError('Unknown snapshot table')
    assert isinstance(days, int) and 1 <= days <= 30
    capture = next((x for x in CANDIDATE_CAPTURE_COLUMNS if x in cols), None)
    if not capture:
        return '', 'NO_IMMUTABLE_CAPTURE_COLUMN_CONFIRMED'
    quoted_t = p0.ident(table)
    quoted_capture = p0.ident(capture)
    has_match = 'match_id' in cols
    match_sql = ', COUNT(DISTINCT s.match_id) AS unique_matches' if has_match else ''
    join = ('LEFT JOIN public.football_match m ON m.id=s.match_id'
            if has_match else '')
    temporal = (f""", COUNT(*) FILTER (WHERE s.{quoted_capture} < m.start_timestamp) AS before_kickoff,
 COUNT(*) FILTER (WHERE s.{quoted_capture} <= m.start_timestamp-interval '24 hours') AS at_t24,
 COUNT(*) FILTER (WHERE s.{quoted_capture} <= m.start_timestamp-interval '6 hours') AS at_t6,
 COUNT(*) FILTER (WHERE s.{quoted_capture} <= m.start_timestamp-interval '1 hour') AS at_t1,
 COUNT(*) FILTER (WHERE s.{quoted_capture} >= m.start_timestamp) AS after_kickoff,
 COUNT(DISTINCT s.match_id) FILTER (WHERE s.{quoted_capture} < m.start_timestamp) AS unique_pre_kickoff_matches"""
            if has_match else '')
    sql = f"""
SELECT row_to_json(t)::text FROM (
 SELECT '{table}'::text AS snapshot_table, '{capture}'::text AS capture_column,
 COUNT(*) AS snapshots_14d,
 MIN(s.{quoted_capture}) AS earliest,
 MAX(s.{quoted_capture}) AS latest
 {match_sql}{temporal}
 FROM public.{quoted_t} s {join}
 WHERE s.{quoted_capture} >= now()-interval '{days} days'
   AND s.{quoted_capture} < now()
) t;
"""
    return sql, 'OK'


def shadow_receipt_summary(root: Path) -> dict:
    """Aggregate filenames and non-sensitive metadata, never export payload or PII."""
    shadow = root / 'artifacts/provider_audits/p35_10_prematch_lineup_shadow_v1'
    counts: dict[str, int] = {}
    n = 0
    bad = 0
    for file in sorted(shadow.glob('*/*.receipt.json')):
        if n >= 5000:
            raise RuntimeError('Unexpectedly many shadow receipts; refusing partial audit')
        try:
            r = json.loads(file.read_text())
            status = r.get('lineup_summary', {}).get('status', 'MISSING')
            if not isinstance(status, str) or len(status) > 80:
                status = 'INVALID_STATUS'
            counts[status] = counts.get(status, 0) + 1
        except (OSError, ValueError, TypeError):
            bad += 1
        n += 1
    return {'count': n, 'bad_receipts': bad, 'status_counts': counts,
            'note': 'Receipts are independent HTTP evidence; RAW db get marker is not.'}


def collect(root: Path, days: int = DAYS) -> dict:
    meta = p0.db_metadata()
    report = {'audit': 'P36.1', 'utc': datetime.now(timezone.utc).isoformat(),
              'period_days': days, 'http_requests': 0, 'db_writes': 0,
              'quota_debits': 0, 'results': {},
              'shadow_receipts': shadow_receipt_summary(root)}
    required = {'football_match': {'id','start_timestamp'},
                'football_rawmatchdata': {'match_id','data_type','data','provider','created_at','fetched_at'}}
    mismatch = {t: sorted(v - set(meta.get(t, []))) for t,v in required.items()
                if v - set(meta.get(t, []))}
    if mismatch:
        report['results']['raw'] = {'status': 'SCHEMA_MISMATCH', 'missing': mismatch}
    else:
        report['results']['raw'] = {
            'status': 'OK',
            'lifecycle': p0.db_json(raw_lifecycle_sql(days)),
            'lineup_shapes': p0.db_json(lineup_shape_sql(days)),
            'warning': 'Mutable fetched_at and created_at do not prove payload was already present at either timestamp',
        }
    report['results']['snapshots'] = []
    for table in SNAPSHOT_NAMES:
        cols = meta.get(table)
        if cols is None:
            report['results']['snapshots'].append({'table': table, 'status': 'TABLE_ABSENT'})
            continue
        query, status = snapshot_sql(table, cols, days)
        if status != 'OK':
            report['results']['snapshots'].append({'table': table, 'status': status,
                'columns': [x for x in CANDIDATE_CAPTURE_COLUMNS if x in cols]})
            continue
        try:
            rows = p0.db_json(query)
            report['results']['snapshots'].append({'table':table,'status':'OK',
                                                 'summary': rows[0] if len(rows)==1 else rows})
        except Exception as exc:
            report['results']['snapshots'].append({'table':table,'status':'ERROR',
                                                 'reason':str(exc)[:400]})
    return report


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument('--report', default=None)
    ap.add_argument('--days', type=int, default=DAYS)
    args = ap.parse_args(argv)
    root = p0.root_from_script(Path(__file__))
    if Path.cwd().resolve() != root:
        raise SystemExit('Run from project root')
    if args.days < 1 or args.days > 30:
        raise SystemExit('Only 1 to 30 days allowed')
    report = collect(root, args.days)
    print('===== P36.1 API-FOOTBALL DEEP FORENSIC =====')
    print('UTC:', report['utc'], 'WINDOW_DAYS:', args.days)
    r = report['results']['raw']
    print('RAW_AUDIT:', r['status'])
    if r['status'] == 'OK':
        for item in r['lifecycle']:
            print('RAW_LIFECYCLE:', json.dumps(item, ensure_ascii=False, sort_keys=True))
        for item in r['lineup_shapes']:
            print('LINEUP_SHAPES:', json.dumps(item, ensure_ascii=False, sort_keys=True))
    else:
        print('MISSING_FIELDS:', r.get('missing'))
    for item in report['results']['snapshots']:
        print('SNAPSHOT:', json.dumps(item, ensure_ascii=False, sort_keys=True))
    print('SHADOW_RECEIPTS:', json.dumps(report['shadow_receipts'], sort_keys=True))
    print('NOTE: created_at/fetched_at are not historical proof of payload availability')
    print('HTTP 0 / DB WRITE 0 / QUOTA CHARGE 0 / NO MODEL/PRODUCT CHANGE')
    if args.report:
        path = Path(args.report)
        if not path.is_absolute():
            path = root / path
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(report, ensure_ascii=False, indent=2, sort_keys=True, default=str) + '\n')
        print('REPORT:', path)


if __name__ == '__main__':
    main()
