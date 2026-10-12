#!/usr/bin/env python3
"""P36.12B — observe a NORMAL systemd Match Center cycle with temporary HTTP archiving.

Default dry-run; --live installs a temporary /run systemd drop-in for the EXISTING
oneshot unit (timer stays active), watches for a NEW real HTTP response receipt,
then removes drop-in and reloads systemd in finally. Does NOT trigger or duplicate
any collector request, debit any quota, or change the production shell script.
Existing timer launches normal --commit and ExecStartPost delta; DB writes are
possible through that *existing* service only. Ctrl-C/SIGTERM restores drop-in.
If SIGKILL/power-loss interrupts restoration, use the printed cleanup command.
"""
from __future__ import annotations

import argparse
from datetime import datetime, timezone, timedelta
import json
import os
from pathlib import Path
import re
import signal
import subprocess
import sys
import time

ROOT = Path(__file__).resolve().parents[2]
UNIT = 'magicscore-match-center-sync.service'
TIMER = 'magicscore-match-center-sync.timer'
DROPIN = Path('/run/systemd/system/magicscore-match-center-sync.service.d/95-p36-12b-archive.conf')
CONTENT = (
    '[Service]\n'
    'Environment="MAGICSCORE_P36_MAIN_HTTP_ARCHIVE=1"\n'
    'Environment="MAGICSCORE_P36_HTTP_OBSERVER=1"\n'
)
ARCHIVE = ROOT / 'artifacts/provider_audits/p36_11_api_football_main_http_observations'
REPORT_DIR = ROOT / 'artifacts/provider_audits/p36_12b_natural_cycle_v1'


def run(*args, timeout=25, check=False):
    p = subprocess.run(args, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                       text=True, timeout=timeout)
    if check and p.returncode:
        raise RuntimeError(f'Command {args[0]!r} returned {p.returncode}: {p.stderr[-400:]}')
    return p


def active(name):
    return run('systemctl', 'is-active', name).stdout.strip() == 'active'


def service_busy():
    # Type=oneshot is normally 'activating' during ExecStart.
    p = run('systemctl', 'show', UNIT, '-p', 'ActiveState', '--value', check=True)
    return p.stdout.strip() in ('activating', 'active', 'reloading', 'deactivating')


def snapshots():
    return {p.resolve() for p in ARCHIVE.glob('*/*.json.gz')} if ARCHIVE.exists() else set()


def safe_unit_state():
    if ROOT != Path('/data/projects/football_predictor'):
        raise RuntimeError('Unexpected project root')
    if Path.cwd().resolve() != ROOT:
        raise RuntimeError('Run from project root')
    if not active(TIMER):
        raise RuntimeError('Match Center timer not active; refusing to change configuration')
    if DROPIN.exists():
        raise RuntimeError('P36.12B runtime drop-in already exists; manual review')
    script = ROOT / 'scripts/magicscore_match_center_sync.sh'
    if not script.exists():
        raise RuntimeError('Production script missing')
    body = re.sub(r'\s+', ' ', script.read_text())
    for token in ('api_football_quota_policy.sh',
                  'API_FOOTBALL_QUOTA_CONSUMER=match_center',
                  'sync_magicscore_match_center', '--live-all', '--commit',
                  '--max-requests 2'):
        if token not in body:
            raise RuntimeError(f'Production script does not contain {token!r}')
    src = ROOT / 'data_collector/api_football/client.py'
    observer = ROOT / 'data_collector/api_football/immutable_http_observer.py'
    if not observer.is_file() or not src.is_file() or 'P36.11B:' not in src.read_text():
        raise RuntimeError('P36.11B observer hook not installed')
    cat = run('systemctl', 'cat', UNIT, check=True).stdout
    if '/bin/bash /data/projects/football_predictor/scripts/magicscore_match_center_sync.sh' not in cat:
        raise RuntimeError('Systemd does not call verified Match Center script')
    for key in ('MAGICSCORE_P36_MAIN_HTTP_ARCHIVE', 'MAGICSCORE_P36_HTTP_OBSERVER'):
        if re.search(r'(?m)^\s*(?:export\s+)?' + key + r'\s*=', script.read_text()):
            raise RuntimeError(f'Archive flag overridden by production script: {key}')
        envfile = ROOT / '.env'
        if envfile.exists() and re.search(r'(?m)^\s*(?:export\s+)?' + key + r'\s*=', envfile.read_text()):
            raise RuntimeError(f'Archive flag also configured in .env: {key}')
    return {'timer_active': True, 'service_busy': service_busy(),
            'archive_root': str(ARCHIVE), 'runtime_dropin': str(DROPIN)}


