#!/usr/bin/env python3
"""LFA P33.10: compare frozen LFA identities to canonical production fixtures.

Reads frozen P0/P32/P33; uses a separate sudo/postgres psql transaction
with READ ONLY. Does NOT connect the LFA shadow user to production, does not
export a production DB snapshot, and never creates mappings or changes RAW.

Run from project root with:
  PYTHONPATH="$PWD:$PWD/scripts/provider_audits" python -B \
    scripts/provider_audits/lfa_p33_10_production_readonly_crossmatch.py
"""
from __future__ import annotations

from collections import Counter
from datetime import datetime, timezone
from hashlib import sha256
import json
import os
from pathlib import Path
import re
import subprocess

from lfa_p33_6_crossprovider_forensic import (
    as_utc, day_alignment, find_candidates, load_frozen_sources, name_field,
)

DB_NAME = 'football_predictor'
MAX_CANONICAL_ROWS = 12000
MAX_ID_ROWS_PER_TABLE = 200
MAX_EXAMPLES = 15
TIMEOUT_SECONDS = 90


def identifier(value):
    if not re.fullmatch(r'[a-zA-Z_][a-zA-Z0-9_]*', value):
        raise ValueError('Unsafe database identifier')
    return '"' + value + '"'


def quote_literal(value):
    if not re.fullmatch(r'[a-zA-Z0-9_-]{1,128}', value):
        raise ValueError('Unsafe or malformed frozen provider ID')
    return "'" + value + "'"


def psql_json_rows(select_sql):
    sql = f"""
BEGIN READ ONLY;
SET LOCAL statement_timeout = '45000ms';
SET LOCAL lock_timeout = '3000ms';
SET LOCAL search_path = public;
SELECT json_build_object(
  '_p33_database', current_database(),
  '_p33_readonly', current_setting('transaction_read_only')
)::text;
{select_sql}
ROLLBACK;
"""
    proc = subprocess.run(
        ['sudo', '-u', 'postgres', 'psql', '-X', '-q', '-A', '-t',
         '-v', 'ON_ERROR_STOP=1', '-d', DB_NAME],
        input=sql, capture_output=True, text=True,
        timeout=TIMEOUT_SECONDS, check=False,
    )
    if proc.returncode != 0:
        raise RuntimeError('READ ONLY SQL failed: ' + proc.stderr[-1500:])
    rows = []
    for line in proc.stdout.splitlines():
        if line.strip():
            row = json.loads(line)
            if not isinstance(row, dict):
                raise RuntimeError('Unexpected SQL result')
            rows.append(row)
    if not rows or rows[0] != {'_p33_database': DB_NAME, '_p33_readonly': 'on'}:
        raise RuntimeError('Production SQL read-only preflight did not confirm DB/mode')
    return rows[1:]


def query_sql(model_tables, ids):
    """Return small, bounded SELECT statements; table/column IDs are validated."""
    names = sorted(ids)
    if not names or len(names) > 60:
        raise ValueError('Unexpected target count')
    id_list = ','.join(quote_literal(x) for x in names)

    match = identifier(model_tables['match'])
    team = identifier(model_tables['team'])
    tournament = identifier(model_tables['tournament'])
    hf = identifier(model_tables['team_name'])
    tf = model_tables['tournament_name']
    tn = 'NULL::text' if tf is None else 't.' + identifier(tf) + '::text'
    external = identifier(model_tables['external'])
    link = identifier(model_tables['link'])

    sql_matches = f"""
SELECT json_build_object(
  'match_id', m.id,
  'kickoff_utc', m.start_timestamp,
  'home', h.{hf},
  'away', a.{hf},
  'league', {tn},
  'home_team_id', m.home_team_id,
  'away_team_id', m.away_team_id,
  'tournament_id', m.tournament_id
)::text
FROM public.{match} m
LEFT JOIN public.{team} h ON h.id = m.home_team_id
LEFT JOIN public.{team} a ON a.id = m.away_team_id
LEFT JOIN public.{tournament} t ON t.id = m.tournament_id
WHERE m.start_timestamp >= TIMESTAMPTZ '2026-10-08 00:00:00+00'
  AND m.start_timestamp < TIMESTAMPTZ '2026-10-12 00:00:00+00'
ORDER BY m.start_timestamp, m.id
LIMIT {MAX_CANONICAL_ROWS + 1};
"""
    sql_external = f"""
SELECT json_build_object(
  'provider', e.provider, 'external_id', e.external_id, 'match_id', e.match_id
)::text
FROM public.{external} e
WHERE e.external_id IN ({id_list})
ORDER BY e.external_id, e.provider
LIMIT {MAX_ID_ROWS_PER_TABLE + 1};
"""
    sql_link = f"""
SELECT json_build_object(
  'provider', p.provider_id, 'external_match_id', p.external_match_id,
  'match_id', p.match_id,
  'source_kickoff', p.source_kickoff
)::text
FROM public.{link} p
WHERE p.external_match_id IN ({id_list})
ORDER BY p.external_match_id, p.provider_id
LIMIT {MAX_ID_ROWS_PER_TABLE + 1};
"""
    return sql_matches, sql_external, sql_link


