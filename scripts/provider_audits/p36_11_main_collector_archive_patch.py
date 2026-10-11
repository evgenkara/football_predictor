#!/usr/bin/env python3
"""P36.11: opt-in HTTP evidence for ApiFootballClient, defaults OFF.

This is an offline source patcher, not a collector. It does not perform network
requests, database queries, or modify the quota ledger.

It copies the SHA256-pinned, P36.8-verified response observer into the provider
package, then inserts a two-flag guarded hook into ApiFootballClient.__init__.
Only processes explicitly launched with BOTH env flags and the match_center
consumer capture original HTTP responses. Other processes remain unchanged.

NOTE: file receipts are append-only-by-write-procedure, not tamper-proof WORM.
This does not change the mutable RawMatchData table or causal model loaders.
"""
from __future__ import annotations

import argparse
import ast
import difflib
from datetime import datetime, timezone
import fcntl
import hashlib
import os
from pathlib import Path
import stat
import tempfile

EXPECTED_OBSERVER_SHA256 = '15c56c7dea95ab3cc3d83b94f537230c85b96ea1d90abc11342b6c0e6c7a5baa'
HOOK_MARKER = 'MAGICSCORE_P36_MAIN_HTTP_ARCHIVE'
ANCHOR = '        self.quota = DailyQuota.from_environment()\n'
HOOK = '''        # P36.11 opt-in: archive original transport response before parsing.\n        # Both flags required. No behavior change for normal production services.\n        if (\n            os.environ.get('MAGICSCORE_P36_MAIN_HTTP_ARCHIVE') == '1'\n            and os.environ.get('MAGICSCORE_P36_HTTP_OBSERVER') == '1'\n        ):\n            if self.quota is None or self.quota.consumer != 'match_center':\n                raise RuntimeError('P36.11 observer requires match_center quota consumer')\n            from pathlib import Path as _P3611Path\n            from data_collector.api_football.immutable_http_observer import (\n                install_response_observer as _p3611_install_observer,\n            )\n            _p3611_install_observer(\n                self,\n                _P3611Path(__file__).resolve().parents[2]\n                / 'artifacts' / 'provider_audits'\n                / 'p36_11_api_football_main_http_observations',\n            )\n'''


def _is_attr_assignment(stmt, name):
    if not isinstance(stmt, (ast.Assign, ast.AnnAssign)):
        return False
    targets = stmt.targets if isinstance(stmt, ast.Assign) else [stmt.target]
    return any(isinstance(t, ast.Attribute) and isinstance(t.value, ast.Name)
               and t.value.id == 'self' and t.attr == name for t in targets)


def propose(source: str) -> tuple[str, str]:
    tree = ast.parse(source)
    cls = [n for n in tree.body if isinstance(n, ast.ClassDef) and n.name == 'ApiFootballClient']
    if len(cls) != 1:
        raise RuntimeError('MANUAL_REVIEW: expected exactly one ApiFootballClient class')
    initializers = [n for n in cls[0].body if isinstance(n, ast.FunctionDef) and n.name == '__init__']
    if len(initializers) != 1:
        raise RuntimeError('MANUAL_REVIEW: expected single ApiFootballClient.__init__')
    constructor = initializers[0]
    if HOOK_MARKER in source:
        if source.count(HOOK) == 1:
            return 'ALREADY_INSTALLED', source
        raise RuntimeError('MANUAL_REVIEW: unknown existing opt-in code')
    if source.count(ANCHOR) != 1:
        raise RuntimeError('MANUAL_REVIEW: unexpected quota assignment')
    if not any(_is_attr_assignment(s, 'quota') and s.lineno <= constructor.end_lineno
               and s.lineno >= constructor.lineno for s in ast.walk(constructor)):
        raise RuntimeError('MANUAL_REVIEW: quota assignment not inside __init__')
    # Session must exist before the hook is installed. Do not infer from other methods.
    session_before_quota = [s.lineno for s in ast.walk(constructor)
                            if _is_attr_assignment(s, 'session')
                            and source.splitlines()[s.lineno - 1].strip().startswith('self.session')]
    quota_lines = [s.lineno for s in ast.walk(constructor) if _is_attr_assignment(s, 'quota')]
    if not session_before_quota or not quota_lines or min(session_before_quota) >= min(quota_lines):
        raise RuntimeError('MANUAL_REVIEW: self.session not initialized before quota; no patch')
    if 'import os\n' not in source and 'from os import environ' not in source:
        raise RuntimeError('MANUAL_REVIEW: missing os import in client.py')
    updated = source.replace(ANCHOR, ANCHOR + HOOK, 1)
    ast.parse(updated)
    return 'READY', updated


