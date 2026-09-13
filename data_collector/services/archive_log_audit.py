"""Stage-aware forensic parser; health headlines are not discovery events."""
import gzip
import hashlib
import re
from collections import defaultdict
from pathlib import Path


def _rotation_order(path):
    if '.log.' in path.name:
        return -int(path.name.split('.log.')[-1].split('.')[0])
    return 0


def audit_archive_logs(log_dir):
    paths = sorted(Path(log_dir).glob('api_football_unattended.log*'), key=_rotation_order)
    runs, complete, evidence = [], [], []
    run, current = None, None
    active = awaiting_discovery_count = False
    days = defaultdict(lambda: dict(discoveries=[], pending=[], saved=0))
    for path in paths:
        raw = path.read_bytes()
        text = gzip.decompress(raw).decode() if path.suffix == '.gz' else raw.decode()
        evidence.append(dict(path=str(path), sha256=hashlib.sha256(raw).hexdigest(), bytes=len(raw)))
        for number, line in enumerate(text.splitlines(), 1):
            if line.startswith('GLOBAL API-FOOTBALL HISTORICAL BACKFILL'):
                if run:
                    runs.append(run)
                run = dict(path=str(path), line=number, discoveries=0, saved=0,
                           batches=0, completed=0, pending_skips=0, summary={})
                active = True
                awaiting_discovery_count = False
            if not run:
                continue
            if line == 'RESULT':
                active = awaiting_discovery_count = False
            if active:
                if line.startswith('Next date:'):
                    current = line.split(':', 1)[1].strip()
                    run['start_date'] = current
                match = re.fullmatch(r'DISCOVERY (\d{4}-\d{2}-\d{2})', line)
                if match:
                    current = match[1]
                    awaiting_discovery_count = True
                match = re.fullmatch(r'Fixtures discovered: (\d+)', line)
                if match and awaiting_discovery_count:
                    count = int(match[1])
                    run['discoveries'] += count
                    days[current]['discoveries'].append(count)
                    awaiting_discovery_count = False
                match = re.fullmatch(r'Details pending: (\d+)/(\d+)', line)
                if match:
                    pending, total = map(int, match.groups())
                    run['pending_skips'] += total - pending
                    days[current]['pending'].append([pending, total])
                match = re.match(r'Batch:\s*(\d+) \| saved:\s*(\d+)', line)
                if match:
                    saved = int(match[2])
                    run['saved'] += saved
                    run['batches'] += 1
                    days[current]['saved'] += saved
                match = re.fullmatch(r'DATE COMPLETE: (\d{4}-\d{2}-\d{2})', line)
                if match:
                    complete.append(match[1])
                    run['completed'] += 1
            match = re.match(
                r'^(fixtures_discovered|detailed_saved|dates_completed|detail_batches|'
                r'requests_total|next_date|phase)\s+(\S+)$', line,
            )
            if match:
                run['summary'][match[1]] = int(match[2]) if match[2].isdigit() else match[2]
    if run:
        runs.append(run)
    required = {'fixtures_discovered', 'detailed_saved', 'dates_completed', 'detail_batches'}
    if not runs or any(not required.issubset(r['summary']) for r in runs):
        raise ValueError('Complete historical run summaries are required for counter reconciliation')

    counters = [('fixtures_discovered', 'discoveries'), ('detailed_saved', 'saved'),
                ('dates_completed', 'completed'), ('detail_batches', 'batches')]
    for index, run in enumerate(runs):
        previous = runs[index - 1]['summary'] if index else {}
        run['unlogged_increments'] = {
            key: run['summary'][key] - previous.get(key, 0) - run[logged]
            for key, logged in counters
        }
    out = dict(
        log_files=evidence, runs=runs, days=dict(days),
        unique_completion_dates=len(set(complete)),
        logged_discovered=sum(r['discoveries'] for r in runs),
        logged_saved=sum(r['saved'] for r in runs),
        logged_pending_skips=sum(r['pending_skips'] for r in runs),
    )
    final = runs[-1]['summary']
    already_present = {}
    for day, observations in days.items():
        if observations['discoveries'] and day in complete:
            reused = observations['discoveries'][0] - observations['saved']
            if reused > 0:
                already_present[day] = reused

    # The first retained run can resume an earlier manual run on the same day.
    # Only attribute this prefix when both the day counter and denominator agree.
    first = runs[0]
    prefix, day = first['unlogged_increments'], first['start_date']
    if (prefix['dates_completed'] == 0 and days[day]['pending']
            and prefix['fixtures_discovered'] == days[day]['pending'][0][1]):
        reused = prefix['fixtures_discovered'] - prefix['detailed_saved'] - days[day]['saved']
        if reused > 0:
            already_present[day] = reused
    out['already_present_by_day'] = already_present
    out['discovered_minus_detailed'] = final['fixtures_discovered'] - final['detailed_saved']
    out['unattributed_counter_difference'] = out['discovered_minus_detailed'] - sum(already_present.values())
    out['replayed_historical_blocks_in_pending_skip_sum'] = out['logged_pending_skips'] - sum(already_present.values())
    out['unlogged_completed_days'] = final['dates_completed'] - len(set(complete))
    out['unlogged_discovered'] = final['fixtures_discovered'] - out['logged_discovered']
    out['unlogged_saved'] = final['detailed_saved'] - out['logged_saved']
    out['completed_dates'] = sorted(set(complete))
    return out
