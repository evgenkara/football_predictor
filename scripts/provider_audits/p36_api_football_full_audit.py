#!/usr/bin/env python3
"""Magicscore P36.0 — static + recent DB evidence audit of API-Football.

Zero HTTP, no Django boot, no imports of project code, no DB mutation.
DB connection through local sudo -u postgres psql; every query executes in
BEGIN READ ONLY with a statement timeout. The only optional write is the
explicit --report JSON file. No secrets or raw player/fixture JSON exported.

Run from project root:
 python -B scripts/provider_audits/p36_api_football_full_audit.py \
   --report artifacts/provider_audits/p36_api_football_full_audit.json
"""
from __future__ import annotations

import argparse
import ast
from collections import Counter, defaultdict
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import re
import subprocess
import sys

PROJECT_SUBDIRS = ('data_collector', 'football', 'predictions', 'provider_data',
                   'scripts', 'config', 'web')
SKIP_COMPONENTS = {'.git', '.venv', 'venv', 'node_modules', '__pycache__',
                   'artifacts', 'logs', 'cache', 'staticfiles', 'migrations',
                   'tests_fixtures', 'build', 'dist'}
CODE_MAX_FILES = 6000
CODE_MAX_BYTES = 600_000
SQL_TIMEOUT_S = 30
PSQL_TIMEOUT_S = 150
TARGET_ENDPOINTS = (
    'status', 'countries', 'leagues', 'teams', 'teams/statistics', 'venues',
    'standings', 'fixtures', 'fixtures/rounds', 'fixtures/headtohead',
    'fixtures/statistics', 'fixtures/events', 'fixtures/lineups',
    'fixtures/players', 'injuries', 'predictions', 'players', 'players/squads',
    'players/seasons', 'players/topscorers', 'players/topassists',
    'players/topyellowcards', 'players/topredcards', 'transfers',
    'sidelined', 'coachs', 'trophies', 'odds', 'odds/live', 'odds/bets',
    'odds/bookmakers', 'odds/mapping', 'odds/live/bets',
)
RISK_REGEX = {
    'raw_update_or_create': r'RawMatchData\s*\.\s*objects\s*\.\s*update_or_create\s*\(',
    'raw_get_or_create': r'RawMatchData\s*\.\s*objects\s*\.\s*get_or_create\s*\(',
    'raw_bulk_create': r'RawMatchData\s*\.\s*objects\s*\.\s*bulk_create\s*\(',
    'synthetic_response_envelope': r'_subresource_envelope\s*\(',
    'empty_lineups_fallback': r'(?:row\.get\(\s*[\'\"]lineups[\'\"]\s*\)\s*or\s*\[\])',
    'raw_fetched_auto_now': r'fetched_at\s*=\s*models\.DateTimeField\s*\(\s*auto_now\s*=\s*True',
    'api_cache_enabled': r'use_cache\s*=\s*True',
    'api_cache_disabled': r'use_cache\s*=\s*False',
    'api_quota_charge': r'\bquota\.charge\s*\(',
    'api_before_request': r'\bbefore_request\s*=',
    'raw_snapshot_create': r'ProviderRawSnapshot\s*\.\s*objects\s*\.\s*(?:create|bulk_create|update_or_create)\s*\(',
}


def root_from_script(script_path: Path) -> Path:
    root = script_path.resolve().parents[2]
    if not (root / 'data_collector').is_dir() or not (root / 'football').is_dir():
        raise RuntimeError('Install script under <project>/scripts/provider_audits/')
    return root


def code_files(root: Path):
    count = 0
    for subdir in PROJECT_SUBDIRS:
        base = root / subdir
        if not base.exists():
            continue
        for dirpath, dirs, files in os.walk(base):
            dirs[:] = sorted(d for d in dirs if d not in SKIP_COMPONENTS)
            for name in sorted(files):
                if not name.endswith('.py'):
                    continue
                path = Path(dirpath) / name
                if path.stat().st_size > CODE_MAX_BYTES:
                    continue
                count += 1
                if count > CODE_MAX_FILES:
                    raise RuntimeError('Static file limit exceeded; report incomplete')
                yield path


def literal(node):
    if isinstance(node, ast.Constant) and isinstance(node.value, str):
        return node.value
    return None


