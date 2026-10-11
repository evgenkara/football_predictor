#!/usr/bin/env python3
"""P36.11B: opt-in HTTP observation in ApiFootballClient, at the end of __init__.

Offline patcher only; never performs HTTP, quota debits, or DB access.
Replaces the brittle P36.11 requirement 'session before quota' with a
source-AST check that both are unconditionally assigned in __init__.
Installs the observer after both assignments, regardless of their order.

Flags required AT RUNTIME for archival:
    MAGICSCORE_P36_MAIN_HTTP_ARCHIVE=1
    MAGICSCORE_P36_HTTP_OBSERVER=1
And the quota consumer must be match_center.
"""
from __future__ import annotations

import argparse
import ast
from datetime import datetime, timezone
import difflib
import fcntl
import hashlib
import os
from pathlib import Path
import stat
import tempfile

EXPECTED_OBSERVER_SHA256 = '15c56c7dea95ab3cc3d83b94f537230c85b96ea1d90abc11342b6c0e6c7a5baa'
MARKER = '# P36.11B: append-only HTTP response observation, two flags required.'
HOOK = '''        # P36.11B: append-only HTTP response observation, two flags required.
        # Intentionally installed LAST in __init__, after session and quota exist.
        if (
            os.environ.get('MAGICSCORE_P36_MAIN_HTTP_ARCHIVE') == '1'
            and os.environ.get('MAGICSCORE_P36_HTTP_OBSERVER') == '1'
        ):
            if self.quota is None or self.quota.consumer != 'match_center':
                raise RuntimeError('P36.11B requires match_center quota consumer')
            from pathlib import Path as _P3611Path
            from data_collector.api_football.immutable_http_observer import (
                install_response_observer as _p3611_install_observer,
            )
            _p3611_install_observer(
                self,
                _P3611Path(__file__).resolve().parents[2]
                / 'artifacts' / 'provider_audits'
                / 'p36_11_api_football_main_http_observations',
            )
'''


def _assigns_self_attr(stmt: ast.stmt, attr: str) -> bool:
    if isinstance(stmt, ast.Assign):
        targets = stmt.targets
    elif isinstance(stmt, ast.AnnAssign):
        targets = [stmt.target]
    else:
        return False
    return any(isinstance(t, ast.Attribute) and isinstance(t.value, ast.Name)
               and t.value.id == 'self' and t.attr == attr for t in targets)


def _calls_transport_inside_constructor(stmt: ast.stmt) -> bool:
    for node in ast.walk(stmt):
        if not isinstance(node, ast.Call) or not isinstance(node.func, ast.Attribute):
            continue
        func = node.func
        if (isinstance(func.value, ast.Name) and func.value.id == 'self'
                and func.attr in {'get', '_request', 'request'}):
            return True
        if (isinstance(func.value, ast.Attribute)
                and isinstance(func.value.value, ast.Name)
                and func.value.value.id == 'self'
                and func.value.attr == 'session'
                and func.attr in {'get', 'request', 'post', 'send'}):
            return True
    return False


def propose(source: str) -> tuple[str, str]:
    if MARKER in source:
        if source.count(HOOK) == 1:
            return 'ALREADY_INSTALLED', source
        raise RuntimeError('MANUAL_REVIEW: unexpected existing P36.11B code')
    if 'MAGICSCORE_P36_MAIN_HTTP_ARCHIVE' in source:
        raise RuntimeError('MANUAL_REVIEW: existing P36.11/P36.11B hook; no double patch')
    tree = ast.parse(source)
    classes = [c for c in tree.body if isinstance(c, ast.ClassDef)
               and c.name == 'ApiFootballClient']
    if len(classes) != 1:
        raise RuntimeError('MANUAL_REVIEW: ApiFootballClient must occur exactly once')
    inits = [m for m in classes[0].body if isinstance(m, ast.FunctionDef)
             and m.name == '__init__']
    if len(inits) != 1 or not inits[0].body:
        raise RuntimeError('MANUAL_REVIEW: expected exactly one nonempty __init__')
    init = inits[0]
    if not any(isinstance(i, ast.Import) and any(a.name == 'os' and a.asname is None
               for a in i.names) for i in tree.body):
        raise RuntimeError('MANUAL_REVIEW: missing unaliased `import os`')
    if not any(_assigns_self_attr(stmt, 'quota') for stmt in init.body):
        raise RuntimeError('MANUAL_REVIEW: no unconditional self.quota assignment')
    if not any(_assigns_self_attr(stmt, 'session') for stmt in init.body):
        raise RuntimeError('MANUAL_REVIEW: no unconditional self.session assignment')
    # Only rewrite the expected quota assignment. Its value must be the shared quota manager.
    if source.count('        self.quota = DailyQuota.from_environment()\n') != 1:
        raise RuntimeError('MANUAL_REVIEW: expected shared DailyQuota initialization')
    if any(isinstance(n, (ast.Return, ast.Yield, ast.YieldFrom)) for n in ast.walk(init)):
        raise RuntimeError('MANUAL_REVIEW: early return/yield in __init__')
    if _calls_transport_inside_constructor(init):
        raise RuntimeError('MANUAL_REVIEW: constructor performs transport; cannot attach last')

    insert_after = init.body[-1].end_lineno
    assert insert_after is not None
    lines = source.splitlines(keepends=True)
    if insert_after > len(lines) or not lines[insert_after - 1].endswith('\n'):
        raise RuntimeError('MANUAL_REVIEW: source line boundaries unexpected')
    lines.insert(insert_after, HOOK)
    result = ''.join(lines)
    ast.parse(result)
    return 'READY', result


