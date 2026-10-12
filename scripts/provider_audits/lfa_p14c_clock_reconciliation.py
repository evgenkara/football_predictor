"""LFA P14C: interpret stored match_date without a timezone as UTC *hypothesis*.

No HTTP, no database import/connect/write. Reads saved P14 details and report.
Writes one independent derived JSON report. Never promotes production-safe links.

Run: python scripts/provider_audits/lfa_p14c_clock_reconciliation.py
"""
from __future__ import annotations

import json
import os
import re
from collections import Counter
from datetime import datetime, timezone
from pathlib import Path

MATCH_DATE = re.compile(r"^\d{4}-\d{2}-\d{2}[ T]\d{2}:\d{2}:\d{2}$")


def utc_timestamp(s: object):
    """Parse only an explicitly zone-aware ISO datetime."""
    if not isinstance(s, str):
        return None
    try:
        stamp = datetime.fromisoformat(s.strip().replace('Z', '+00:00'))
    except ValueError:
        return None
    if stamp.tzinfo is None:
        return None
    return stamp.astimezone(timezone.utc)


def lfa_match_date_utc_assumed(s: object):
    """Interpret one explicitly identified LFA match_date shape, not other fields."""
    if not isinstance(s, str) or not MATCH_DATE.fullmatch(s.strip()):
        return None
    try:
        return datetime.fromisoformat(s.strip()).replace(tzinfo=timezone.utc)
    except ValueError:
        return None


def check_receipt(path: Path, expected_id: str):
    if not path.is_file():
        return None, 'NO_DETAIL'
    try:
        obj = json.loads(path.read_text(encoding='utf-8'))
        response = obj.get('response') if isinstance(obj, dict) else None
        data = response.get('data') if isinstance(response, dict) else None
        if not isinstance(data, dict):
            return None, 'BAD_SHAPE'
        if str(data.get('match_id') or '') != expected_id:
            return None, 'ID_MISMATCH'
        stamp = lfa_match_date_utc_assumed(data.get('match_date'))
        return (stamp, 'NAIVE_MATCH_DATE_ASSUMED_UTC') if stamp else (None, 'UNSUPPORTED_DATE_FORMAT')
    except (ValueError, OSError, TypeError):
        return None, 'BAD_FILE'


def main():
    explicit = os.getenv('LFA_P14C_ROOT')
    roots = [Path(explicit)] if explicit else sorted(Path('artifacts/provider_audits').glob('lfa_p0_*'))
    if not roots:
        raise SystemExit('Missing P0 folder')
    root = roots[-1]
    p14 = json.loads((root / 'lfa_p14_time_truth.json').read_text(encoding='utf-8'))
    assert len(p14['rows']) == 120, 'P14 cohort unexpectedly changed'
    assert len(p14['cross_date_duplicates']) == 34, 'Duplicate cohort unexpectedly changed'
    details = root / 'p14_time_details'

    # Cross-check the timezone used by the LFA calendar endpoint.
    calendars = sorted(root.glob('[0-9][0-9]_matches.json'))
    assert calendars, 'Cannot verify calendar timezone; STOP'
    timezones = {str((json.loads(fp.read_text(encoding='utf-8')).get('data') or {}).get('timezone'))
                 for fp in calendars}
    assert timezones == {'UTC'}, f'Calendar timezone contract changed: {timezones}'

    rows = []
    status_counts = Counter()
    for row in p14['rows']:
        mid = str(row['external_id'])
        stamp, read_note = check_receipt(details / f'{mid}.json', mid)
        expected = utc_timestamp(row.get('canonical_kickoff_utc'))
        if stamp is None:
            outcome, minutes = read_note, None
        elif expected is None:
            outcome, minutes = 'CANONICAL_TIMESTAMP_UNAVAILABLE', None
        else:
            minutes = round((stamp - expected).total_seconds() / 60, 3)
            outcome = 'UTC_ASSUMPTION_ALIGNED_15M' if abs(minutes) <= 15 else 'UTC_ASSUMPTION_CONFLICT'
        status_counts[outcome] += 1
        rows.append({
            'external_id': mid,
            'canonical_id': row.get('canonical_id'),
            'method': row.get('method'),
            'p13_shift_h': row.get('p13_shift_h'),
            'match_date_assumed_utc': stamp.isoformat() if stamp else None,
            'canonical_utc': expected.isoformat() if expected else None,
            'delta_minutes': minutes,
            'outcome': outcome,
            'time_basis': 'UNZONED_LFA_MATCH_DATE_TREATED_AS_UTC_HYPOTHESIS',
            'promotion': 'REVIEW_ONLY',
        })

    dup_rows = []
    dup_status = Counter()
    for item in p14['cross_date_duplicates']:
        mid = str(item['external_id'])
        stamp, read_note = check_receipt(details / f'{mid}.json', mid)
        variants = item.get('date_variants') or []
        matches = []
        for v in variants:
            expected = utc_timestamp(v.get('assumed_utc'))
            if stamp is not None and expected is not None and abs((stamp - expected).total_seconds()) <= 900:
                matches.append({'day': v.get('day'), 'clock': v.get('clock')})
        outcome = (read_note if stamp is None else
                   'ONE_VARIANT_CONFIRMED_UTC_ASSUMPTION' if len(matches) == 1 else
                   'MULTIPLE_VARIANTS' if len(matches) > 1 else
                   'NO_VARIANT_ALIGNED')
        dup_status[outcome] += 1
        dup_rows.append({
            'external_id': mid, 'outcome': outcome,
            'match_date_assumed_utc': stamp.isoformat() if stamp else None,
            'calendar_variants': variants, 'matching_variants': matches,
            'promotion': 'QUARANTINE_UNTIL_IDENTITY_CHECK',
        })

    sampled = [r for r in rows if r['match_date_assumed_utc']]
    shift = [r for r in sampled if r['method'] == 'DAY_SHIFT_REVIEW']
    control = [r for r in sampled if r['method'] == 'STRONG_NAMES_TIME']
    result = {
        'policy': 'DIAGNOSTIC_ONLY_NO_HTTP_NO_DATABASE_NO_SAFE_PROMOTION',
        'calendar_endpoint_timezone': 'UTC',
        'detail_date_timezone': 'NAIVE_ASSUMED_UTC_NOT_EXPLICITLY_ENCODED',
        'observed_matches': len(sampled),
        'day_shift_sample': len(shift),
        'zero_shift_control_sample': len(control),
        'timestamp_outcomes': dict(status_counts),
        'cross_date_outcomes': dict(dup_status),
        'rows': rows,
        'cross_date_duplicates': dup_rows,
    }
    path = root / 'lfa_p14c_clock_reconciliation.json'
    path.write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding='utf-8')

    print('LFA P14C — REPARSE STORED MATCH_DATE / NO HTTP / NO DB WRITES')
    print('Calendar timezone:', timezones)
    print('Details with comparable canonical:', len(sampled), 'shift:', len(shift), 'control:', len(control))
    print('TIMESTAMP OUTCOMES:', dict(status_counts))
    for r in sampled:
        print(' MATCH', r['external_id'], 'kind=',r['method'], 'delta_min=',r['delta_minutes'],r['outcome'])
    print('DUPLICATE VARIANT OUTCOMES:', dict(dup_status))
    for r in dup_rows:
        if r['match_date_assumed_utc']:
            print(' DUP', r['external_id'],r['outcome'],'matching_day=',[v['day'] for v in r['matching_variants']])
    print('REPORT:', path)
    print('PRODUCTION SAFE: 0; timezone assumption remains provisional')


if __name__ == '__main__':
    main()