def _atomic_replace_checked(path: Path, expected: bytes, updated: bytes, *, backup: bool):
    if path.read_bytes() != expected:
        raise RuntimeError('Concurrent source changes; no update made')
    old_mode = stat.S_IMODE(path.stat().st_mode)
    stamp = datetime.now(timezone.utc).strftime('%Y%m%dT%H%M%S%fZ')
    backup_path = None
    if backup:
        backup_path = path.with_name(path.name + '.pre_p36_11_' + stamp + '.bak')
        with backup_path.open('xb') as handle:
            handle.write(expected)
            handle.flush()
            os.fsync(handle.fileno())
        os.chmod(backup_path, 0o600)
    fd, temporary = tempfile.mkstemp(prefix='.p36_11_', suffix='.tmp', dir=path.parent)
    try:
        os.fchmod(fd, old_mode)
        with os.fdopen(fd, 'wb') as handle:
            handle.write(updated)
            handle.flush()
            os.fsync(handle.fileno())
        if path.read_bytes() != expected:
            raise RuntimeError('Concurrent source changes before replace')
        os.replace(temporary, path)
        directory = os.open(path.parent, os.O_RDONLY | os.O_DIRECTORY)
        try:
            os.fsync(directory)
        finally:
            os.close(directory)
    finally:
        if os.path.exists(temporary):
            os.unlink(temporary)
    return backup_path


def apply_patch(client_path: Path, original: bytes, updated: str, module_path: Path, observer_bytes: bytes):
    lock_path = client_path.with_name(client_path.name + '.p36_11.lock')
    with lock_path.open('a+') as lock:
        fcntl.flock(lock.fileno(), fcntl.LOCK_EX)
        try:
            if hashlib.sha256(observer_bytes).hexdigest() != EXPECTED_OBSERVER_SHA256:
                raise RuntimeError('Observer version SHA256 mismatch')
            if client_path.read_bytes() != original:
                raise RuntimeError('Client source changed after preflight')
            if module_path.exists():
                if module_path.read_bytes() != observer_bytes:
                    raise RuntimeError('Target immutable_http_observer.py differs; manual review')
            else:
                with module_path.open('xb') as out:
                    out.write(observer_bytes)
                    out.flush()
                    os.fsync(out.fileno())
                os.chmod(module_path, 0o644)
            backup = _atomic_replace_checked(client_path, original, updated.encode('utf-8'), backup=True)
            return backup
        finally:
            fcntl.flock(lock.fileno(), fcntl.LOCK_UN)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--apply', action='store_true')
    args = parser.parse_args()
    root = Path(__file__).resolve().parents[2]
    if Path.cwd().resolve() != root:
        raise RuntimeError('Run from project root; no patch')
    client_path = root / 'data_collector' / 'api_football' / 'client.py'
    module_path = root / 'data_collector' / 'api_football' / 'immutable_http_observer.py'
    source_path = root / 'scripts' / 'provider_audits' / 'p36_7_immutable_http_observer.py'
    if not client_path.is_file() or not source_path.is_file():
        raise RuntimeError('Missing original client.py or P36.7 response observer')
    observer_bytes = source_path.read_bytes()
    sha = hashlib.sha256(observer_bytes).hexdigest()
    if sha != EXPECTED_OBSERVER_SHA256:
        raise RuntimeError(f'P36.7 observer changed (sha256={sha}); refusing unknown version')
    original = client_path.read_bytes()
    status, proposed = propose(original.decode('utf-8'))
    print('===== P36.11 OPT-IN MAIN COLLECTOR ARCHIVE =====')
    print('CLASSIFICATION:', status)
    print('CLIENT:', client_path)
    print('IMMUTABLE_OBSERVER:', module_path)
    print('ARCHIVE_MODE:', 'OFF_BY_DEFAULT / TWO_FLAGS_AND_MATCH_CENTER_CONSUMER')
    if status == 'READY':
        print(''.join(difflib.unified_diff(original.decode('utf-8').splitlines(keepends=True),
              proposed.splitlines(keepends=True), fromfile='client.py', tofile='client.py P36.11')))
        if args.apply:
            backup = apply_patch(client_path, original, proposed, module_path, observer_bytes)
            print('PATCH_APPLIED / BACKUP:', backup)
        else:
            print('DRY_RUN / NO FILE WRITES')
    elif status == 'ALREADY_INSTALLED':
        if module_path.read_bytes() != observer_bytes:
            raise RuntimeError('Client guarded but observer module missing/different; manual review')
        print('NO PATCH NECESSARY')
    print('HTTP 0 / DB 0 / QUOTA 0 / LEDGER UNCHANGED')


if __name__ == '__main__':
    main()
