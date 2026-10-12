#!/usr/bin/env python3
"""P36.12 — ONE isolated live-all Match Center cycle with opt-in immutable HTTP archive.

Dry run by default. --live pauses active systemd timer, waits until current service
finishes, runs the EXISTING Match Center bash script once with observer flags on,
restores timer in finally, verifies only new HTTP archive receipts and optionally
matches original fixture IDs to recently refreshed RawMatchData.

Does not change systemd configuration, model state, quota policy, or Django code.
A --live run invokes the existing --commit collector and therefore MAY WRITE DB.
It does NOT run ExecStartPost; the next ordinary timer cycle handles delta push.
"""
from __future__ import annotations
import argparse
from datetime import datetime, timezone, timedelta
import fcntl
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import time

ROOT = Path(__file__).resolve().parents[2]
SCRIPT = ROOT / 'scripts/magicscore_match_center_sync.sh'
LEDGER = ROOT / 'logs/api_football_quota.json'
ARCHIVE = ROOT / 'artifacts/provider_audits/p36_11_api_football_main_http_observations'
TIMER = 'magicscore-match-center-sync.timer'
SERVICE = 'magicscore-match-center-sync.service'
REPORT_DIR = ROOT / 'artifacts/provider_audits/p36_12_main_collector_cycle_v1'


def call(*args, timeout=20):
    return subprocess.run(args, text=True, stdout=subprocess.PIPE,
                          stderr=subprocess.PIPE, timeout=timeout)


def snapshot(root: Path):
    return {p.resolve() for p in root.glob('*/*.json.gz')} if root.is_dir() else set()


def _fixture_ids_from_body(request: dict, parsed: object) -> dict[str, dict]:
    if request.get('endpoint') != 'fixtures' or not isinstance(parsed, dict):
        return {}
    fixtures = parsed.get('response')
    if not isinstance(fixtures, list):
        return {}
    result = {}
    for item in fixtures:
        if not isinstance(item, dict):
            continue
        fixture = item.get('fixture')
        if not isinstance(fixture, dict):
            continue
        ident = fixture.get('id')
        if type(ident) in (int, str) and str(ident).isdigit():
            result[str(ident)] = item
    return result


def _raw_fixture(raw: object):
    if not isinstance(raw, dict):
        return None, None
    entries = raw.get('response')
    if not isinstance(entries, list) or len(entries) != 1:
        return None, None
    item = entries[0]
    if not isinstance(item, dict) or not isinstance(item.get('fixture'), dict):
        return None, None
    ident = item['fixture'].get('id')
    if type(ident) not in (int, str) or not str(ident).isdigit():
        return None, None
    return str(ident), item


def compare_raw_after(started_utc, ended_utc, received_fixtures):
    """Optional read-only DB check; only count RAW rows refreshed in this run.

    Endpoint may return an empty set or a provider row outside mapped universe.
    Match statistics here are OBSERVATIONAL, not grounds to rewrite any data.
    """
    if not received_fixtures:
        return {'http_fixture_count': 0, 'raw_recent_fixture_rows': 0,
                'matched_ids': 0, 'exact_fixture_sections': 0,
                'unmatched_sample': []}
    import django
    manage_source = (ROOT / 'manage.py').read_text()
    setting_match = re.search(
        r'''setdefault\s*\(\s*['"]DJANGO_SETTINGS_MODULE['"]\s*,\s*['"]([^'"]+)['"]''',
        manage_source,
    )
    if setting_match is None:
        raise RuntimeError('Cannot determine Django settings module from manage.py')
    os.environ.setdefault('DJANGO_SETTINGS_MODULE', setting_match.group(1))
    django.setup()
    from football.models import RawMatchData
    rows = RawMatchData.objects.filter(
        provider='api_football', data_type=RawMatchData.DataType.FIXTURE,
        fetched_at__gte=started_utc - timedelta(seconds=3),
        fetched_at__lte=ended_utc,
    ).values_list('data', flat=True)[:1000]
    recent = {}
    count = 0
    for data in rows:
        count += 1
        ident, item = _raw_fixture(data)
        if ident is not None:
            recent[ident] = item
    common = set(recent) & set(received_fixtures)
    excluded = {'events', 'statistics', 'lineups', 'players'}
    exact = sum(1 for ident in common if recent[ident] == {
        k: v for k, v in received_fixtures[ident].items() if k not in excluded
    })
    return {'http_fixture_count': len(received_fixtures),
            'raw_recent_fixture_rows': count, 'matched_ids': len(common),
            'exact_fixture_sections': exact,
            'unmatched_sample': sorted(set(received_fixtures) - common)[:10]}