def install_dropin():
    if DROPIN.exists():
        raise RuntimeError('Runtime drop-in appeared concurrently')
    # Do not shell-interpolate CONTENT and do not touch persistent /etc units.
    run('sudo', 'mkdir', '-p', str(DROPIN.parent), check=True)
    proc = subprocess.run(['sudo', 'tee', str(DROPIN)], input=CONTENT,
                          stdout=subprocess.DEVNULL, stderr=subprocess.PIPE, text=True, timeout=20)
    if proc.returncode:
        raise RuntimeError('Could not install transient drop-in: ' + proc.stderr[-250:])
    run('sudo', 'chmod', '0644', str(DROPIN), check=True)
    run('sudo', 'systemctl', 'daemon-reload', timeout=35, check=True)
    # Assert systemd has loaded the transient drop-in; do not echo unit secrets.
    p = run('systemctl', 'show', UNIT, '-p', 'DropInPaths', '--value', check=True)
    if str(DROPIN) not in p.stdout:
        raise RuntimeError('systemd did not load temporary drop-in')
    if not active(TIMER):
        raise RuntimeError('Timer became inactive after daemon reload')


def remove_dropin():
    # Only remove the exact file created for this experiment.
    run('sudo', 'rm', '-f', '--', str(DROPIN), check=True)
    run('sudo', 'systemctl', 'daemon-reload', timeout=35, check=True)
    p = run('systemctl', 'show', UNIT, '-p', 'DropInPaths', '--value', check=True)
    if str(DROPIN) in p.stdout or DROPIN.exists():
        raise RuntimeError('Transient drop-in still installed; manual intervention required')
    if not active(TIMER):
        raise RuntimeError('Match Center timer no longer active; investigate systemd')


def inspect_new(paths, activated_at, checked_at):
    from data_collector.api_football.immutable_http_observer import verify_receipt
    out, fixtures = [], {}
    from p36_12_match_center_one_cycle import _fixture_ids_from_body
    for p in sorted(paths):
        d, body = verify_receipt(p)
        ts = datetime.fromisoformat(d['observed_at_utc'])
        if not activated_at - timedelta(seconds=3) <= ts <= checked_at + timedelta(seconds=3):
            raise RuntimeError('Archive timestamps are outside observation window')
        try:
            parsed = json.loads(body)
        except (ValueError, UnicodeDecodeError):
            parsed = None
        found = _fixture_ids_from_body(d['request'], parsed)
        fixtures.update(found)
        out.append({'path': str(p.relative_to(ROOT)), 'endpoint': d['request']['endpoint'],
                    'http_status': d['http_status'], 'observed_at_utc': d['observed_at_utc'],
                    'bytes': len(body), 'sha256': d['body_sha256'], 'fixture_items': len(found)})
    return out, fixtures