def method_name(call: ast.Call) -> str | None:
    if isinstance(call.func, ast.Attribute):
        return call.func.attr
    if isinstance(call.func, ast.Name):
        return call.func.id
    return None


def scan_python(root: Path):
    endpoint_usages = defaultdict(list)
    defined_methods = defaultdict(list)
    callsites = defaultdict(list)
    risks = defaultdict(list)
    static_errors = []
    files_scanned = 0
    http_files = set()
    for path in code_files(root):
        relative = path.relative_to(root).as_posix()
        content = path.read_text(encoding='utf-8', errors='replace')
        files_scanned += 1
        try:
            tree = ast.parse(content, filename=relative)
        except SyntaxError as exc:
            static_errors.append(f'{relative}:{exc.lineno}:SyntaxError')
            continue
        if ('api_football' in relative or 'api_football' in content or
                'ApiFootballClient' in content or 'API_FOOTBALL_' in content):
            http_files.add(relative)
        for node in ast.walk(tree):
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                if 'api_football/client.py' in relative:
                    defined_methods[node.name].append(f'{relative}:{node.lineno}')
            if isinstance(node, ast.Call):
                name = method_name(node)
                if not name:
                    continue
                if name in ('get', 'request') and node.args and isinstance(node.func, ast.Attribute):
                    receiver = node.func.value
                    # Exclude ordinary dict.get("status"/"odds") and requests.get(...).
                    # This is static evidence only: aliases and dynamic endpoint builders
                    # require a follow-up call-path audit.
                    direct = (isinstance(receiver, ast.Name) and receiver.id in
                              ('client', 'api_client', 'api_football_client'))
                    api_wrapper = (relative == 'data_collector/api_football/client.py'
                                   and isinstance(receiver, ast.Name) and receiver.id == 'self')
                    collector_client = (isinstance(receiver, ast.Attribute)
                                        and receiver.attr == 'client'
                                        and isinstance(receiver.value, ast.Name)
                                        and receiver.value.id == 'self'
                                        and relative.startswith('data_collector/'))
                    if direct or api_wrapper or collector_client:
                        endpoint = literal(node.args[0])
                        if endpoint in TARGET_ENDPOINTS:
                            endpoint_usages[endpoint].append(f'{relative}:{node.lineno}')
                if name.startswith(('get_', 'fetch_', 'collect_')):
                    callsites[name].append(f'{relative}:{node.lineno}')
        if relative.startswith('data_collector/') or relative.startswith('football/') or relative.startswith('provider_data/'):
            for risk, pat in RISK_REGEX.items():
                for match in re.finditer(pat, content, flags=re.MULTILINE):
                    ln = content.count('\n', 0, match.start()) + 1
                    risks[risk].append(f'{relative}:{ln}')
    client_methods = {k: v for k, v in sorted(defined_methods.items())
                      if not k.startswith('__')}
    wrappers = []
    for method, locations in client_methods.items():
        calls = sorted(set(callsites.get(method, [])) - set(locations))
        if method.startswith('get_'):
            wrappers.append({'method': method, 'defined_at': locations,
                             'static_callers': calls[:100],
                             'static_caller_count': len(calls),
                             'note': 'NO_STATIC_CALLERS_FOUND' if not calls else 'CALLERS_FOUND'})
    target = []
    for ep in TARGET_ENDPOINTS:
        locations = sorted(set(endpoint_usages.get(ep, [])))
        target.append({'endpoint': ep, 'literal_calls': len(locations),
                       'locations': locations[:50],
                       'state': 'STATIC_LITERAL_CALL_FOUND' if locations else 'NO_STATIC_LITERAL_CALL_FOUND'})
    return {'python_files_scanned': files_scanned,
            'code_files_referencing_provider': len(http_files),
            'parse_errors': static_errors[:100],
            'endpoint_static_evidence': target,
            'client_wrappers': wrappers,
            'risk_markers': {k: v[:60] for k, v in sorted(risks.items())}}