def verify_new(before, started_utc, ended_utc):
    from data_collector.api_football.immutable_http_observer import verify_receipt
    added = sorted(snapshot(ARCHIVE) - before)
    fixture_bodies = {}
    reports = []
    for path in added:
        info, body = verify_receipt(path)
        observed = datetime.fromisoformat(info['observed_at_utc'])
        if not (started_utc - timedelta(seconds=3) <= observed <= ended_utc):
            raise RuntimeError('New receipt timestamp outside the isolated cycle')
        try:
            parsed = json.loads(body)
        except Exception:
            parsed = None
        request = info['request']
        received = _fixture_ids_from_body(request, parsed)
        fixture_bodies.update(received)
        reports.append({'file': str(path.relative_to(ROOT)),
                        'endpoint': request['endpoint'],
                        'http_status': info['http_status'],
                        'bytes': len(body), 'sha256': info['body_sha256'],
                        'fixture_items': len(received)})
    return reports, fixture_bodies


def validate_source():
    if Path.cwd().resolve() != ROOT:
        raise RuntimeError('Run from project root')
    if not SCRIPT.is_file():
        raise RuntimeError('Production Match Center script missing')
    body = SCRIPT.read_text()
    required = ('api_football_quota_policy.sh',
                'API_FOOTBALL_QUOTA_CONSUMER=match_center',
                'manage.py sync_magicscore_match_center', '--live-all',
                '--commit', '--max-requests 2')
    # Whitespace-invariant checks, but only the expected production entrypoint.
    normalized = re.sub(r'\s+', ' ', body)
    for token in required:
        if token not in normalized:
            raise RuntimeError(f'Unexpected Match Center script: missing {token!r}')
    client = ROOT / 'data_collector/api_football/client.py'
    observer = ROOT / 'data_collector/api_football/immutable_http_observer.py'
    if '# P36.11B: append-only HTTP response observation' not in client.read_text() or not observer.is_file():
        raise RuntimeError('P36.11B hook or observer module missing')
    if Path(os.getenv('API_FOOTBALL_QUOTA_LEDGER', '')).resolve() != LEDGER:
        raise RuntimeError('Source quota_policy.sh with PROJECT first')
    budgets_env = os.getenv('API_FOOTBALL_QUOTA_BUDGETS')
    if not budgets_env:
        raise RuntimeError('No quota budgets environment')
    from p36_11c_main_client_http_smoke import ledger_preflight
    quota = ledger_preflight(ledger=json.loads(LEDGER.read_text()),
        limits=json.loads(budgets_env),
        utc_day=datetime.now(timezone.utc).date().isoformat())
    return quota


def is_active(unit):
    p = call('systemctl', 'is-active', unit)
    return p.stdout.strip() == 'active'


def wait_inactive(service, seconds=125):
    deadline = time.monotonic() + seconds
    while is_active(service):
        if time.monotonic() >= deadline:
            raise RuntimeError('Existing Match Center service remains active; no overlap allowed')
        time.sleep(1)