def observe(minutes: int, interval: int):
    print('===== P36.12B NATURAL TIMER CYCLE / NO EXTRA API REQUESTS =====', flush=True)
    print('MONITOR_MINUTES:', minutes, 'POLL_SECONDS:', interval, flush=True)
    print('EXPLICITLY_NO systemctl start SERVICE; timer unchanged', flush=True)
    print('EMERGENCY_ROLLBACK: sudo rm -f ' + str(DROPIN) + ' && sudo systemctl daemon-reload', flush=True)
    subprocess.run(['sudo', '-v'], check=True)
    # Do not attach to already-running service; otherwise its env may be stale.
    for _ in range(60):
        if not service_busy():
            break
        time.sleep(1)
    else:
        raise RuntimeError('Existing Match Center cycle did not finish')
    safe_unit_state()
    before = snapshots()
    installed = False
    activated = None
    cleanup_error = None
    found = set()
    try:
        # Mark as installed before invoking side-effecting setup: finally will
        # remove partial drop-in even if sudo/systemctl fails halfway.
        installed = True
        install_dropin()
        activated = datetime.now(timezone.utc)
        print('ARCHIVER_TEMPORARILY_ENABLED_AT:', activated.isoformat(), flush=True)
        deadline = time.monotonic() + minutes * 60
        last_notice = 0.0
        while time.monotonic() < deadline:
            found = snapshots() - before
            if found:
                # Wait until the active collector is finished so RAW is consistent.
                while service_busy() and time.monotonic() < deadline + 125:
                    time.sleep(1)
                break
            if not active(TIMER):
                raise RuntimeError('Timer became inactive during observation')
            if time.monotonic() - last_notice > 120:
                print('AWAITING_EXISTING_TIMER_CYCLE / NO MANUAL HTTP', flush=True)
                last_notice = time.monotonic()
            time.sleep(interval)
    finally:
        if installed:
            try:
                remove_dropin()
                print('RUNTIME_DROPIN_REMOVED: True', flush=True)
                print('TIMER_ACTIVE:', active(TIMER), flush=True)
            except Exception as e:
                cleanup_error = e
                print('CRITICAL_ROLLBACK_ERROR:', repr(e), flush=True)
    if cleanup_error:
        raise RuntimeError('Manual emergency rollback required') from cleanup_error
    checked = datetime.now(timezone.utc)
    if not found:
        print('NO_NEW_HTTP: no eligible traffic during watch; no manual requests performed')
        return 2
    observations, bodies = inspect_new(found, activated, checked)
    print('VERIFIED_REAL_HTTP_COUNT:', len(observations))
    for entry in observations:
        print('ARCHIVE:', json.dumps(entry, sort_keys=True))
    from p36_12_match_center_one_cycle import compare_raw_after
    try:
        comparison = compare_raw_after(activated, checked, bodies)
        print('RAW_COMPARISON:', json.dumps(comparison, sort_keys=True))
    except Exception as exc:
        comparison = None
        print('RAW_COMPARISON_UNAVAILABLE:', str(exc))
    REPORT_DIR.mkdir(parents=True, exist_ok=True, mode=0o700)
    output = REPORT_DIR / ('natural_' + activated.strftime('%Y%m%dT%H%M%S%fZ') + '.json')
    with output.open('x') as f:
        json.dump({'start': activated.isoformat(), 'end': checked.isoformat(),
                   'observations': observations, 'raw_comparison': comparison,
                   'timer_restored': active(TIMER), 'temporary_dropin_removed': not DROPIN.exists()},
                  f, indent=2, sort_keys=True)
    print('REPORT:', output)
    if comparison and comparison['matched_ids'] > 0:
        print('P36.12B PASS: ordinary timer HTTP + append-only archive + refreshed RAW')
        return 0
    print('P36.12B PARTIAL: HTTP archive confirmed; RAW match not yet demonstrated')
    return 3


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('--live', action='store_true')
    parser.add_argument('--minutes', type=int, default=12)
    parser.add_argument('--interval', type=int, default=3)
    args = parser.parse_args()
    if not 1 <= args.minutes <= 30 or not 1 <= args.interval <= 30:
        parser.error('1 <= minutes <= 30 and 1 <= interval <= 30 required')
    def stop(_sig, _frame):
        raise KeyboardInterrupt('Signal received; cleaning runtime drop-in')
    signal.signal(signal.SIGTERM, stop)
    print('===== P36.12B PREFLIGHT =====')
    print(json.dumps(safe_unit_state(), indent=2))
    print('MODE:', 'TEMPORARY_SYSTEMD_OBSERVATION' if args.live else 'READ_ONLY')
    if not args.live:
        print('HTTP 0 / DB WRITES 0 / SYSTEMD UNCHANGED')
        return 0
    return observe(args.minutes, args.interval)


if __name__ == '__main__':
    try:
        sys.exit(main())
    except KeyboardInterrupt:
        print('INTERRUPTED / CLEANUP ATTEMPTED')
        sys.exit(130)
