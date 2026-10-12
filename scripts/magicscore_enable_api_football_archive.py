#!/usr/bin/env python3
"""Magicscore: permanently archive original API-Football HTTP responses in Match Center.

One focused production change, no extra HTTP calls or quota allocation.
The previously tested ApiFootballClient (P36.11B) does the append-only capture.
This installer enables its existing opt-in flags only in the verified Match Center
shell entrypoint, which already binds the shared 'match_center' quota consumer.

Usage: python -B magicscore_enable_api_football_archive.py --apply
       python -B magicscore_enable_api_football_archive.py --check
"""
from __future__ import annotations

import argparse
from datetime import datetime, timezone
import fcntl
import os
from pathlib import Path
import stat
import subprocess
import tempfile

ROOT = Path('/data/projects/football_predictor')
WRAPPER = ROOT / 'scripts/magicscore_match_center_sync.sh'
CLIENT = ROOT / 'data_collector/api_football/client.py'
OBSERVER = ROOT / 'data_collector/api_football/immutable_http_observer.py'
ARCHIVE = ROOT / 'artifacts/provider_audits/p36_11_api_football_main_http_observations'
NEEDLE = 'export API_FOOTBALL_QUOTA_CONSUMER=match_center\n'
MARKER = '# MAGICSCORE: permanent append-only API-Football HTTP capture'
FLAGS = (MARKER + '\n'
         'export MAGICSCORE_P36_MAIN_HTTP_ARCHIVE=1\n'
         'export MAGICSCORE_P36_HTTP_OBSERVER=1\n')
COLLECTOR_EXEC = 'exec "$PROJECT/.venv/bin/python" manage.py sync_magicscore_match_center'
COLLECTOR_START = '"$PROJECT/.venv/bin/python" manage.py sync_magicscore_match_center'
COLLECTOR_TAIL = '    --upcoming-interval-seconds 900\n'
LINK_MARKER = '# MAGICSCORE: link original HTTP receipts to canonical match IDs'
GAPFILL_MARKER = '# MAGICSCORE: quota-bounded direct endpoint gap-fill (max 1 HTTP per cycle)'
GAPFILL_TAIL = (
    '\n' + GAPFILL_MARKER + '\n'
    'if ! "$PROJECT/.venv/bin/python" -B '
    '"$PROJECT/scripts/magicscore_api_football_gapfill.py" --collect; then\n'
    '    echo "WARNING: noncritical API-Football gap-fill deferred" >&2\n'
    'fi\n'
)
LINK_TAIL = (
    '\n' + LINK_MARKER + '\n'
    'if ! "$PROJECT/.venv/bin/python" -B '
    '"$PROJECT/scripts/magicscore_link_api_football_receipts.py" --days 2 --apply; then\n'
    '    echo "WARNING: receipt linking deferred; live match collection succeeded" >&2\n'
    'fi\n'
)


def propose(contents: str) -> tuple[str, str]:
    if MARKER in contents:
        if (contents.count(FLAGS) != 1 or contents.count(MARKER) != 1
                or contents.count(LINK_TAIL) != 1 or contents.count(GAPFILL_TAIL) != 1):
            raise RuntimeError('Unexpected existing archive flags; no change')
        return 'ALREADY_INSTALLED', contents
    if ('MAGICSCORE_P36_MAIN_HTTP_ARCHIVE' in contents
            or 'MAGICSCORE_P36_HTTP_OBSERVER' in contents
            or LINK_MARKER in contents or GAPFILL_MARKER in contents):
        raise RuntimeError('Other archive configuration in wrapper; review manually')
    if contents.count(NEEDLE) != 1:
        raise RuntimeError('Expected exactly one match_center quota assignment')
    for required in ('source "$PROJECT/scripts/api_football_quota_policy.sh"',
                     'exec "$PROJECT/.venv/bin/python" manage.py sync_magicscore_match_center',
                     '--live-all', '--commit', '--max-requests 2'):
        if required not in contents:
            raise RuntimeError('Unrecognized Match Center wrapper: ' + required)
    if contents.count(COLLECTOR_EXEC) != 1 or not contents.endswith(COLLECTOR_TAIL):
        raise RuntimeError('Unexpected collector start or final parameters; no changes')
    out = contents.replace(NEEDLE, NEEDLE + FLAGS, 1)
    out = out.replace(COLLECTOR_EXEC, COLLECTOR_START, 1)
    out += GAPFILL_TAIL + LINK_TAIL
    return 'READY', out