def scan_runtime_configs(root: Path):
    result = []
    for directory in ('scripts', 'deploy', 'systemd', 'config'):
        base = root / directory
        if not base.exists():
            continue
        for dirpath, dirs, files in os.walk(base):
            dirs[:] = sorted(x for x in dirs if x not in SKIP_COMPONENTS)
            for name in files:
                if Path(name).suffix not in ('.sh', '.service', '.timer', '.conf'):
                    continue
                p = Path(dirpath) / name
                if p.stat().st_size > 200000:
                    continue
                text = p.read_text(encoding='utf-8', errors='replace')
                if re.search(r'api_football|API_FOOTBALL|match_center', text, re.I):
                    result.append(p.relative_to(root).as_posix())
    return sorted(set(result))[:250]


def quotas(root: Path):
    p = root / 'scripts/api_football_quota_policy.sh'
    info = {'policy_file_present': p.is_file(), 'budgets': None,
            'budget_sum': None, 'ledger_present': False, 'ledger_day': None,
            'ledger_remaining': None, 'used_by_consumer': None}
    if p.is_file():
        code = p.read_text(encoding='utf-8')
        match = re.search(r'API_FOOTBALL_QUOTA_BUDGETS\s*=\s*[\'\"](\{[^\n]*\})[\'\"]', code)
        if match:
            limits = json.loads(match.group(1))
            if not isinstance(limits, dict) or any(type(v) is not int or v < 0 for v in limits.values()):
                raise ValueError('Bad quota policy')
            info['budgets'] = limits
            info['budget_sum'] = sum(limits.values())
    # Read exact canonical path, regardless of the current shell's $PROJECT.
    ledger = root / 'logs/api_football_quota.json'
    if ledger.is_file():
        state = json.loads(ledger.read_text())
        info['ledger_present'] = True
        info['ledger_day'] = state.get('day')
        info['ledger_remaining'] = state.get('remaining')
        info['used_by_consumer'] = state.get('used')
        info['ledger_current_utc_day'] = state.get('day') == datetime.now(timezone.utc).date().isoformat()
    return info


def ident(value):
    if not re.fullmatch(r'[a-z_][a-z0-9_]*', value):
        raise ValueError('Invalid database identifier')
    return '"' + value + '"'


def db_json(sql: str, db: str = 'football_predictor') -> list[dict]:
    # The injected statements are hard-coded or built from information_schema identifiers.
    # Always ensure a separate read-only transaction on the server.
    header = """BEGIN READ ONLY;
SET LOCAL search_path=public;
SET LOCAL statement_timeout='30000ms';
SET LOCAL lock_timeout='3000ms';
SELECT json_build_object('__db',current_database(),'__ro',current_setting('transaction_read_only'))::text;
"""
    proc = subprocess.run(
        ['sudo','-u','postgres','psql','-X','-q','-A','-t','-v','ON_ERROR_STOP=1', '-d',db],
        input=header + sql + '\nROLLBACK;\n', text=True,
        capture_output=True, timeout=PSQL_TIMEOUT_S, check=False)
    if proc.returncode:
        raise RuntimeError('READ-ONLY DB ERROR: ' + proc.stderr.strip()[-1200:])
    rows = [json.loads(line) for line in proc.stdout.splitlines() if line.strip()]
    if not rows or rows[0] != {'__db': db, '__ro': 'on'}:
        raise RuntimeError('Read-only database gate failed')
    return rows[1:]


def db_metadata():
    rows = db_json("""
SELECT json_build_object('table', table_name, 'column', column_name)::text
FROM information_schema.columns
WHERE table_schema='public'
 AND (
    table_name IN ('football_match','football_tournament','football_externalmatchid',
                   'football_rawmatchdata','football_externalteamid')
    OR table_name LIKE '%apifootball%'
    OR table_name LIKE '%oddssnapshot%'
    OR table_name LIKE '%providerrawsnapshot%'
    OR table_name LIKE '%lineupobservation%'
    OR table_name LIKE '%injur%'
 )
ORDER BY table_name, ordinal_position;
""")
    columns = defaultdict(set)
    for row in rows:
        columns[row['table']].add(row['column'])
    return {k: sorted(v) for k, v in sorted(columns.items())}


