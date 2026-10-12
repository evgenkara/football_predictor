#!/usr/bin/env python3
"""P36.5: evidence gate for V091/V092 statistics, SHADOW ONLY.

One bounded READ ONLY Postgres query via P36.0 db_json. Does not import
Django, alter frozen model code, contact API-Football, or change DB/ledger.
Current mutable-table timestamps are a conservative compatibility signal,
never proof that an immutable historical version existed at the cutoff.
"""
from __future__ import annotations

import argparse
from datetime import datetime, timezone
import json
from pathlib import Path

import p36_api_football_full_audit as p0

LABELS_DAYS = (('D1', 1), ('D3', 3), ('D7', 7))
WINDOW_DAYS = 30
SCHEMA = {
    'football_match': {'id', 'status', 'start_timestamp', 'updated_at'},
    'football_matchstatistics': {'id', 'match_id', 'provider', 'raw_source_id', 'created_at', 'updated_at'},
    'football_rawmatchdata': {'id', 'created_at', 'fetched_at'},
}


def required_schema():
    rows = p0.db_json("""
SELECT json_build_object('table',table_name,'column',column_name)::text
FROM information_schema.columns
WHERE table_schema='public'
 AND table_name IN ('football_match','football_matchstatistics','football_rawmatchdata')
ORDER BY table_name, ordinal_position;
""")
    actual = {}
    for row in rows:
        actual.setdefault(row['table'], set()).add(row['column'])
    missing = {tbl: sorted(columns - actual.get(tbl, set()))
               for tbl, columns in SCHEMA.items() if columns - actual.get(tbl, set())}
    if missing:
        raise RuntimeError(f'SCHEMA MISMATCH; FAIL CLOSED: {missing}')


def sql_query():
    labels = ', '.join(f"('{label}', now() - interval '{days} days')"
                       for label, days in LABELS_DAYS)
    max_days = WINDOW_DAYS + max(days for _, days in LABELS_DAYS) + 1
    return f"""
WITH cutoffs(label, as_of) AS (
 VALUES {labels}
), history AS MATERIALIZED (
 SELECT m.id AS match_id, m.start_timestamp AS kickoff,
        m.updated_at AS match_updated, m.status,
        s.id AS stats_id, s.created_at AS stats_created,
        s.updated_at AS stats_updated,
        r.created_at AS raw_created, r.fetched_at AS raw_fetched
 FROM public.football_match m
 JOIN public.football_matchstatistics s
   ON s.match_id=m.id AND s.provider='api_football'
 LEFT JOIN public.football_rawmatchdata r ON r.id=s.raw_source_id
 WHERE m.start_timestamp >= now() - interval '{max_days} days'
   AND m.start_timestamp < now()
   AND m.status='finished'
), samples AS MATERIALIZED (
 SELECT c.label, c.as_of, h.*,
  (h.stats_created < c.as_of) AS stats_created_pre,
  (h.stats_updated < c.as_of) AS stats_unmodified_since,
  (h.raw_created < c.as_of) AS raw_created_pre,
  (h.raw_fetched < c.as_of) AS raw_last_fetch_pre,
  (h.match_updated < c.as_of) AS match_unmodified_since
 FROM cutoffs c JOIN history h
 ON h.kickoff >= c.as_of - interval '{WINDOW_DAYS} days'
 AND h.kickoff < c.as_of
)
SELECT json_build_object(
 'label',label,'cutoff_utc',min(as_of),
 'window_days',{WINDOW_DAYS},
 'finished_now_match_rows',count(*),
 'unique_matches',count(DISTINCT match_id),
 'stats_created_before_cutoff',count(*) FILTER (WHERE stats_created_pre),
 'stats_created_pre_modified_after',count(*) FILTER
  (WHERE stats_created_pre AND NOT stats_unmodified_since),
 'raw_created_before_cutoff',count(*) FILTER (WHERE raw_created_pre),
 'raw_created_pre_fetched_after',count(*) FILTER
  (WHERE raw_created_pre AND NOT raw_last_fetch_pre),
 'raw_latest_before_cutoff',count(*) FILTER (WHERE raw_last_fetch_pre),
 'match_last_update_before_cutoff',count(*) FILTER (WHERE match_unmodified_since),
 'all_mutable_timestamps_pre_cutoff',count(*) FILTER
  (WHERE stats_created_pre AND stats_unmodified_since
    AND raw_created_pre AND raw_last_fetch_pre AND match_unmodified_since),
 'missing_raw_link',count(*) FILTER (WHERE raw_created IS NULL)
)::text
FROM samples GROUP BY label ORDER BY label;
"""


def report(rows):
    by_label = {r['label']: r for r in rows}
    expected = {label for label, _ in LABELS_DAYS}
    if set(by_label) != expected or len(rows) != len(expected):
        raise RuntimeError('Incomplete cutoff results; refusing partial report')
    for item in rows:
        n = item['finished_now_match_rows']
        good = item['all_mutable_timestamps_pre_cutoff']
        if type(n) is not int or type(good) is not int or not 0 <= good <= n:
            raise RuntimeError('Invalid SQL counts')
    return {
        'kind': 'P36_5_STATS_METADATA_CAUSAL_SHADOW',
        'generated_at_utc': datetime.now(timezone.utc).isoformat(),
        'cutoffs': sorted(rows, key=lambda r: r['label']),
        'interpretation': (
            'A row whose current mutable timestamps predate an as_of date is only '
            'METADATA_COMPATIBLE, not IMMUTABLY_PROVEN. Rows with a post-cutoff '
            'created/updated/fetched timestamp must not be used as evidence '
            'of the present stored payload at that earlier time. Current '
            'finished status is NOT a historical status snapshot.'
        ),
        'action': 'SHADOW_ONLY_NO_FROZEN_MODEL_CHANGES',
    }


def main(argv=None):
    parser = argparse.ArgumentParser()
    parser.add_argument('--report', type=Path)
    args = parser.parse_args(argv)
    required_schema()
    out = report(p0.db_json(sql_query()))
    print('===== P36.5 CAUSAL STATISTICS SHADOW GATE =====')
    print('CURRENT_STATUS IS NOT POINT-IN-TIME STATUS')
    for x in out['cutoffs']:
        print(x['label'], 'AS_OF', x['cutoff_utc'],
              'FINISHED_NOW', x['finished_now_match_rows'],
              'METADATA_COMPATIBLE', x['all_mutable_timestamps_pre_cutoff'],
              'STATS_MODIFIED_AFTER', x['stats_created_pre_modified_after'],
              'RAW_FETCHED_AFTER', x['raw_created_pre_fetched_after'],
              'MISSING_RAW', x['missing_raw_link'])
    print('WARNING: METADATA_COMPATIBLE != IMMUTABLE HISTORICAL PROOF')
    print('HTTP 0 / DB READ ONLY / FROZEN MODELS UNCHANGED')
    if args.report:
        path = args.report
        if path.is_absolute() or '..' in path.parts or len(str(path)) > 240 or path.suffix != '.json' or path.parts[:2] != ('artifacts','provider_audits'):
            raise ValueError('Only relative artifacts/provider_audits/*.json paths allowed')
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(out, indent=2, ensure_ascii=False, default=str) + '\n', encoding='utf-8')
        print('REPORT:', path)


if __name__ == '__main__':
    main()
