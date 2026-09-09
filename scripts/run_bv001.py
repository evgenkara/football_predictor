"""BV-001 offline repository audit or operator-only PostgreSQL schema discovery.

Never initializes Django, dotenv, collectors, models, or prediction experiments.
Database data inventory is blocked until ApiFootballOddsSnapshot source exists.
"""
import argparse
import ast
import hashlib
import json
from pathlib import Path
import resource
import subprocess
import time

from predictions.services.bookmaker_value_readiness import MARKETS, ODDSPAPI, NO_VIG_METHOD


ROOT = Path(__file__).resolve().parents[1]
ARTIFACT = 'artifacts/ml/ml007c_multi_market_walk_forward.json'
EVIDENCE = (
    'football/models.py', 'data_collector/models.py', 'predictions/models.py',
    'data_collector/api_football/client.py',
    'predictions/services/snapshots.py',
    'predictions/services/global_1x2_baseline.py',
    'predictions/services/multi_market_baselines.py',
    'predictions/services/multi_market_walk_forward.py',
    'predictions/management/commands/record_home15_prospective.py',
    'predictions/management/commands/check_single_value.py',
    'cache/oddspapi/markets_football.json', ARTIFACT,
    'artifacts/ml/protocols/magicscore_1x2_hgb_compact_v1.freeze.json',
)
INVENTORY_FIELDS = (
    'total_snapshots', 'available_snapshots', 'empty_snapshots', 'unique_canonical_matches',
    'unique_provider_fixtures', 'unique_bookmakers', 'unique_markets', 'unique_selections',
    'earliest_fetched_at', 'latest_fetched_at', 'snapshot_distribution_by_kickoff_year',
    'snapshot_distribution_by_fetch_year',
)
COVERAGE_FIELDS = (
    'rows_with_any_odds', 'rows_with_pre_kickoff_odds', 'coverage_percent',
    'rows_with_bookmaker_specific_usable_odds', 'rows_with_multiple_bookmakers',
    'rows_with_multiple_snapshots',
)
SCHEMA_SQL = """
SELECT table_schema, table_name, column_name, data_type, is_nullable
FROM information_schema.columns
WHERE table_schema NOT IN ('pg_catalog', 'information_schema')
  AND (lower(table_name) LIKE '%odds%' OR lower(table_name) LIKE '%bookmaker%'
       OR table_name IN ('predictions_prospectivebet', 'football_rawmatchdata',
                        'football_externalmatchid', 'football_match'))
ORDER BY table_schema, table_name, ordinal_position
"""


def sha256(path):
    digest = hashlib.sha256()
    with Path(path).open('rb') as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b''):
            digest.update(chunk)
    return digest.hexdigest()


def json_text(value):
    return json.dumps(value, sort_keys=True, indent=2, allow_nan=False) + '\n'


def discover_schema(connection):
    """A dedicated, fresh psycopg connection only. Always rollback, even on error.

    Only information_schema is read: no football rows, raw JSON, outcomes, odds,
    credentials, or 2025 metadata. No arbitrary SQL/table interpolation interface.
    """
    try:
        with connection.cursor() as cursor:
            cursor.execute('SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY')
            cursor.execute("SET LOCAL statement_timeout = '60s'")
            cursor.execute('SHOW transaction_read_only')
            if cursor.fetchone()[0] != 'on':
                raise RuntimeError('Read-only transaction required')
            cursor.execute('SHOW transaction_isolation')
            if cursor.fetchone()[0] != 'repeatable read':
                raise RuntimeError('Repeatable read required')
            cursor.execute(SCHEMA_SQL)
            columns = []
            while batch := cursor.fetchmany(256):
                columns.extend(dict(zip(('schema', 'table', 'column', 'type', 'nullable'), row)) for row in batch)
            return {'status': 'SCHEMA_ONLY_NOT_ODDS_INVENTORY', 'columns': columns,
                    'catalog_rows_returned': len(columns), 'football_rows_scanned': 0,
                    'holdout_2025': 'UNTOUCHED', 'transaction': 'REPEATABLE READ READ ONLY ROLLBACK'}
    finally:
        connection.rollback()


