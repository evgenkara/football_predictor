#!/usr/bin/env python3
"""P36.3: static API-Football source -> feature consumer lineage discovery.

READ ONLY: no network, no database, no imports of Magicscore code. The only
possible write is an explicitly requested JSON report. Sites are REVIEW CANDIDATES,
not claims of actual code execution, causal safety, or data leakage.
"""
from __future__ import annotations

import argparse
import ast
from collections import Counter
from datetime import datetime, timezone
import json
import os
from pathlib import Path

SOURCE_MODELS = {
    'RawMatchData', 'ApiFootballOddsSnapshot', 'ApiFootballPredictionSnapshot',
    'ApiFootballInjurySnapshot', 'CanonicalOddsQuote', 'MatchStatistics',
    'ProviderRawSnapshot', 'ProviderMatchLineupObservation',
}
SQL_TABLES = {
    'football_rawmatchdata': 'RawMatchData',
    'predictions_apifootballoddssnapshot': 'ApiFootballOddsSnapshot',
    'predictions_apifootballpredictionsnapshot': 'ApiFootballPredictionSnapshot',
    'predictions_apifootballinjurysnapshot': 'ApiFootballInjurySnapshot',
}
INTERESTING_DIRS = ('predictions', 'football', 'data_collector', 'provider_data',
                    'scripts', 'model_lab', 'models', 'ml', 'research', 'web', 'config')
SKIP_DIRS = {'.git', '.venv', 'venv', 'node_modules', '__pycache__',
             'migrations', 'artifacts', 'logs', 'cache', 'build', 'dist',
             'staticfiles', 'tests', 'test_fixtures'}
MAX_FILES = 10000
MAX_BYTES = 650000
MAX_SITES_PRINT = 45


def root_check(root: Path) -> Path:
    root = root.resolve()
    if not (root / 'football').is_dir() or not (root / 'data_collector').is_dir():
        raise ValueError('Not a Magicscore repository root')
    return root


def files(root: Path):
    count = 0
    for subdir in INTERESTING_DIRS:
        base = root / subdir
        if not base.is_dir():
            continue
        for folder, dirs, names in os.walk(base):
            dirs[:] = sorted(x for x in dirs if x not in SKIP_DIRS)
            for name in sorted(names):
                if not name.endswith('.py') or name.startswith('test_'):
                    continue
                item = Path(folder) / name
                if item.is_symlink() or item.stat().st_size > MAX_BYTES:
                    continue
                count += 1
                if count > MAX_FILES:
                    raise RuntimeError('File limit exceeded, no partial report')
                yield item


def function_tokens(node: ast.AST) -> set[str]:
    # Structured AST tokens instead of matching comments (which produce false positives).
    out = set()
    for n in ast.walk(node):
        if isinstance(n, ast.Name):
            out.add(n.id)
        elif isinstance(n, ast.Attribute):
            out.add(n.attr)
        elif isinstance(n, ast.keyword) and n.arg:
            out.add(n.arg)
        elif isinstance(n, ast.Constant) and isinstance(n.value, str):
            # SQL table name and ORM lookup expressions, no raw content exported.
            v = n.value
            if len(v) <= 120 and not any(x in v.lower() for x in ('token=', 'apikey', 'password')):
                out.add(v)
    return out


def detect_sources(tokens: set[str]) -> list[str]:
    sources = set(tokens & SOURCE_MODELS)
    for table, model in SQL_TABLES.items():
        if any(table in tok.lower() for tok in tokens):
            sources.add(model)
    return sorted(sources)


def timing_evidence(tokens: set[str]) -> list[str]:
    hints = ('captured_at', 'captured_at__lte', 'captured_at__lt',
             'fetched_at', 'fetched_at__lte', 'fetched_at__lt',
             'start_timestamp', 'kickoff', 'cutoff', 'as_of',
             'prediction_time', 'snapshot_time', 'forecast_time', 'timestamp')
    return [h for h in hints if h in tokens]


def stage(relative: str) -> str:
    r = relative.lower()
    if any(x in r for x in ('training', 'train_', 'model_lab', 'arena', 'experiment',
                             'feature', 'backtest', 'evaluation', 'predictor', 'research')):
        return 'MODEL_RESEARCH_CANDIDATE'
    if r.startswith(('predictions/', 'football/services/')):
        return 'PREDICTION_OR_SERVICE_CANDIDATE'
    if any(x in r for x in ('collector', 'backfill', 'collect_', 'import_', 'sync_')):
        return 'COLLECTOR_OR_INGESTION'
    if r.startswith('web/'):
        return 'PRODUCT_CANDIDATE'
    return 'OTHER_REFERENCE'


def is_definition_only(relative: str, node: ast.AST) -> bool:
    # Exclude model class declarations that are not consumers.
    return relative.endswith('/models.py') and isinstance(node, ast.ClassDef)


