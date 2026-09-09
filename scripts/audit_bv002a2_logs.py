"""Offline unattended-log extraction; stdlib only, no application imports."""
import argparse
import gzip
import hashlib
import json
import re
from pathlib import Path

STAGES = {
    'RECENT SYNC': 'recent',
    'API-FOOTBALL PREDICTIONS': 'predictions',
    'API-FOOTBALL INJURIES': 'injuries',
    'API-FOOTBALL PRE-MATCH ODDS': 'odds',
    'HISTORICAL BACKFILL': 'historical',
}
FIELDS = {
    'Candidates': 'candidates', 'T-24 candidates': 'candidates',
    'Created': 'created', 'Available': 'available', 'Empty': 'empty',
    'Existing skipped': 'existing_skipped', 'Coverage skipped': 'coverage_skipped',
    'Failed': 'failed', 'Requests': 'api_requests', 'API requests': 'api_requests',
    'API requests this run': 'api_requests', 'Daily remaining': 'daily_remaining',
    'Daily reserve': 'daily_reserve', 'Stop reason': 'stop_reason',
    'Bookmakers captured': 'bookmakers_captured', 'Bet blocks captured': 'bet_blocks_captured',
}


def parse_runs(source_text, source):
    """Keep attempts separate, missing values null, and original evidence lines."""
    runs, run, stage = [], None, None
    for number, line in enumerate(source_text.splitlines(), 1):
        if line.startswith('PIPELINE START: '):
            run = {'source': source, 'start': line.split(': ', 1)[1],
                   'start_line': number, 'finish': None, 'status': None,
                   'stages': {key: [] for key in STAGES.values()}}
            stage = None
        elif run is not None and line.startswith('PIPELINE FINISH: '):
            run.update(finish=line.split(': ', 1)[1], finish_line=number)
            runs.append(run)
            stage = None
        elif run is not None and line.startswith('STATUS: '):
            run['status'] = int(line.split(': ', 1)[1])
        elif run is not None and (match := re.fullmatch(r'(.+) \| attempt (\d+)', line)):
            name = STAGES.get(match[1])
            stage = None
            if name:
                stage = dict.fromkeys(FIELDS.values())
                stage.update(attempt=int(match[2]), start_line=number, evidence=[])
                run['stages'][name].append(stage)
        elif stage is not None and ': ' in line:
            label, value = line.split(': ', 1)
            key = FIELDS.get(label)
            value = value.strip()
            if key and (value.isdigit() or key == 'stop_reason'):
                stage[key] = int(value) if value.isdigit() else value
                stage['evidence'].append({'line': number, 'text': line})
    return runs


def daily_budget(run, plan=7500):
    before = [a['api_requests'] for name in ('recent', 'predictions', 'injuries', 'odds')
              for a in run['stages'][name]]
    odds = run['stages']['odds'][-1]
    history = run['stages']['historical']
    historic_counts = [a['api_requests'] for a in history]
    end = history[-1]['daily_remaining']
    remaining = odds['daily_remaining']
    return {
        'requests_before_historical': sum(before) if before and None not in before else None,
        'known_requests_before_historical': sum(v for v in before if v is not None),
        'plan_minus_pre_historical_remaining': plan - remaining if remaining is not None else None,
        'historical_requests': sum(historic_counts) if None not in historic_counts else None,
        'historical_header_depletion': remaining - end if None not in (remaining, end) else None,
        'remaining_after_pipeline_last_reported': end,
        'prospective_odds_requests': odds['api_requests'],
        'empty_odds': odds['empty'], 'available_odds': odds['available'],
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('logs', nargs='+', type=Path)
    args = parser.parse_args()
    runs = []
    for path in args.logs:
        raw = path.read_bytes()
        content = gzip.decompress(raw) if path.suffix == '.gz' else raw
        for run in parse_runs(content.decode(), str(path)):
            run['source_sha256'] = hashlib.sha256(raw).hexdigest()
            run['budget'] = daily_budget(run)
            runs.append(run)
    print(json.dumps(sorted(runs, key=lambda r: r['start'])[-7:], indent=2))


if __name__ == '__main__':
    main()