def source_audit(root=ROOT):
    sources = []
    model_locations = []
    for app in ('football', 'data_collector', 'predictions'):
        for path in sorted((root / app).rglob('*.py')):
            sources.append(path.relative_to(root).as_posix())
            tree = ast.parse(path.read_text())
            if any(isinstance(node, ast.ClassDef) and node.name == 'ApiFootballOddsSnapshot'
                   for node in ast.walk(tree)):
                model_locations.append(path.relative_to(root).as_posix())
    if model_locations:
        raise ValueError('Snapshot model now present: inspect new source before rerunning BV-001')
    milestone = json.loads((root / ARTIFACT).read_text())
    population = milestone['population']
    binary_n = sum(value['eligible'] for value in population['periods'].values())
    catalogue = json.loads((root / 'cache/oddspapi/markets_football.json').read_text())
    by_id = {str(row['marketId']): row for row in catalogue}
    mapping = {}
    for market_id, (target, selections) in ODDSPAPI.items():
        row = by_id[market_id]
        if (set(selections) != {str(v['outcomeId']) for v in row['outcomes']}
                or row['period'] != 'fulltime' or row['sportId'] != 10
                or row['handicap'] != float(MARKETS[target][1] or 0)):
            raise ValueError('Pinned OddsPapi metadata differs from contract')
        mapping[target] = {'provider': 'oddspapi', 'provider_market_id': market_id,
            'provider_market_name': row['marketName'], 'selection_ids': selections,
            'line': MARKETS[target][1], 'canonical_market': MARKETS[target][0],
            'scope': 'catalogue_only_not_observed_prices', 'api_football_mapping': None}
    coverage = {}
    for target in ('1X2', 'BTTS', 'OVER_2_5'):
        coverage[target] = {key: None for key in COVERAGE_FIELDS}
        coverage[target].update(eligible_modelling_rows=binary_n if target != '1X2' else None,
            eligible_prediction_rows=None, population_status='NO_ROW_LEVEL_PREDICTION_EXPORT_AUDITED')
    return {
        'audit_id': 'BV-001', 'contract_version': 'bv001_research_contract_v1',
        'status': 'BLOCKED_MISSING_API_FOOTBALL_ODDS_SOURCE_AND_DATA',
        'verdict': 'INSUFFICIENT_ODDS_HISTORY',
        'verdict_basis': 'Insufficient verified evidence; NOT a measured absence of production odds.',
        'scope': '[2020-01-01T00:00:00Z, 2025-01-01T00:00:00Z)',
        'evidence': {'sha256': {p: sha256(root / p) for p in EVIDENCE},
                     'python_files_inspected': len(sources), 'snapshot_model_locations': model_locations,
                     'ml007c_commit': '3ed20f65754d973a8f7a42d7668f70e07b3891fe'},
        'odds_schema': {'ApiFootballOddsSnapshot': 'ABSENT_FROM_CHECKOUT',
            'raw_match_data': 'No odds DataType; unique match/provider/type; fetched_at auto_now.',
            'prospective_bet': 'OddsPapi home 1.5 only; unique match/strategy; not snapshot history.',
            'required_unverified_fields': ['canonical_match_link', 'provider_fixture_id', 'fetched_at',
                'provider_timestamp', 'bookmaker_id', 'market_id', 'selection_id', 'line',
                'decimal_odds', 'availability', 'raw_provenance']},
        'snapshot_semantics': {'strict_pre_kickoff': 'fetched_at < kickoff',
            'fixed_horizon': 'latest fetched_at <= kickoff - horizon; no interpolation or future carry',
            'snapshot_key': ['match_id', 'provider', 'provider_fixture_id', 'bookmaker_id',
                             'target_id', 'line', 'fetched_at', 'raw_ref'],
            'operational_availability': 'UNPROVEN', 'kickoff_revision_history': 'UNPROVEN'},
        'inventory': {key: None for key in INVENTORY_FIELDS},
        'bookmakers': {'unique_count': None, 'ids_names': None, 'duplicates_aliases': None,
            'availability_by_market': None, 'coverage_by_year': None,
            'source_code_only': ['oddspapi:pinnacle'], 'identity': ['provider', 'bookmaker_id']},
        'markets': mapping,
        'development_coverage': coverage,
        'reference_binary_population_by_year': population['yearly'],
        'time_to_kickoff': {key: None for key in
            ('post_kickoff_lt_0', 'at_kickoff_0_forbidden', 'gt_0_to_1h', 'gt_1h_to_6h',
             'gt_6h_to_24h', 'gt_1d_to_3d', 'gt_3d_to_7d', 'gt_7d')},
        'fixed_horizon_coverage': {str(h): {'matches': None, 'by_market': None,
            'support': 'UNPROVEN'} for h in (24, 6, 1)},
        'overround': {'complete_market_sets': None, 'invalid_sets': None, 'median': None,
                      'definition': 'sum(1 / decimal_odds_i) - 1'},
        'no_vig_readiness': {'method': NO_VIG_METHOD, 'formula': 'q_i / sum(q)',
            'requires': 'complete valid contemporaneous same-bookmaker outcome set',
            'empirical_readiness': 'UNPROVEN', 'fair_probability_claim': False},
        'model_odds_join_readiness': {'status': 'IDENTITY_DESIGNED_TEMPORAL_ALIGNMENT_UNPROVEN',
            'keys': ['canonical_match_id', 'target_id', 'selection_id', 'line'],
            'profiles_to_preserve': ['hgb_core', 'hgb_compact'],
            'additional_required': ['model_run_id', 'fold_id', 'training_cutoff_at', 'data_cutoff_at',
                                    'prediction_available_at', 'decision_time', 'kickoff_provenance']},
        'clv_readiness': {'status': 'not currently possible', 'basis': 'No verified paired snapshot population'},
        'express_readiness': {'individual_legs': 'OddsPapi fields exist; coverage unmeasured',
            'same_game_parlay_quotes': 'NOT_EVIDENCED', 'accumulator_quotes': 'NOT_EVIDENCED',
            'independence_assumed': False},
        'data_quality': {'invalid_prices': None, 'duplicate_selections': None, 'mixed_snapshots': None,
            'malformed_lines': None, 'incomplete_sets': None, 'policy': 'FAIL_CLOSED'},
        'blockers': ['ApiFootballOddsSnapshot implementation/migration/collector absent in checkout.',
            'Production schema and 2020-2024 odds inventory not supplied; no credential access.',
            'API-Football exact market/selection/bookmaker mapping unverified.',
            'Prediction/feature availability at each decision horizon unproven.'],
        'next_safe_step': 'Operator schema discovery and supply matching source revision; then read-only development inventory. '
                          'If history is insufficient, design prospective collection before BV-002.',
        'safety': {'holdout_2025': 'UNTOUCHED', 'production_credentials_accessed': False,
            'database_requests': 0, 'external_api_requests': 0, 'retraining': False,
            'historical_roi': False, 'yield': False, 'profit': False, 'drawdown': False,
            'clv_calculated': False, 'historical_ev': False, 'ev_based_selection': False,
            'frozen_v1_modified': False, 'ml007c_modified': False},
    }


