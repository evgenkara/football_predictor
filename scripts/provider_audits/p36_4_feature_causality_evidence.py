#!/usr/bin/env python3
"""P36.4: targeted Magicscore feature lineage evidence, source code only.

Safe: never import target repo code, connect to databases, access env secrets,
call HTTP, or change production. Only optional JSON report under artifacts/.
A lexical call match is a candidate, not proof that a target is invoked.
"""
from __future__ import annotations

import argparse
import ast
import json
import os
import re
from datetime import datetime, timezone
from pathlib import Path

TARGETS = (
    ('football/services/features.py', 'TeamFeatureBuilder._get_matches'),
    ('football/services/features.py', 'TeamFeatureBuilder._get_match_statistics'),
    ('football/services/xg_features.py', 'XgFeatureBuilder._get_matches'),
    ('football/services/xg_features.py', 'XgFeatureBuilder._get_statistics'),
    ('predictions/services/magicscore_v091/features.py', 'finished_statistics'),
    ('predictions/services/magicscore_v092/features.py', 'finished_statistics'),
    ('predictions/services/model_arena/dataset.py', 'statistics_match_ids'),
    ('football/research/source.py', 'extract'),
    ('predictions/services/model_arena/candidate_matrix_v2.py', 'build_canonical_state_index'),
    ('predictions/services/product_sync.py', 'build_product_payload'),
    ('predictions/services/product_sync.py', 'build_live_delta_payload'),
    ('predictions/services/product_sync.py', 'build_product_context_payload'),
)
SCOPES = ('football', 'predictions', 'data_collector', 'provider_data', 'web')
SKIP_DIRS = {'.git', '.venv', 'venv', '__pycache__', 'migrations', 'tests', 'cache', 'artifacts', 'node_modules'}
SIGNAL_RE = re.compile(
    r'RawMatchData|MatchStatistics|ApiFootball|ProviderRawSnapshot|CanonicalOddsQuote|'
    r'\b(as_of|cutoff|kickoff|captured_at|fetched_at|created_at|start_timestamp|'
    r'finished|status|startXI|statistics|order_by|filter|exclude|select_related|prefetch_related|'
    r'now|timezone|\.objects|\.get\(|\.all\()\b', re.I,
)
MAX_BYTES = 1000000


def check_root(root: Path) -> Path:
    root = root.resolve()
    if not all((root / x).is_dir() for x in ('football', 'predictions', 'data_collector')):
        raise ValueError('Not a Magicscore repository root')
    return root


def definitions(src: str) -> dict[str, ast.FunctionDef | ast.AsyncFunctionDef]:
    tree = ast.parse(src)
    out = {}
    def visit(body, prefix=''):
        for node in body:
            if isinstance(node, ast.ClassDef):
                visit(node.body, prefix + node.name + '.')
            elif isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                key = prefix + node.name
                out[key] = node
                visit(node.body, key + '.')
    visit(tree.body)
    return out


def focus_excerpt(lines: list[str], start: int, end: int, radius=2, max_lines=44) -> tuple[list[str], int]:
    # Source line numbers are one-based. Show the signature and nearby evidence.
    chosen = set(range(start, min(start + 5, end + 1)))
    matches = []
    for n in range(start, end + 1):
        if SIGNAL_RE.search(lines[n - 1]):
            matches.append(n)
    for n in matches:
        for k in range(max(start, n - radius), min(end, n + radius) + 1):
            chosen.add(k)
    ordered = sorted(chosen)
    # Avoid flooding terminal while preserving the complete body in JSON.
    if len(ordered) > max_lines:
        selected = sorted(set(ordered[:8] + [n for n in matches if n in chosen][:max_lines-16] + ordered[-8:]))
        ordered = selected[:max_lines]
    return [f'{n:>5}: {lines[n - 1]}' for n in ordered], len(matches)