def _replace_atomically(path: Path, expected: bytes, new: bytes):
    if path.read_bytes() != expected:
        raise RuntimeError('Client changed after preflight')
    mode = stat.S_IMODE(path.stat().st_mode)
    stamp = datetime.now(timezone.utc).strftime('%Y%m%dT%H%M%S%fZ')
    backup = path.with_name(path.name + '.pre_p36_11b_' + stamp + '.bak')
    with backup.open('xb') as f:
        f.write(expected)
        f.flush()
        os.fsync(f.fileno())
    os.chmod(backup, 0o600)
    fd, temp = tempfile.mkstemp(dir=path.parent, prefix='.p36_11b_', suffix='.tmp')
    try:
        os.fchmod(fd, mode)
        with os.fdopen(fd, 'wb') as f:
            f.write(new)
            f.flush()
            os.fsync(f.fileno())
        if path.read_bytes() != expected:
            raise RuntimeError('Concurrent client edit detected')
        os.replace(temp, path)
        fd_dir = os.open(path.parent, os.O_RDONLY | os.O_DIRECTORY)
        try:
            os.fsync(fd_dir)
        finally:
            os.close(fd_dir)
    finally:
        if os.path.exists(temp):
            os.unlink(temp)
    return backup


def apply_patch(client_path: Path, original: bytes, proposed: str,
                module_path: Path, observer_bytes: bytes):
    lock_path = client_path.with_name(client_path.name + '.p36_11b.lock')
    with lock_path.open('a+') as lock:
        fcntl.flock(lock.fileno(), fcntl.LOCK_EX)
        try:
            if hashlib.sha256(observer_bytes).hexdigest() != EXPECTED_OBSERVER_SHA256:
                raise RuntimeError('P36.7 observer SHA256 does not match')
            if client_path.read_bytes() != original:
                raise RuntimeError('Client changed after preflight')
            if module_path.exists():
                if module_path.read_bytes() != observer_bytes:
                    raise RuntimeError('Different existing observer module; manual review')
            else:
                with module_path.open('xb') as f:
                    f.write(observer_bytes)
                    f.flush()
                    os.fsync(f.fileno())
                os.chmod(module_path, 0o644)
            return _replace_atomically(client_path, original, proposed.encode('utf-8'))
        finally:
            fcntl.flock(lock.fileno(), fcntl.LOCK_UN)


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument('--apply', action='store_true')
    args = p.parse_args()
    root = Path(__file__).resolve().parents[2]
    if Path.cwd().resolve() != root:
        raise RuntimeError('Run from project root')
    client = root / 'data_collector' / 'api_football' / 'client.py'
    observer_dest = root / 'data_collector' / 'api_football' / 'immutable_http_observer.py'
    observer_src = root / 'scripts' / 'provider_audits' / 'p36_7_immutable_http_observer.py'
    if not client.is_file() or not observer_src.is_file():
        raise RuntimeError('Required project sources not found')
    observer_bytes = observer_src.read_bytes()
    if hashlib.sha256(observer_bytes).hexdigest() != EXPECTED_OBSERVER_SHA256:
        raise RuntimeError('Unknown P36.7 observer SHA256; no changes')
    original = client.read_bytes()
    status, rewritten = propose(original.decode('utf-8'))
    print('===== P36.11B MAIN HTTP ARCHIVE HOOK =====')
    print('CLASSIFICATION:', status)
    print('CLIENT:', client)
    print('DEFAULT:', 'OFF / TWO_FLAGS_AND_MATCH_CENTER_ONLY')
    if status == 'READY':
        print(''.join(difflib.unified_diff(
            original.decode('utf-8').splitlines(keepends=True),
            rewritten.splitlines(keepends=True),
            fromfile='client.py', tofile='client.py P36.11B')))
        if args.apply:
            backup = apply_patch(client, original, rewritten, observer_dest, observer_bytes)
            print('APPLIED / BACKUP:', backup)
        else:
            print('DRY_RUN / NO WRITES')
    elif status == 'ALREADY_INSTALLED':
        if not observer_dest.is_file() or observer_dest.read_bytes() != observer_bytes:
            raise RuntimeError('Missing or modified observer module; manual review')
        print('NO PATCH NECESSARY')
    print('HTTP 0 / DB 0 / QUOTA 0 / LEDGER UNCHANGED')


if __name__ == '__main__':
    main()
