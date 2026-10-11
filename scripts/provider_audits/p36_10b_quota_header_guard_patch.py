#!/usr/bin/env python3
"""P36.10B fail-closed anomalous quota-header sentinel, with explicit release.

Default audit is read-only. --apply patches only recognized quota.py source with
backup. --release-hold uses independently fresh /status, the same ledger lock,
and the P36.9 safe 100-request buffer. No automatic HTTP in patched collector.
"""
from __future__ import annotations

import argparse
import ast
import difflib
import fcntl
import json
import os
from pathlib import Path
import stat
import tempfile
from datetime import datetime, timezone

DROP_THRESHOLD = 250
PATCH_MARKER = "quota_header_hold"

CHARGE_NEEDLE = "    def charge(self, reserve):\n        with self.state() as state:\n"
CHARGE_REPLACEMENT = CHARGE_NEEDLE + '''            hold = state.get('quota_header_hold')
            if isinstance(hold, dict) and hold.get('day') == state['day']:
                raise QuotaPaused('provider_header_anomaly', state['remaining'])
'''

OBSERVE_ORIGINAL = '''    def observe(self, day, remaining):
        with self.state() as state:
            if state['day'] == day and remaining is not None:
                state['remaining'] = min(state['remaining'], max(0, remaining))
            return state['remaining']
'''

OBSERVE_REPLACEMENT = '''    def observe(self, day, remaining):
        """Never poison the daily ledger with a wildly inconsistent HTTP header.

        A detected anomaly freezes all shared-ledger consumers after the
        current request; a verified /status reconciliation must release it.
        Does not attempt network access while holding the quota file lock.
        """
        with self.state() as state:
            if state['day'] == day and remaining is not None:
                if state.get('quota_header_hold'):
                    return state['remaining']
                current = state['remaining']
                bad_type_or_range = (
                    type(remaining) is not int
                    or remaining < 0
                    or remaining > 7500
                )
                unexplained_drop = (
                    not bad_type_or_range
                    and current - remaining > 250
                )
                if bad_type_or_range or unexplained_drop:
                    from datetime import datetime, timezone
                    state['quota_header_hold'] = {
                        'day': day,
                        'observed_at_utc': datetime.now(timezone.utc).isoformat(),
                        'local_remaining_after_charge': current,
                        'reported_remaining': (
                            remaining if type(remaining) is int else None
                        ),
                        'reason': (
                            'invalid_header' if bad_type_or_range
                            else 'unexplained_drop_over_250'
                        ),
                    }
                else:
                    state['remaining'] = min(current, remaining)
            return state['remaining']
'''


def propose(source: str):
    tree = ast.parse(source)
    cls = [n for n in tree.body if isinstance(n, ast.ClassDef) and n.name == 'DailyQuota']
    if len(cls) != 1:
        raise RuntimeError('Expected exactly one DailyQuota class')
    names = [n.name for n in cls[0].body if isinstance(n, ast.FunctionDef)]
    if names.count('charge') != 1 or names.count('observe') != 1:
        raise RuntimeError('Missing or duplicated charge/observe')
    if PATCH_MARKER in source:
        if CHARGE_REPLACEMENT in source and OBSERVE_REPLACEMENT in source:
            return 'ALREADY_GUARDED', source
        raise RuntimeError('Unrecognized existing header hold; manual review required')
    if source.count(CHARGE_NEEDLE) != 1 or source.count(OBSERVE_ORIGINAL) != 1:
        raise RuntimeError('Original quota implementation does not match expected version; no patch')
    updated = source.replace(CHARGE_NEEDLE, CHARGE_REPLACEMENT, 1)
    updated = updated.replace(OBSERVE_ORIGINAL, OBSERVE_REPLACEMENT, 1)
    ast.parse(updated)
    return 'READY', updated


def atomic_patch(path: Path, original: bytes, updated: str):
    """Lock patches, backup byte-for-byte, atomic update; no quota state edits."""
    lock_path = path.with_name(path.name + '.p36_10b_patch.lock')
    with lock_path.open('a+') as fh:
        fcntl.flock(fh.fileno(), fcntl.LOCK_EX)
        try:
            if path.read_bytes() != original:
                raise RuntimeError('Source changed between audit and apply')
            now = datetime.now(timezone.utc).strftime('%Y%m%dT%H%M%S%fZ')
            backup = path.with_name(path.name + '.pre_p36_10b_' + now + '.bak')
            with backup.open('xb') as dst:
                dst.write(original)
                dst.flush()
                os.fsync(dst.fileno())
            os.chmod(backup, 0o600)
            fd, temp = tempfile.mkstemp(dir=path.parent, prefix='.quota_p36_10b_', suffix='.py')
            try:
                os.fchmod(fd, stat.S_IMODE(path.stat().st_mode))
                with os.fdopen(fd, 'wb') as dst:
                    dst.write(updated.encode('utf-8'))
                    dst.flush()
                    os.fsync(dst.fileno())
                os.replace(temp, path)
                directory = os.open(path.parent, os.O_DIRECTORY)
                try:
                    os.fsync(directory)
                finally:
                    os.close(directory)
            finally:
                if os.path.exists(temp):
                    os.unlink(temp)
            return backup
        finally:
            fcntl.flock(fh.fileno(), fcntl.LOCK_UN)


