"""LFA P14B: forensic inspection of 12 saved /live_match_details responses.

Zero network; zero DB connections; zero DB writes. No credentials printed.
Run: python scripts/provider_audits/lfa_p14b_receipt_forensics.py
"""
from __future__ import annotations

import json
import re
from collections import Counter
from datetime import datetime, timezone
from pathlib import Path

roots = sorted(Path('artifacts/provider_audits').glob('lfa_p0_*'))
if not roots:
    raise SystemExit('ERROR: no LFA P0 directory')
root = roots[-1]
p14 = root / 'lfa_p14_time_truth.json'
if not p14.exists():
    raise SystemExit('ERROR: P14 report not found')
report = json.loads(p14.read_text(encoding='utf-8'))
folder = root / 'p14_time_details'
files = sorted(folder.glob('*.json')) if folder.exists() else []

SENSITIVE = {'api_key', 'token', 'url', 'csb_url', 'logo', 'image', 'href', 'link',
             'password', 'authorization', 'session'}
LIKELY_DATE = ('date', 'time', 'kickoff', 'start', 'timestamp', 'scheduled', 'utc')
MAX_REC = 24


def compact(value):
    if value is None:
        return 'NULL'
    if isinstance(value, str):
        v = value.strip()
        if len(v) > 70:
            return '<STRING length=%s>' % len(v)
        return repr(v)
    if isinstance(value, (int, float, bool)):
        return repr(value)
    if isinstance(value, list):
        return '<LIST len=%s>' % len(value)
    if isinstance(value, dict):
        return '<DICT keys=%s>' % len(value)
    return '<%s>' % type(value).__name__


def date_paths(item, prefix='', depth=0):
    out = []
    if not isinstance(item, dict) or depth > 3:
        return out
    for key, value in item.items():
        lk = str(key).lower()
        path = f'{prefix}.{key}' if prefix else str(key)
        if any(secret in lk for secret in SENSITIVE):
            continue
        if any(s in lk for s in LIKELY_DATE):
            if isinstance(value, (str, int, float, type(None))):
                out.append((path, compact(value)))
        if isinstance(value, dict):
            out.extend(date_paths(value, path, depth + 1))
    return out


def parse_aware_utc(value):
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        try:
            v = value / 1000 if value > 1e12 else value
            parsed = datetime.fromtimestamp(v, tz=timezone.utc)
            return parsed if 2000 <= parsed.year <= 2040 else None
        except (ValueError, OverflowError, OSError):
            return None
    if not isinstance(value, str) or not value.strip():
        return None
    v = value.strip()
    if v.endswith('Z'):
        v = v[:-1] + '+00:00'
    try:
        parsed = datetime.fromisoformat(v)
        return parsed.astimezone(timezone.utc) if parsed.tzinfo else None
    except ValueError:
        return None


def status_of(value):
    if value is None:
        return 'MISSING_OR_NULL'
    if not isinstance(value, str):
        return 'NON_STRING'
    if not value.strip():
        return 'EMPTY_STRING'
    if parse_aware_utc(value):
        return 'ABSOLUTE_UTC'
    if re.fullmatch(r'\d{4}-\d\d-\d\d', value.strip()):
        return 'DATE_ONLY'
    try:
        p = datetime.fromisoformat(value.strip())
        if p.tzinfo is None:
            return 'NAIVE_DATETIME'
    except ValueError:
        pass
    return 'NON_ISO_VALUE'


print('LFA P14B — SAVED RECEIPT SCHEMA / NO HTTP / NO DATABASE')
print('ROOT:', root)
print('P14 RECEIPTS:', len(files), '| P14 selected:', len(report.get('selected_probe_targets') or []))
print('P14 known balance at end:', report.get('last_known_balance'))
if not files:
    raise SystemExit('No P14 response files; do not send new HTTP requests')

p13rows = {str(x['external_id']): x for x in report.get('rows') or []}
duplicates = {str(x['external_id']): x for x in report.get('cross_date_duplicates') or []}
status_counts = Counter()
keyset_counts = Counter()
for fp in files[:MAX_REC]:
    obj = json.loads(fp.read_text(encoding='utf-8'))
    payload = obj.get('response') if isinstance(obj, dict) else None
    data = payload.get('data') if isinstance(payload, dict) else None
    mid = str(obj.get('external_id') or fp.stem)
    data = data if isinstance(data, dict) else {}
    has_match_date = 'match_date' in data
    md = data.get('match_date')
    status = status_of(md)
    status_counts[status] += 1
    keys = tuple(sorted(str(k) for k in data.keys()))
    keyset_counts[keys] += 1
    info = p13rows.get(mid) or {}
    dup = duplicates.get(mid) or {}
    print('\nID', mid, '| p13:', info.get('method', 'DUPLICATE_OR_OTHER'),
          '| match_id_ok:', str(data.get('match_id') or '') == mid,
          '| match_date_present:', has_match_date,
          '| match_date_status:', status)
    print('  data.match_date:', compact(md))
    print('  data keys:', ', '.join(keys) or '<none>')
    print('  data.stale:', compact(data.get('stale')),
          '| data.last_updated:', compact(data.get('last_updated')),
          '(NOT kickoff)')
    print('  candidate canonical UTC:', info.get('canonical_kickoff_utc') or '<not candidate>')
    print('  calendar UTC assumption:', info.get('lfa_calendar_utc_guess') or '<not candidate>')
    if dup:
        print('  duplicate date variants:', ', '.join(
            str(v.get('day')) + ':' + str(v.get('clock'))
            for v in dup.get('date_variants') or []))
    stamp_candidates = []
    for path, value in date_paths(data, 'data'):
        print('  DATE_FIELD', path, '=', value)
    for key in ('match_date', 'date', 'start_date', 'kickoff_at',
                'kickoff_utc', 'start_time', 'start_timestamp', 'timestamp'):
        if key in data:
            dt = parse_aware_utc(data[key])
            if dt:
                stamp_candidates.append((key, dt.isoformat()))
    if stamp_candidates:
        print('  PARSED TOPLEVEL ABSOLUTES:', stamp_candidates)

print('\nMATCH_DATE_STATUSES:', dict(status_counts))
print('RECEIPT DATA KEYSET VARIANTS:', len(keyset_counts))
for keys, n in keyset_counts.most_common(4):
    print('  count=', n, 'keys=', ', '.join(keys))
support = Counter()
support_examples = []
for row in report.get('rows') or []:
    expected = parse_aware_utc(row.get('canonical_kickoff_utc'))
    for src in row.get('supporting_source_timestamps') or []:
        stamp = parse_aware_utc(src.get('utc'))
        if not expected or not stamp:
            support['UNCOMPARABLE'] += 1
            continue
        delta = round((stamp - expected).total_seconds() / 60, 1)
        category = 'ALIGNED_15M' if abs(delta) <= 15 else 'DIFFERS'
        support[(src.get('source'), category)] += 1
        if len(support_examples) < 15:
            support_examples.append((row['external_id'], src.get('source'), delta))
print('P14 EXISTING SUPPORT TIMESTAMP COMPARISONS:', dict(support))
for mid, kind, delta in support_examples:
    print('  TIMESTAMP_EVIDENCE', mid, kind, 'minus_canonical_minutes=', delta)
print('NO SAFE PROMOTION / NO HTTP / NO DB WRITES')