def db_coverage(columns):
    needed = {'football_match': {'id', 'start_timestamp', 'tournament_id'},
              'football_externalmatchid': {'match_id', 'provider', 'external_id'},
              'football_rawmatchdata': {'match_id', 'provider', 'data_type', 'fetched_at', 'data'}}
    missing = {table: sorted(req - set(columns.get(table, [])))
               for table, req in needed.items() if req - set(columns.get(table, []))}
    if missing:
        return {'status': 'SCHEMA_MISMATCH', 'missing': missing}
    # All aggregates are bounded by the match kickoff window, not all 1.5M matches.
    # Avoid exporting any fixture contents, team names, player data or secrets.
    sql = """
WITH cohort AS MATERIALIZED (
 SELECT id, tournament_id, start_timestamp
 FROM public.football_match
 WHERE start_timestamp >= now() - interval '14 days'
   AND start_timestamp < now()
),
api_links AS MATERIALIZED (
 SELECT e.match_id FROM public.football_externalmatchid e
 JOIN cohort c ON c.id=e.match_id WHERE e.provider='api_football'
),
raw_scope AS MATERIALIZED (
 SELECT r.match_id, r.data_type, r.fetched_at, r.created_at,
        r.data::jsonb AS payload, c.start_timestamp
 FROM public.football_rawmatchdata r JOIN cohort c ON c.id=r.match_id
 WHERE r.provider='api_football'
)
SELECT json_build_object('type','cohort',
 'finished_14d', (SELECT count(*) FROM cohort),
 'api_match_links_14d', (SELECT count(DISTINCT match_id) FROM api_links),
 'raw_rows_14d', (SELECT count(*) FROM raw_scope))::text;
WITH cohort AS MATERIALIZED (
 SELECT id, start_timestamp FROM public.football_match
 WHERE start_timestamp >= now() - interval '14 days' AND start_timestamp < now()
), raw_scope AS MATERIALIZED (
 SELECT r.data_type, r.fetched_at, r.created_at, r.data::jsonb AS payload, c.start_timestamp
 FROM public.football_rawmatchdata r JOIN cohort c ON c.id=r.match_id
 WHERE r.provider='api_football'
)
SELECT json_build_object('type','raw_by_type', 'data_type', data_type,
 'rows', count(*),
 'response_empty', count(*) FILTER (WHERE CASE WHEN jsonb_typeof(payload->'response')='array'
     THEN jsonb_array_length(payload->'response')=0 ELSE false END),
 'response_nonempty', count(*) FILTER (WHERE CASE WHEN jsonb_typeof(payload->'response')='array'
     THEN jsonb_array_length(payload->'response')>0 ELSE false END),
 'response_missing_or_nonarray', count(*) FILTER (WHERE jsonb_typeof(payload->'response') IS DISTINCT FROM 'array'),
 'stored_timestamp_pre_kickoff', count(*) FILTER (WHERE fetched_at<start_timestamp),
 'stored_timestamp_before_t60', count(*) FILTER (WHERE fetched_at<=start_timestamp-interval '60 minutes'),
 'stored_timestamp_before_t30', count(*) FILTER (WHERE fetched_at<=start_timestamp-interval '30 minutes'),
 'stored_timestamp_after_kickoff', count(*) FILTER (WHERE fetched_at>=start_timestamp),
 'stored_fetched_after_created_5min', count(*) FILTER (WHERE fetched_at>created_at+interval '5 minutes'),
 'synthetic_get_fixtures_lineups', count(*) FILTER (WHERE payload->>'get'='fixtures/lineups')
)::text
FROM raw_scope
GROUP BY data_type ORDER BY data_type;
"""
    if 'created_at' not in columns['football_rawmatchdata']:
        sql = sql.replace("'stored_fetched_after_created_5min', count(*) FILTER (WHERE fetched_at>created_at+interval '5 minutes'),", "'stored_fetched_after_created_5min', NULL,")
    out = db_json(sql)
    return {'status': 'OK', 'cohort_window': 'kickoff in [now-14days, now)',
            'notes': ['fetched_at is mutable (auto_now=True) and MUST NOT be interpreted as immutable first-observation timestamp',
                      'fixtures/lineups get marker in synthetic envelope is NOT proof of a standalone HTTP call',
                      '14-day coverage is descriptive, not causal evidence'],
            'cohort': next((x for x in out if x.get('type') == 'cohort'), None),
            'raw_by_type': [x for x in out if x.get('type') == 'raw_by_type']}