def scan_source(path: Path, root: Path) -> tuple[list[dict], list[str]]:
    relative = path.relative_to(root).as_posix()
    try:
        parsed = ast.parse(path.read_text(encoding='utf-8', errors='replace'), filename=relative)
    except SyntaxError as exc:
        return [], [f'{relative}:{exc.lineno}:syntax_error']
    result = []

    def visit(node: ast.AST, owner: str):
        # Inspect a function body without nested classes/functions; nested scope
        # separately visited to avoid inflated inherited references.
        body = getattr(node, 'body', None)
        if body is None:
            return
        local_nodes = []
        for child in body:
            if isinstance(child, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
                continue
            local_nodes.append(child)
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            tokens = set()
            for child in local_nodes:
                tokens.update(function_tokens(child))
            src = detect_sources(tokens)
            if src and not is_definition_only(relative, node):
                evidence = timing_evidence(tokens)
                strict_cutoff = sorted(x for x in tokens if x in {
                    'captured_at__lte', 'captured_at__lt', 'fetched_at__lte',
                    'fetched_at__lt', 'as_of', 'cutoff'})
                result.append({
                    'path': relative, 'line': node.lineno, 'function': owner,
                    'stage': stage(relative), 'source_models': src,
                    'time_tokens': evidence, 'cutoff_tokens': strict_cutoff,
                    'classification': ('CUTOFF_SIGNAL_REQUIRES_RUNTIME_VALIDATION'
                                       if strict_cutoff else 'NO_EXPLICIT_CUTOFF_SIGNAL_IN_SCOPE'),
                })
        for child in body:
            if isinstance(child, (ast.FunctionDef, ast.AsyncFunctionDef)):
                visit(child, owner + '.' + child.name if owner else child.name)
            elif isinstance(child, ast.ClassDef):
                visit(child, owner + '.' + child.name if owner else child.name)

    visit(parsed, '')
    return result, []


def rank(item: dict) -> tuple:
    order = {'MODEL_RESEARCH_CANDIDATE': 0,
             'PREDICTION_OR_SERVICE_CANDIDATE': 1,
             'PRODUCT_CANDIDATE': 2,
             'OTHER_REFERENCE': 3, 'COLLECTOR_OR_INGESTION': 4}
    return (order.get(item['stage'], 5),
            0 if 'RawMatchData' in item['source_models'] else 1,
            0 if not item['cutoff_tokens'] else 1,
            item['path'], item['line'])


def collect(root: Path) -> dict:
    root = root_check(root)
    all_sites, parse_errors = [], []
    n = 0
    for path in files(root):
        n += 1
        sites, errors = scan_source(path, root)
        all_sites.extend(sites)
        parse_errors.extend(errors)
    if parse_errors:
        raise RuntimeError('Source syntax errors; refusing incomplete lineage: ' + '; '.join(parse_errors[:8]))
    all_sites.sort(key=rank)
    by_stage = dict(Counter(s['stage'] for s in all_sites))
    by_model = dict(Counter(model for s in all_sites for model in s['source_models']))
    return {
        'audit': 'P36.3', 'generated_utc': datetime.now(timezone.utc).isoformat(),
        'safety': {'http': 0, 'db_connections': 0, 'db_writes': 0, 'quota_debits': 0},
        'python_files_scanned': n, 'sites_total': len(all_sites),
        'by_stage': by_stage, 'by_source_model': by_model, 'sites': all_sites,
        'limitations': [
            'Static function-level candidates only; absence is NOT proof of missing consumption.',
            'NO_EXPLICIT_CUTOFF_SIGNAL_IN_SCOPE is NOT proof of leakage; guards may be upstream.',
            'CUTOFF_SIGNAL_REQUIRES_RUNTIME_VALIDATION is NOT proof of causal correctness.',
            'Indirect dynamic ORM/SQL, imported helpers, SQL external files, and JSON keys may be missed.',
            'No content or credentials are exported, only source paths/functions/line numbers.',
        ],
    }


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--report', default=None)
    parser.add_argument('--top', type=int, default=MAX_SITES_PRINT)
    args = parser.parse_args(argv)
    if not 1 <= args.top <= 200:
        parser.error('--top must be within 1..200')
    try:
        root = root_check(Path(__file__).resolve().parents[2])
        if Path.cwd().resolve() != root:
            raise ValueError('Run from repository root')
        result = collect(root)
    except (OSError, ValueError, RuntimeError) as exc:
        raise SystemExit(f'P36.3 FAIL CLOSED: {exc}')
    print('===== P36.3 API-FOOTBALL FEATURE LINEAGE / READ ONLY =====')
    print('PY_FILES:', result['python_files_scanned'], 'FUNCTION_SITES:', result['sites_total'])
    print('STAGES:', json.dumps(result['by_stage'], sort_keys=True))
    print('SOURCES:', json.dumps(result['by_source_model'], sort_keys=True))
    for site in result['sites'][:args.top]:
        print('SITE:', f"{site['path']}:{site['line']} {site['function']}",
              '|', site['stage'], '|', ','.join(site['source_models']),
              '|', site['classification'],
              '| cutoff:', ','.join(site['cutoff_tokens']) or '-')
    print('NOTE: Static candidates; no causal safety claim without function-level review.')
    print('HTTP 0 / DB CONNECTIONS 0 / DB WRITES 0 / QUOTA 0')
    if args.report:
        report_path = Path(args.report)
        if not report_path.is_absolute():
            report_path = root / report_path
        report_path = report_path.resolve()
        if not report_path.is_relative_to(root / 'artifacts'):
            raise SystemExit('P36.3 FAIL CLOSED: reports must be under artifacts/')
        report_path.parent.mkdir(parents=True, exist_ok=True)
        report_path.write_text(json.dumps(result, sort_keys=True, indent=2, ensure_ascii=False) + '\n')
        print('REPORT:', report_path)


if __name__ == '__main__':
    main()