def hold_release_plan(before, latest, provider_remaining, limits):
    from p36_9_quota_status_reconcile import calculate_repair
    if before['day'] != latest['day']:
        raise RuntimeError('Quota day changed during /status')
    hold = latest.get(PATCH_MARKER)
    if not isinstance(hold, dict) or hold.get('day') != latest['day']:
        raise RuntimeError('No current-day header hold to release')
    return calculate_repair(before, latest, provider_remaining, limits)


def release_hold(root: Path, apply: bool):
    from p36_9_quota_status_reconcile import (
        EXPECTED_DAILY_LIMIT, SAFETY_BUFFER, ledger_lock,
        locked_read, persist_under_lock, provider_status, validate_ledger,
    )
    if EXPECTED_DAILY_LIMIT != 7500 or SAFETY_BUFFER != 100:
        raise RuntimeError('P36.9 policy changed; refuse')
    path = Path(os.environ['API_FOOTBALL_QUOTA_LEDGER'])
    if not path.is_absolute() or path.resolve() != (root / 'logs/api_football_quota.json').resolve():
        raise RuntimeError('Not the canonical ledger')
    limits = json.loads(os.environ['API_FOOTBALL_QUOTA_BUDGETS'])
    if not isinstance(limits, dict) or sum(limits.values()) + 40 > 7000:
        raise RuntimeError('Budget configuration changed')
    now = datetime.now(timezone.utc)
    if now.hour == 0 and now.minute < 5:
        raise RuntimeError('Provider UTC reset grace period: wait past 00:05 UTC')
    day = now.date().isoformat()
    before = locked_read(path, day, limits)
    if not isinstance(before.get(PATCH_MARKER), dict):
        print('NO_ACTIVE_HOLD / NO WRITES')
        return
    checked, provider_remaining, provider_used = provider_status()
    if checked.date().isoformat() != day or datetime.now(timezone.utc).date().isoformat() != day:
        raise RuntimeError('UTC day changed during /status')
    with ledger_lock(path):
        latest = validate_ledger(json.loads(path.read_text()), day, limits)
        result = hold_release_plan(before, latest, provider_remaining, limits)
        print('===== P36.10B QUOTA HEADER HOLD RELEASE =====')
        print('MODE:', 'APPLY' if apply else 'DRY_RUN')
        print('UTC_DAY:', day)
        print('PROVIDER_USED:', provider_used)
        print('PROVIDER_REMAINING:', provider_remaining)
        print('LOCAL_REMAINING:', latest['remaining'])
        print('CANDIDATE_REMAINING:', result['candidate_remaining'])
        print('PROTECTED_BALANCE:', result['protected_balance'])
        print('CAUSE:', latest[PATCH_MARKER])
        print('NEW_CHARGES_DURING_CHECK:', result['new_local_charges_during_check'])
        if not apply:
            print('DRY_RUN / NO LEDGER WRITES')
            return
        changed = dict(latest)
        changed['remaining'] = result['candidate_remaining']
        changed.pop(PATCH_MARKER, None)
        backup = persist_under_lock(path, latest, changed, checked, provider_used, result)
        print('RELEASED / REMAINING:', changed['remaining'])
        print('BACKUP:', backup)
        print('BUDGETS AND CONSUMER COUNTERS UNCHANGED')


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--apply', action='store_true', help='Patch audited source, or release verified hold')
    parser.add_argument('--release-hold', action='store_true', help='Independently verify provider /status and release frozen ledger')
    args = parser.parse_args()
    root = Path(os.environ.get('PROJECT', '')).resolve()
    source_path = root / 'data_collector/api_football/quota.py'
    if not (root / 'manage.py').is_file() or not source_path.is_file():
        parser.error('PROJECT must reference the canonical Django project')
    if args.release_hold:
        release_hold(root, args.apply)
        return
    original = source_path.read_bytes()
    status, updated = propose(original.decode('utf-8'))
    print('===== P36.10B QUOTA HEADER GUARD =====')
    print('CLASSIFICATION:', status)
    print('TARGET:', source_path)
    if status == 'ALREADY_GUARDED':
        print('NO PATCH NECESSARY')
        return
    print('\n'.join(difflib.unified_diff(
        original.decode('utf-8').splitlines(), updated.splitlines(),
        fromfile='quota.py', tofile='quota.py P36.10B', lineterm=''
    )))
    if not args.apply:
        print('DRY_RUN / NO HTTP / NO WRITES')
        return
    backup = atomic_patch(source_path, original, updated)
    print('PATCH APPLIED / BACKUP:', backup)
    print('NO QUOTA LEDGER CHANGES / NO HTTP / NO DB WRITES')


if __name__ == '__main__':
    main()