def db_league_coverage(columns):
    """Bounded descriptive coverage by tournament for last 14 kickoff days."""
    required = {
        'football_match': {'id', 'tournament_id', 'start_timestamp'},
        'football_externalmatchid': {'match_id', 'provider'},
        'football_rawmatchdata': {'match_id', 'provider', 'data_type', 'data'},
    }
    if any(not req.issubset(set(columns.get(tbl, []))) for tbl, req in required.items()):
        return {'status': 'SKIPPED_SCHEMA'}
    has_tournament = 'football_tournament' in columns and {'id','name'}.issubset(set(columns['football_tournament']))
    tournament_join = 'LEFT JOIN public.football_tournament t ON t.id=m.tournament_id' if has_tournament else ''
    tournament_name = 't.name' if has_tournament else 'NULL::text'
    sql = f"""
WITH c AS MATERIALIZED (
 SELECT m.id, m.tournament_id, {tournament_name} AS tournament_name
 FROM public.football_match m {tournament_join}
 WHERE m.start_timestamp >= now()-interval '14 days'
   AND m.start_timestamp < now()
), links AS MATERIALIZED (
 SELECT DISTINCT e.match_id FROM public.football_externalmatchid e
 JOIN c ON c.id=e.match_id WHERE e.provider='api_football'
), obs AS MATERIALIZED (
 SELECT r.match_id, r.data_type,
   CASE WHEN jsonb_typeof(r.data::jsonb->'response')='array'
   THEN jsonb_array_length(r.data::jsonb->'response') ELSE 0 END AS n
 FROM public.football_rawmatchdata r
 JOIN c ON c.id=r.match_id
 WHERE r.provider='api_football'
)
SELECT json_build_object(
  'tournament_id',c.tournament_id, 'tournament', c.tournament_name,
  'matches', COUNT(DISTINCT c.id),
  'api_links', COUNT(DISTINCT l.match_id),
  'with_lineups_raw', COUNT(DISTINCT o.match_id) FILTER (WHERE o.data_type='lineups'),
  'with_nonempty_lineups_raw', COUNT(DISTINCT o.match_id) FILTER (WHERE o.data_type='lineups' AND o.n>0),
  'with_statistics_raw', COUNT(DISTINCT o.match_id) FILTER (WHERE o.data_type='statistics'),
  'with_nonempty_statistics_raw', COUNT(DISTINCT o.match_id) FILTER (WHERE o.data_type='statistics' AND o.n>0),
  'with_players_raw', COUNT(DISTINCT o.match_id) FILTER (WHERE o.data_type='players'),
  'with_nonempty_players_raw', COUNT(DISTINCT o.match_id) FILTER (WHERE o.data_type='players' AND o.n>0)
)::text
FROM c LEFT JOIN links l ON l.match_id=c.id
LEFT JOIN obs o ON o.match_id=c.id
GROUP BY c.tournament_id,c.tournament_name
ORDER BY COUNT(DISTINCT c.id) DESC, c.tournament_id
LIMIT 25;
"""
    return {'status':'OK', 'top_by_match_volume': db_json(sql)}


def db_snapshot_inventory(columns):
    """Time-bounded inventory of dedicated API Football odds/prediction stores."""
    found = []
    for table, fields in columns.items():
        if 'apifootball' not in table.lower() and 'canonicaloddsquote' not in table.lower():
            continue
        if 'snapshot' not in table.lower() and 'quote' not in table.lower() and 'collectionstate' not in table.lower():
            continue
        if len(found) >= 18:
            break
        timestamp = next((s for s in ('captured_at','collected_at','fetched_at','created_at') if s in fields), None)
        if not timestamp:
            found.append({'table':table,'status':'NO_KNOWN_CAPTURED_TIMESTAMP', 'rows_last_14d':None})
            continue
        table_sql = ident(table)
        time_sql = ident(timestamp)
        q = f"""SELECT json_build_object('table','{table}',
         'timestamp_field','{timestamp}',
         'rows_last_14d',count(*),
         'earliest',min({time_sql}),
         'latest',max({time_sql}))::text
FROM public.{table_sql}
WHERE {time_sql} >= now()-interval '14 days';"""
        try:
            result = db_json(q)
            if len(result) == 1:
                found.append({'status':'OK', **result[0]})
        except RuntimeError as exc:
            found.append({'table':table,'status':'QUERY_FAILED', 'reason':str(exc)[:200]})
    return found