def classify_conflicts(shared, names_candidates):
    result = Counter()
    detail = {}
    for mid in shared:
        choices = names_candidates.get(mid, [])
        aligned = [x for x in choices if x['temporal_alignment'].startswith('CLOCK_ALIGNS_')]
        if len(choices) == 1 and len(aligned) == 1:
            outcome = 'SINGLE_TEXT_CLOCK_CANDIDATE_' + aligned[0]['temporal_alignment'][-10:]
        elif not choices:
            outcome = 'NO_NAME_CLOCK_CANDIDATE'
        elif not aligned:
            outcome = 'CANDIDATES_NONE_ALIGNED'
        else:
            outcome = 'AMBIGUOUS_MULTIPLE_CANDIDATES'
        result[outcome] += 1
        detail[mid] = {'classification': outcome, 'candidates': choices[:3]}
    return dict(result), detail


def main():
    import lfa_p32_prematch_prospective_probe as p32
    import lfa_p33_offline_preflight as p33

    p32.frozen_source_check()
    p33.verify_p32(p32, p32.p30)
    report_path, targets, shared, prospective = load_frozen_sources(p32, p33)

    # Django is loaded for metadata ONLY. Its default DB stays the LFA shadow.
    os.environ.setdefault('DJANGO_SETTINGS_MODULE', 'config.settings')
    import django
    django.setup()
    from django.apps import apps
    from django.db import connections

    assert connections['default'].settings_dict['NAME'] == 'magicscore_lfa_shadow', \
        'Refusing unexpected Django database configuration'
    Match = apps.get_model('football', 'Match')
    Team = apps.get_model('football', 'Team')
    Tournament = Match._meta.get_field('tournament').related_model
    External = apps.get_model('football', 'ExternalMatchId')
    Link = apps.get_model('provider_data', 'ProviderMatchLink')
    if not isinstance(Match._meta.get_field('start_timestamp'), __import__('django.db.models', fromlist=['DateTimeField']).DateTimeField):
        raise RuntimeError('Expected DateTimeField for canonical kickoff')
    tname = name_field(Team)
    if not tname:
        raise RuntimeError('No name field on Team; refusing name matching')
    model_tables = {
        'match': Match._meta.db_table,
        'team': Team._meta.db_table,
        'tournament': Tournament._meta.db_table,
        'team_name': tname,
        'tournament_name': name_field(Tournament),
        'external': External._meta.db_table,
        'link': Link._meta.db_table,
    }
    sqls = query_sql(model_tables, targets)
    rows = psql_json_rows(sqls[0])
    if len(rows) > MAX_CANONICAL_ROWS:
        raise RuntimeError('Canonical row cap hit; no incomplete evidence reported')
    external_rows = psql_json_rows(sqls[1])
    link_rows = psql_json_rows(sqls[2])
    if len(external_rows) > MAX_ID_ROWS_PER_TABLE or len(link_rows) > MAX_ID_ROWS_PER_TABLE:
        raise RuntimeError('Direct ID row cap hit')

    canonical = []
    for r in rows:
        stamp = r['kickoff_utc']
        if not isinstance(stamp, str):
            raise RuntimeError('Unexpected canonical kickoff type')
        parsed = datetime.fromisoformat(stamp.replace('Z', '+00:00'))
        utc = as_utc(parsed)
        if utc is None:
            raise RuntimeError('Naive canonical kickoff')
        canonical.append({
            'match_id': r['match_id'], 'kickoff_utc': utc.isoformat(),
            'date_dt': utc, 'home': r['home'] or '', 'away': r['away'] or '',
            'league': r['league'] or '',
        })
    candidates = find_candidates(targets, canonical)
    classifications, details = classify_conflicts(shared, candidates)
    # Exact ID hit is only evidence if its provider identity is verified.
    # We never infer LFA identity just from a matching external ID string.
    exact_ids = Counter(str(x.get('provider')) for x in external_rows + link_rows)
    output = {
        'protocol': 'LFA_P33_10_PRODUCTION_READ_ONLY_CROSSMATCH',
        'generated_at_utc': datetime.now(timezone.utc).isoformat(),
        'frozen_p33_inventory_sha256': sha256(report_path.read_bytes()).hexdigest(),
        'production_database': DB_NAME,
        'shadow_db_unchanged': 'magicscore_lfa_shadow',
        'canonical_time_window': '[2026-10-08, 2026-10-12) UTC',
        'canonical_rows_scanned': len(canonical),
        'overlap_lfa_ids': len(shared),
        'prospective_lfa_ids': len(prospective),
        'unique_targets': len(targets),
        'direct_external_hits': external_rows,
        'direct_link_hits': link_rows,
        'direct_hit_provider_counts_unverified': dict(exact_ids),
        'overlap_evidence_counts': classifications,
        'overlap_evidence': details,
        'prospective_evidence': {x['lfa_id']: candidates.get(x['lfa_id'], [])
                                 for x in prospective},
        'p32_evidence': candidates.get(p32.TARGET['lfa_id'], []),
        'interpretation': 'Name/clock matches are forensic candidates, NOT confirmed LFA identity mappings',
        'restrictions': ['HTTP 0', 'PRODUCTION PostgreSQL READ ONLY', 'DB WRITES 0',
                         'RAW UNCHANGED', 'MODEL 0', 'PRODUCT 0', 'NO_MAPPING_PROMOTION'],
    }
    dest = p32.RUN.parent / 'p33_crossprovider_forensic_v1' / 'p33_10_production_readonly_report_v1.json'
    # A crash or partial result must never overwrite an existing forensic report.
    if dest.exists():
        raise RuntimeError('Immutable report already exists: ' + str(dest))
    dest.parent.mkdir(parents=True, exist_ok=True)
    p32.p30.write_once(dest, output)

    print('===== LFA P33.10 / MAIN PRODUCTION READ ONLY =====')
    print('Canonical scanned:', len(canonical))
    print('Targets:', len(targets), 'calendar overlaps:', len(shared), 'prospective:', len(prospective))
    print('Exact external hits:', len(external_rows))
    print('Exact provider link hits:', len(link_rows))
    print('Exact hit provider labels (UNVERIFIED):', dict(exact_ids))
    print('Overlap evidence:', classifications)
    print('Prospective with candidates:', sum(bool(candidates.get(x['lfa_id'])) for x in prospective), '/', len(prospective))
    for mid in shared[:MAX_EXAMPLES]:
        print('EXAMPLE', mid, targets[mid]['home'], '-', targets[mid]['away'],
              details[mid]['classification'], json.dumps(details[mid]['candidates'][:1], ensure_ascii=False, default=str))
    print('P32 candidates:', json.dumps(output['p32_evidence'][:2], ensure_ascii=False, default=str))
    print('IMMUTABLE REPORT:', dest)
    print('HTTP 0 / PRODUCTION READ ONLY / DB WRITES 0 / RAW UNCHANGED / PRODUCT 0')


if __name__ == '__main__':
    main()
