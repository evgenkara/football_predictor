#!/usr/bin/env python3
"""P18B: inspect local API-Football client cache/quota implementation.

No Django setup, API key, network access, file modifications, or database access.
Run from project repository root with Python 3.12.
"""
from __future__ import annotations

import ast
import json
import re
from pathlib import Path

CLIENT = Path('data_collector/api_football/client.py')
QUOTA = Path('data_collector/api_football/quota.py')
POLICY = Path('scripts/api_football_quota_policy.sh')
LEDGER = Path('logs/api_football_quota.json')


def class_methods(path: Path, class_name: str):
    content = path.read_text(encoding='utf-8')
    lines = content.splitlines()
    tree = ast.parse(content, filename=str(path))
    cls = next((n for n in tree.body if isinstance(n, ast.ClassDef) and n.name == class_name), None)
    if cls is None:
        raise RuntimeError(f'{class_name} not found in {path}')
    return {n.name: (n, lines) for n in cls.body if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef))}


def context_snippets(path: Path, class_name: str, snippets: tuple[str, ...], max_methods: int = 8):
    members = class_methods(path, class_name)
    matches = []
    for name, (node, lines) in members.items():
        source = '\n'.join(lines[node.lineno - 1:node.end_lineno])
        if name in ('get', '__init__') or any(re.search(term, source, re.I) for term in snippets):
            score = (name == 'get', name == '__init__', len(set(k for k in snippets if re.search(k, source, re.I))))
            matches.append((score, name, node, lines))
    matches.sort(key=lambda row: row[0], reverse=True)
    print(f'\n===== {path} — {class_name} =====')
    print('ALL METHODS:', ', '.join(members))
    for _, name, node, lines in matches[:max_methods]:
        print(f'\nMETHOD {name} L{node.lineno}–{node.end_lineno}')
        source = lines[node.lineno - 1:node.end_lineno]
        # Keep all of get(), and quota-dependent methods, but bound long outputs.
        budget = 150 if name == 'get' else 90
        if len(source) <= budget:
            selection = list(enumerate(source, node.lineno))
        else:
            selected = set(range(min(24, len(source))))
            for i, line in enumerate(source):
                if re.search(r'cache|quota|ledger|budget|limit|reserve|request|\.get\(|\.post\(|raise |pause|rate', line, re.I):
                    selected.update(range(max(0, i - 2), min(len(source), i + 3)))
            selection = [(node.lineno + i, source[i]) for i in sorted(selected)[:budget]]
        for idx, line in selection:
            # No secrets from environment or ledger. Source may contain header names, safe to show.
            print(f'{idx:04d} {line}')
        if len(source) > len(selection):
            print(f'... {len(source) - len(selection)} source lines omitted')


def main():
    for p in (CLIENT, QUOTA, POLICY):
        if not p.is_file():
            raise SystemExit(f'MISSING: {p}')
    print('P18B — API-FOOTBALL REQUEST PATH / CACHE / QUOTA AUDIT')
    print('MODE: READ ONLY / NO HTTP / NO DB / NO ENV SECRETS')
    policy = POLICY.read_text(encoding='utf-8')
    print('\n===== EXPORTED QUOTA POLICY =====')
    for line in policy.splitlines():
        if ('API_FOOTBALL_' in line and
            any(x in line for x in ('BUDGET_MODE', 'QUOTA_LEDGER', 'QUOTA_CONSUMER', 'QUOTA_BUDGETS', 'DAILY_RESERVE'))):
            print(line.strip()[:800])
    m = re.search(r"API_FOOTBALL_QUOTA_BUDGETS=['\"](\{[^'\"]+\})['\"]", policy)
    if m:
        budgets = json.loads(m.group(1))
        print('historical_repair budget:', budgets.get('historical_repair', '<UNDEFINED>'))
        print('historical budget:', budgets.get('historical', '<UNDEFINED>'))
    else:
        print('QUOTA BUDGETS: not parsed — inspect manually')

    if LEDGER.is_file():
        try:
            ledger = json.loads(LEDGER.read_text(encoding='utf-8'))
        except Exception as ex:
            print('LEDGER PARSE FAILURE:', type(ex).__name__)
        else:
            print('LEDGER TOP-LEVEL STRUCTURE:',
                  sorted(ledger.keys()) if isinstance(ledger, dict) else type(ledger).__name__)
    else:
        print('LEDGER NOT FOUND:', LEDGER)

    context_snippets(CLIENT, 'ApiFootballClient',
                     ('quota', 'cache', 'daily_limit', 'daily_reserve', 'requests', 'httpx', 'session'),
                     max_methods=8)
    context_snippets(QUOTA, 'DailyQuota',
                     ('reserve', 'budget', 'consumer', 'ledger', 'used', 'lock', 'acquire', 'limit'),
                     max_methods=8)
    print('\nP18B RESULT: AUDIT ONLY. ZERO REQUESTS MADE.')
    print('Review cache freshness and quota reservation before executing P18C.')


if __name__ == '__main__':
    main()