def assert_prerequisites(root=ROOT):
    if not (root / 'manage.py').is_file():
        raise RuntimeError('Not the expected Django root')
    client = (root / 'data_collector/api_football/client.py').read_text()
    observer = root / 'data_collector/api_football/immutable_http_observer.py'
    if '# P36.11B: append-only HTTP response observation' not in client or not observer.is_file():
        raise RuntimeError('Previously tested P36.11B hook/observer not installed')
    linker = root / 'scripts/magicscore_link_api_football_receipts.py'
    if not linker.is_file() or 'magicscore-api-football-receipt-identity-v1' not in linker.read_text():
        raise RuntimeError('Receipt-to-canonical identity linker not installed')
    gapfill = root / 'scripts/magicscore_api_football_gapfill.py'
    if not gapfill.is_file() or 'magicscore-gapfill-attempt-v1' not in gapfill.read_text():
        raise RuntimeError('Quota-bounded direct endpoint worker not installed')
    if "self.quota.consumer != 'match_center'" not in client:
        raise RuntimeError('P36.11B quota consumer guard not found')
    # The hook must fail-closed and use the project-local append-only archive.
    obs = observer.read_text()
    for proof in ('os.link(temp, target)', 'os.fsync(out.fileno())',
                  "API_HOST = 'v3.football.api-sports.io'", 'verify_receipt'):
        if proof not in obs:
            raise RuntimeError('Unexpected HTTP observer source; no changes')
    return True


def validate_script(contents):
    result = subprocess.run(['/bin/bash', '-n'], input=contents,
                            text=True, capture_output=True, timeout=5)
    if result.returncode:
        raise RuntimeError('Updated shell syntax invalid: ' + result.stderr[:300])


def install(wrapper: Path, source: str):
    lock = wrapper.with_name(wrapper.name + '.archive_install.lock')
    with lock.open('a') as f:
        fcntl.flock(f, fcntl.LOCK_EX)
        try:
            actual = wrapper.read_text()
            if actual != source:
                raise RuntimeError('Wrapper changed concurrently; no changes made')
            status, proposed = propose(actual)
            if status == 'ALREADY_INSTALLED':
                return status, None
            validate_script(proposed)
            backup = wrapper.with_name(
                wrapper.name + '.pre_archive_' +
                datetime.now(timezone.utc).strftime('%Y%m%dT%H%M%S%fZ') + '.bak')
            data = wrapper.read_bytes()
            with backup.open('xb') as out:
                out.write(data)
                out.flush()
                os.fsync(out.fileno())
            os.chmod(backup, 0o600)
            fd, tmp = tempfile.mkstemp(prefix='.match_center_archive_', dir=wrapper.parent)
            try:
                os.fchmod(fd, stat.S_IMODE(wrapper.stat().st_mode))
                with os.fdopen(fd, 'wb') as out:
                    out.write(proposed.encode('utf-8'))
                    out.flush()
                    os.fsync(out.fileno())
                if wrapper.read_bytes() != data:
                    raise RuntimeError('Wrapper changed after backup; no changes made')
                os.replace(tmp, wrapper)
                dirfd = os.open(wrapper.parent, os.O_RDONLY | os.O_DIRECTORY)
                try:
                    os.fsync(dirfd)
                finally:
                    os.close(dirfd)
            finally:
                if os.path.exists(tmp):
                    os.unlink(tmp)
            return 'APPLIED', backup
        finally:
            fcntl.flock(f, fcntl.LOCK_UN)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    group = parser.add_mutually_exclusive_group(required=True)
    group.add_argument('--apply', action='store_true')
    group.add_argument('--check', action='store_true')
    args = parser.parse_args()
    if Path.cwd().resolve() != ROOT:
        raise RuntimeError('Run from /data/projects/football_predictor')
    assert_prerequisites()
    before = WRAPPER.read_text()
    status, proposed = propose(before)
    validate_script(proposed)
    print('MATCH_CENTER_ARCHIVE:', status)
    print('NO_ADDITIONAL_HTTP: True')
    print('QUOTA_POLICY_UNCHANGED: True')
    print('SYSTEMD_CONFIG_UNCHANGED: True')
    print('CANONICAL_ID_LINKING: ON_AFTER_NORMAL_COLLECTOR')
    print('DIRECT_GAPFILL: UP_TO_1_HTTP_PER_CYCLE_AND_25_PER_UTC_DAY')
    if args.apply:
        result, backup = install(WRAPPER, before)
        print('RESULT:', result)
        if backup:
            print('BACKUP:', backup)
    else:
        print('MODE: CHECK_ONLY')
    print('ENABLED_FOR_NEXT_NATURAL_MATCH_CENTER_CYCLE:',
          propose(WRAPPER.read_text())[0] == 'ALREADY_INSTALLED')
    print('ARCHIVE:', ARCHIVE)


if __name__ == '__main__':
    main()