def run_live():
    quota = validate_source()
    print('QUOTA_PREFLIGHT:', quota, flush=True)
    if not is_active(TIMER):
        raise RuntimeError('Timer not active; refusing to alter unknown service state')
    # Interactive sudo approval BEFORE modifying timer state.
    subprocess.run(['sudo', '-v'], check=True)
    REPORT_DIR.mkdir(mode=0o700, parents=True, exist_ok=True)
    lock_path = REPORT_DIR / 'single_cycle.lock'
    with lock_path.open('a+') as lock:
        try:
            fcntl.flock(lock.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise RuntimeError('Another P36.12 run active') from None
        before = snapshot(ARCHIVE)
        stopped = False
        started = None
        ended = None
        result = None
        restore_error = None
        try:
            subprocess.run(['sudo', 'systemctl', 'stop', TIMER], check=True, timeout=30)
            stopped = True
            wait_inactive(SERVICE)
            # The collector reads this environment and its quota policy itself.
            env = dict(os.environ)
            env['MAGICSCORE_P36_MAIN_HTTP_ARCHIVE'] = '1'
            env['MAGICSCORE_P36_HTTP_OBSERVER'] = '1'
            env['API_FOOTBALL_QUOTA_CONSUMER'] = 'match_center'
            env['PROJECT'] = str(ROOT)
            started = datetime.now(timezone.utc)
            print('CYCLE_STARTED_UTC:', started.isoformat(), flush=True)
            print('PRODUCTION_COLLECTOR: --live-all --commit --max-requests 2', flush=True)
            result = subprocess.run(['/bin/bash', str(SCRIPT)], cwd=str(ROOT), env=env,
                                    capture_output=True, text=True, timeout=140)
            ended = datetime.now(timezone.utc)
            for line in (result.stdout + '\n' + result.stderr).splitlines():
                if ('LIVE ALL' in line or 'quota pause' in line or 'Traceback' in line):
                    print('COLLECTOR:', line[:600], flush=True)
            print('COLLECTOR_EXIT:', result.returncode, flush=True)
        finally:
            if stopped:
                try:
                    subprocess.run(['sudo', 'systemctl', 'start', TIMER],
                                   check=True, timeout=30)
                    print('TIMER_RESTORED:', is_active(TIMER), flush=True)
                except Exception as exc:
                    restore_error = exc
                    print('CRITICAL: TIMER RESTORE FAILED:', repr(exc), flush=True)
        if started is None:
            raise RuntimeError('Collector was not started')
        observations, fixture_rows = verify_new(before, started, ended)
        print('NEW_VERIFIED_HTTP_RECEIPTS:', len(observations), flush=True)
        for item in observations:
            print('ARCHIVE:', json.dumps(item, ensure_ascii=False), flush=True)
        db_report = None
        try:
            db_report = compare_raw_after(started, ended, fixture_rows)
            print('RAW_COMPARISON:', json.dumps(db_report, sort_keys=True), flush=True)
        except Exception as exc:
            print('RAW_COMPARISON_UNAVAILABLE:', repr(exc), flush=True)
        report = {'cycle_started_utc': started.isoformat(), 'cycle_ended_utc': ended.isoformat(),
                  'exit_code': result.returncode if result else None,
                  'http_receipts': observations, 'raw_comparison': db_report,
                  'timer_restored': is_active(TIMER)}
        out = REPORT_DIR / ('cycle_' + started.strftime('%Y%m%dT%H%M%SZ') + '.json')
        with out.open('x') as f:
            json.dump(report, f, indent=2, sort_keys=True, ensure_ascii=False)
        print('REPORT:', out, flush=True)
        if restore_error:
            raise RuntimeError('Timer restoration failure requires immediate manual action')
        if result is None or result.returncode:
            raise RuntimeError('Collector failed; do not rerun automatically')
        if not observations:
            print('NO_NEW_HTTP: no eligible collection or collector bypasses patched client; do not repeat blindly')
        elif db_report and db_report['matched_ids'] > 0:
            print('P36.12 PASS: immutable transport receipt + corresponding recent RawMatchData')
        else:
            print('P36.12 TRANSPORT PASS; RAW source-to-row match not yet demonstrated')


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument('--live', action='store_true', help='Allow one normal --commit collector cycle')
    a = p.parse_args()
    quota = validate_source()
    print('===== P36.12 MAIN MATCH CENTER CYCLE =====')
    print('MODE:', 'LIVE_ONE_CYCLE' if a.live else 'OFFLINE_PREFLIGHT')
    print('TIMER_ACTIVE:', is_active(TIMER), 'SERVICE_ACTIVE:', is_active(SERVICE))
    print('LEDGER:', quota)
    print('ARCHIVE_ROOT:', ARCHIVE)
    if not a.live:
        print('DRY_RUN PASS / NO HTTP / DB WRITES 0 / NO TIMER CHANGE')
        return
    run_live()

if __name__ == '__main__':
    main()