def console_summary(report):
    # Unknowns must never display as measured zeros.
    print('MAGICSCORE BOOKMAKER VALUE READINESS')
    print('ODDS\nsnapshots / matches / bookmakers / markets: UNKNOWN (inventory blocked)')
    print('POINT-IN-TIME\npre-kickoff / post-kickoff / 24h / 6h / 1h: UNKNOWN')
    print('MARKET COVERAGE\n1X2 / BTTS / OVER 2.5: UNKNOWN')
    print('NO-VIG\ncomplete market sets / invalid sets / median overround: UNKNOWN')
    print('VALUE BACKTEST READINESS\n' + report['verdict'] + ' (unverified evidence)')
    print('2025: UNTOUCHED')


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--schema-only', action='store_true', help='Operator only; fixed libpq service')
    parser.add_argument('--output', type=Path, default=ROOT / 'artifacts/value/bv001_odds_value_readiness.json')
    args = parser.parse_args()
    if args.output.exists():
        parser.error('Output exists; choose a new path (no overwrite)')
    if args.schema_only and args.output == ROOT / 'artifacts/value/bv001_odds_value_readiness.json':
        parser.error('Schema-only output requires a separate --output path')
    started = time.monotonic()
    if args.schema_only:
        # Operator-configured libpq service; no project settings or .env loading.
        # Connection errors can include host/user information: never echo them.
        import psycopg
        conn = None
        try:
            conn = psycopg.connect(service='magicscore_bv001_readonly', autocommit=False,
                                  connect_timeout=10, options='-c default_transaction_read_only=on')
            report = discover_schema(conn)
        except Exception:
            raise SystemExit('Schema discovery failed; operator must check read-only service configuration.') from None
        finally:
            if conn is not None:
                conn.close()
    else:
        report = source_audit()
        report['source_revision'] = subprocess.check_output(
            ['git', 'rev-parse', 'HEAD'], cwd=ROOT, text=True).strip()
        console_summary(report)
    report['performance'] = {'runtime_seconds': round(time.monotonic() - started, 6),
        'peak_rss_mib': round(resource.getrusage(resource.RUSAGE_SELF).ru_maxrss / 1024, 3),
        'odds_rows_scanned': 0, 'note': 'Source/schema audit only; PostgreSQL internal catalog scan cost unmeasured.'}
    args.output.parent.mkdir(parents=True, exist_ok=True)
    with args.output.open('x') as stream:
        stream.write(json_text(report))


if __name__ == '__main__':
    main()