def feature_consumer_references(root):
    """Return probable dataflow entry points, never assert they use a feature."""
    needle = re.compile(r'\b(RawMatchData|ProviderRawSnapshot|MatchStatistics|'
                        r'ApiFootballOddsSnapshot|ApiFootballPredictionSnapshot|'
                        r'ProviderMatchLineupObservation|CanonicalOddsQuote)\b')
    areas = ('football/services/', 'football/research/', 'predictions/',
             'web/', 'data_collector/management/commands/')
    out = defaultdict(list)
    for path in code_files(root):
        rel = path.relative_to(root).as_posix()
        if not rel.startswith(areas):
            continue
        for number, line in enumerate(path.read_text(encoding='utf-8', errors='replace').splitlines(), 1):
            for match in set(needle.findall(line)):
                if len(out[match]) < 100:
                    out[match].append(f'{rel}:{number}')
    return dict(sorted(out.items()))


def classify(static, db):
    findings = []
    risks = static['risk_markers']
    if risks.get('empty_lineups_fallback') and risks.get('synthetic_response_envelope'):
        findings.append({'severity': 'HIGH', 'id': 'P36-01',
                         'issue': 'Lineups from embedded fixtures payload may be replaced by synthetic empty envelopes',
                         'evidence': (risks['empty_lineups_fallback']+risks['synthetic_response_envelope'])[:10],
                         'next': 'Distinguish embedded data from direct /fixtures/lineups HTTP receipts; never treat synthetic get as endpoint provenance'})
    if risks.get('raw_update_or_create') and risks.get('raw_fetched_auto_now'):
        findings.append({'severity': 'HIGH', 'id': 'P36-02',
                         'issue': 'Mutable RawMatchData may destroy original observation time/payload',
                         'evidence': (risks['raw_update_or_create']+risks['raw_fetched_auto_now'])[:10],
                         'next': 'Immutable provider snapshots with captured_at/available_at before using data in causal models'})
    endpoint_map = {x['endpoint']: x for x in static['endpoint_static_evidence']}
    for ep in ('fixtures/players', 'teams/statistics', 'sidelined', 'transfers'):
        if not endpoint_map[ep]['literal_calls']:
            findings.append({'severity': 'RESEARCH', 'id': 'P36-CANDIDATE-' + ep,
                             'issue': f'No static literal invocation found for {ep}; dynamic calls may still exist',
                             'evidence': [], 'next': 'Review endpoint value/coverage and causal availability before adding HTTP calls'})
    for m in static['client_wrappers']:
        if m['method'] == 'get_fixture_lineups' and m['static_caller_count'] == 0:
            findings.append({'severity': 'HIGH', 'id': 'P36-03',
                             'issue': 'API client contains lineups method but no static caller in scanned code',
                             'evidence': m['defined_at'], 'next': 'Compare P35 direct shadow to production polling'})
    if db.get('status') != 'OK':
        findings.append({'severity': 'UNKNOWN', 'id': 'P36-DB',
                         'issue': 'Production DB quantitative audit incomplete',
                         'evidence': [], 'next': 'Resolve metadata/permission issue; do not infer coverage'})
    return findings