def target_evidence(root: Path) -> list[dict]:
    output = []
    for rel, qualified in TARGETS:
        path = root / rel
        record = {'path': rel, 'function': qualified}
        if not path.is_file() or path.is_symlink() or path.stat().st_size > MAX_BYTES:
            record['status'] = 'MISSING_OR_UNSAFE_FILE'
            output.append(record)
            continue
        source = path.read_text(encoding='utf-8')
        try:
            lookup = definitions(source)
        except SyntaxError as exc:
            record.update(status='SYNTAX_ERROR', error_line=exc.lineno)
            output.append(record)
            continue
        node = lookup.get(qualified)
        if node is None:
            record['status'] = 'FUNCTION_NOT_FOUND'
            output.append(record)
            continue
        lines = source.splitlines()
        excerpt, count = focus_excerpt(lines, node.lineno, node.end_lineno)
        record.update(status='FOUND', start=node.lineno, end=node.end_lineno,
                      length=node.end_lineno - node.lineno + 1,
                      focus_signal_count=count, excerpt=excerpt,
                      body='\n'.join(lines[node.lineno - 1:node.end_lineno]))
        output.append(record)
    return output


def call_references(root: Path, limit_per_function=12) -> dict[str, list[dict]]:
    """Lexical AST matches. They do NOT establish correct target binding."""
    names = set(x.rsplit('.', 1)[-1] for _, x in TARGETS)
    refs: dict[str, list[dict]] = {name: [] for name in sorted(names)}
    for dirname in SCOPES:
        base = root / dirname
        if not base.is_dir():
            continue
        for current, dirs, files in os.walk(base):
            dirs[:] = sorted(d for d in dirs if d not in SKIP_DIRS)
            for filename in sorted(files):
                if not filename.endswith('.py') or filename.startswith('test_'):
                    continue
                path = Path(current) / filename
                if path.is_symlink() or path.stat().st_size > MAX_BYTES:
                    continue
                rel = path.relative_to(root).as_posix()
                try:
                    tree = ast.parse(path.read_text(encoding='utf-8'))
                except (UnicodeError, SyntaxError):
                    continue
                for node in ast.walk(tree):
                    if not isinstance(node, ast.Call):
                        continue
                    func = node.func
                    name = func.attr if isinstance(func, ast.Attribute) else (func.id if isinstance(func, ast.Name) else None)
                    if name not in refs or len(refs[name]) >= limit_per_function:
                        continue
                    refs[name].append({'path': rel, 'line': node.lineno})
    return refs


def collect(root: Path) -> dict:
    root = check_root(root)
    return {
        'audit': 'P36.4', 'generated_utc': datetime.now(timezone.utc).isoformat(),
        'safety': {'http': 0, 'db_connections': 0, 'db_writes': 0, 'quota': 0},
        'targets': target_evidence(root), 'lexical_call_references': call_references(root),
        'limitations': [
            'This is SOURCE CODE evidence, not runtime execution or causal certification.',
            'A lexical call reference may refer to another method of the same name.',
            'Upstream guards and indirect data loading require human review.',
            'Earlier historical fixtures must be completed before the target cutoff; '
            'snapshot availability and historical match chronology are separate checks.',
        ],
    }


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument('--report', default='artifacts/provider_audits/p36_4_feature_causality_evidence.json')
    ap.add_argument('--full', action='store_true', help='Print full function bodies (long output)')
    args = ap.parse_args(argv)
    root = check_root(Path.cwd())
    result = collect(root)
    print('===== P36.4 FEATURE CAUSALITY EVIDENCE / SOURCE ONLY =====')
    for rec in result['targets']:
        print('\nTARGET:', rec['path'], rec['function'], rec['status'])
        if rec['status'] != 'FOUND':
            continue
        print('FUNCTION_LINES:', rec['start'], rec['end'], 'SIGNALS:', rec['focus_signal_count'])
        print(rec['body'] if args.full else '\n'.join(rec['excerpt']))
        calls = result['lexical_call_references'].get(rec['function'].rsplit('.', 1)[-1], [])
        print('POSSIBLE_CALLS:', ', '.join(f"{c['path']}:{c['line']}" for c in calls[:8]) or '-')
    report = (root / args.report).resolve()
    if not report.is_relative_to(root / 'artifacts'):
        raise SystemExit('P36.4 refuses report outside artifacts/')
    report.parent.mkdir(parents=True, exist_ok=True)
    report.write_text(json.dumps(result, ensure_ascii=False, indent=2) + '\n', encoding='utf-8')
    print('\nREPORT:', report)
    print('HTTP 0 / DB 0 / QUOTA 0 / NO PRODUCTION MODIFICATION')


if __name__ == '__main__':
    main()
