#!/usr/bin/env python3
"""P36.10: fail-closed UTC-day patch for DailyQuota.state().

Default = source audit only. --apply fixes ONLY a recognized, demonstrably
local-time day assignment in data_collector/api_football/quota.py. Does not
modify quotas, balances, policies, systemd, or PostgreSQL.

If the source uses a helper or any unrecognized expression, this tool refuses
rather than guessing. A different cause requires separate analysis.
"""
from __future__ import annotations

import argparse
import ast
from datetime import datetime, timezone
import difflib
import os
from pathlib import Path
import py_compile
import stat
import tempfile

ALLOWED_LOCAL_EXPRESSIONS = {
    'date.today().isoformat()',
    'datetime.date.today().isoformat()',
    'datetime.now().date().isoformat()',
    'datetime.datetime.now().date().isoformat()',
    'datetime.today().date().isoformat()',
    "datetime.now().strftime('%Y-%m-%d')",
    "datetime.today().strftime('%Y-%m-%d')",
    "date.today().strftime('%Y-%m-%d')",
    "time.strftime('%Y-%m-%d')",
}
UTC_CALL = '_api_football_quota_utc_day()'
HELPER = '''\n\ndef _api_football_quota_utc_day(now=None):
    """Return the UTC quota accounting day, independent of machine TZ."""
    from datetime import datetime, timezone
    current = datetime.now(timezone.utc) if now is None else now
    if current.tzinfo is None or current.utcoffset() is None:
        raise ValueError("Quota UTC day requires an aware datetime")
    return current.astimezone(timezone.utc).date().isoformat()
'''


def quota_day_assignments(text: str):
    tree = ast.parse(text)
    classes = [n for n in tree.body if isinstance(n, ast.ClassDef) and n.name == 'DailyQuota']
    if len(classes) != 1:
        raise ValueError('Expected exactly one DailyQuota class; source unchanged')
    methods = [n for n in classes[0].body if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef)) and n.name == 'state']
    if len(methods) != 1:
        raise ValueError('Expected exactly one DailyQuota.state method; source unchanged')
    method = methods[0]
    assignments = []
    for node in ast.walk(method):
        if isinstance(node, ast.Assign) and any(isinstance(t, ast.Name) and t.id == 'day' for t in node.targets):
            assignments.append(node.value)
        elif isinstance(node, ast.AnnAssign) and isinstance(node.target, ast.Name) and node.target.id == 'day':
            assignments.append(node.value)
    if len(assignments) != 1:
        raise ValueError('Expected exactly one day assignment in state; source unchanged')
    return assignments[0]


def propose(text: str):
    expression = quota_day_assignments(text)
    old = ast.get_source_segment(text, expression)
    canon = ast.unparse(expression)
    if canon == UTC_CALL:
        if 'def _api_football_quota_utc_day(' not in text:
            raise ValueError('UTC helper missing although state calls it')
        return 'ALREADY_PATCHED', text, canon
    if canon not in ALLOWED_LOCAL_EXPRESSIONS:
        return 'MANUAL_REVIEW', text, canon
    if 'def _api_football_quota_utc_day(' in text:
        raise ValueError('Helper already exists with another day expression')
    if old is None or '\n' in old:
        raise ValueError('Multiline day expression not supported')
    rows = text.splitlines(keepends=True)
    i = expression.lineno - 1
    row = rows[i]
    if row[expression.col_offset:expression.end_col_offset] != old:
        raise ValueError('Source position mismatch; refusing patch')
    rows[i] = row[:expression.col_offset] + UTC_CALL + row[expression.end_col_offset:]
    updated = ''.join(rows).rstrip('\n') + HELPER + '\n'
    ast.parse(updated)
    return 'LOCAL_TIME_FOUND', updated, canon


def atomic_replace(path: Path, original: bytes, new_text: str):
    import fcntl
    lock_path = path.with_name(path.name + '.p36_10.lock')
    with lock_path.open('a+') as lock:
        fcntl.flock(lock.fileno(), fcntl.LOCK_EX)
        try:
            if path.read_bytes() != original:
                raise RuntimeError('File changed since inspection; refusing patch')
            backup = path.with_name(path.name + '.pre_p36_10_' + datetime.now(timezone.utc).strftime('%Y%m%dT%H%M%S%fZ') + '.bak')
            with backup.open('xb') as dst:
                dst.write(original)
                dst.flush()
                os.fsync(dst.fileno())
            os.chmod(backup, 0o600)
            fd, temp = tempfile.mkstemp(prefix='.p36_10_quota_', suffix='.py', dir=path.parent)
            try:
                os.fchmod(fd, stat.S_IMODE(path.stat().st_mode))
                with os.fdopen(fd, 'wb') as dst:
                    dst.write(new_text.encode('utf-8'))
                    dst.flush()
                    os.fsync(dst.fileno())
                py_compile.compile(temp, doraise=True, cfile=temp+'.pyc')
                os.unlink(temp+'.pyc')
                os.replace(temp, path)
                dfd = os.open(path.parent, os.O_RDONLY | os.O_DIRECTORY)
                try:
                    os.fsync(dfd)
                finally:
                    os.close(dfd)
            finally:
                if os.path.exists(temp):
                    os.unlink(temp)
            return backup
        finally:
            fcntl.flock(lock.fileno(), fcntl.LOCK_UN)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--apply', action='store_true', help='Patch only proven local-time rollover, with backup')
    args = parser.parse_args()
    root = Path(os.getenv('PROJECT', '')).resolve()
    target = root/'data_collector/api_football/quota.py'
    if not (root/'manage.py').is_file() or not target.is_file():
        parser.error('Run with PROJECT set to canonical Django project root')
    original = target.read_bytes()
    text = original.decode('utf-8')
    status, updated, expression = propose(text)
    print('===== P36.10 QUOTA DAY SOURCE AUDIT =====')
    print('SOURCE:', target)
    print('STATE_DAY_EXPRESSION:', expression)
    print('UTC_NOW:', datetime.now(timezone.utc).isoformat())
    print('CLASSIFICATION:', status)
    if status == 'MANUAL_REVIEW':
        print('NO PATCH: unknown source; inspect the state() implementation.')
        return 2
    if status == 'ALREADY_PATCHED':
        print('NO PATCH: already guarded by UTC helper.')
        return 0
    diff = difflib.unified_diff(text.splitlines(), updated.splitlines(), fromfile='quota.py', tofile='quota.py UTC', lineterm='')
    print('\n'.join(diff))
    if not args.apply:
        print('DRY RUN / NO CHANGES')
        return 0
    backup = atomic_replace(target, original, updated)
    print('APPLIED: UTC day rollover only')
    print('BACKUP:', backup)
    print('LEDGER UNCHANGED / NO HTTP / NO DB WRITES')
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