def compact_summary(report):
    print('===== MAGICSCORE P36.0 / API-FOOTBALL FULL AUDIT =====')
    print('UTC:', report['generated_at_utc'])
    s = report['static']
    print('PYTHON_FILES:', s['python_files_scanned'], 'PROVIDER_REFS:', s['code_files_referencing_provider'])
    print('SOURCE_PARSE_ERRORS:', len(s['parse_errors']))
    print('ENDPOINT STATIC LITERAL CALLS:')
    for e in s['endpoint_static_evidence']:
        print(f"  {e['endpoint']:<25} {e['literal_calls']:>4}")
    print('API CLIENT WRAPPERS WITHOUT STATIC CALLERS:')
    for m in s['client_wrappers']:
        if not m['static_caller_count']:
            print(' ', m['method'], m['defined_at'][0])
    print('RISK MARKERS:')
    for k, v in s['risk_markers'].items():
        print(f'  {k}: {len(v)}', ', '.join(v[:3]))
    q = report['quota']
    print('QUOTA_POLICY_SUM:', q['budget_sum'], 'LEDGER_DAY:', q['ledger_day'],
          'LEDGER_REMAINING:', q['ledger_remaining'])
    db = report['database']
    print('DATABASE_AUDIT:', db.get('status'))
    if db.get('status') == 'OK':
        print('RECENT_COHORT:', db['cohort'])
        for item in db['raw_by_type']:
            print('RAW', item['data_type'], 'rows=', item['rows'],
                  'nonempty=', item['response_nonempty'],
                  'empty=', item['response_empty'],
                  'pre_kickoff_current_timestamp=', item['stored_timestamp_pre_kickoff'])
    else:
        print('DATABASE_NOTE:', str(db.get('error') or db.get('missing'))[:500])
    if db.get('league_coverage', {}).get('status') == 'OK':
        print('TOP_TOURNAMENTS (match volume / lineup raw nonempty / stats raw nonempty):')
        for x in db['league_coverage']['top_by_match_volume'][:15]:
            print(' ', x['tournament_id'], x['tournament'], x['matches'],
                  x['with_nonempty_lineups_raw'], x['with_nonempty_statistics_raw'])
    for x in db.get('snapshot_inventory', []):
        print('SNAPSHOT_TABLE:', x.get('table'), x.get('status'), 'LAST_14D:', x.get('rows_last_14d'))
    print('MODEL/PRODUCT FEATURE REFERENCE LOCATIONS:',
          {k: len(v) for k,v in report.get('feature_code_references',{}).items()})
    print('FINDINGS:')
    for item in report['findings']:
        print(' ', item['severity'], item['id'], item['issue'])
    print('HTTP 0 / DB WRITE 0 / QUOTA CHARGE 0 / NO PRODUCT/MODEL CHANGE')


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--report', help='Optional local JSON report path (only allowed filesystem write)')
    parser.add_argument('--no-db', action='store_true', help='Static audit without PostgreSQL')
    args = parser.parse_args(argv)
    root = root_from_script(Path(__file__))
    if Path.cwd().resolve() != root:
        raise SystemExit('Run from /data/projects/football_predictor')
    static = scan_python(root)
    quota = quotas(root)
    config = scan_runtime_configs(root)
    if args.no_db:
        db = {'status': 'SKIPPED_BY_USER'}
    else:
        try:
            columns = db_metadata()
            db = db_coverage(columns)
            db['detected_tables'] = {k: v for k, v in columns.items()}
            try:
                db['league_coverage'] = db_league_coverage(columns)
            except (RuntimeError, subprocess.TimeoutExpired) as exc:
                db['league_coverage'] = {'status': 'ERROR', 'error': str(exc)[:500]}
            try:
                db['snapshot_inventory'] = db_snapshot_inventory(columns)
            except (RuntimeError, subprocess.TimeoutExpired) as exc:
                db['snapshot_inventory'] = [{'status':'ERROR','reason':str(exc)[:500]}]
        except (RuntimeError, subprocess.TimeoutExpired, ValueError, OSError) as exc:
            db = {'status': 'ERROR', 'error': str(exc)[:1400]}
    report = {
        'audit': 'P36.0', 'generated_at_utc': datetime.now(timezone.utc).isoformat(),
        'project': str(root), 'safety': {'http_requests': 0, 'db_writes': 0,
        'quota_debits': 0, 'product_use': False, 'model_use': False},
        'static': static, 'quota': quota, 'runtime_configs': config,
        'database': db, 'feature_code_references': feature_consumer_references(root),
        'findings': classify(static, db),
    }
    compact_summary(report)
    if args.report:
        p = Path(args.report)
        if not p.is_absolute():
            p = root / p
        if root not in p.resolve().parents:
            raise SystemExit('Report path must remain inside project root')
        p.parent.mkdir(parents=True, exist_ok=True)
        # Atomic write to report path only (no mutation of inputs).
        tmp = p.with_name(p.name+'.tmp')
        tmp.write_text(json.dumps(report, ensure_ascii=False, indent=2, sort_keys=True)+'\n', encoding='utf-8')
        os.replace(tmp, p)
        print('AUDIT_REPORT:', p)
    return report


if __name__ == '__main__':
    main()
