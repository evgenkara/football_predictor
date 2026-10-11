#!/usr/bin/env python3
"""P20B: read-only, no-HTTP agreement/consistency audit of frozen P20 pair receipts.

Run from Django project root:
  python scripts/provider_audits/lfa_p20b_field_agreement.py

Uses P20/P18C parsers, verifies frozen manifests, receipt hashes, provider IDs,
score/kickoff and pair freshness. Writes only a new immutable JSON audit report.
"""
from __future__ import annotations

import json
import math
import sys
from collections import Counter, defaultdict
from datetime import datetime, timezone
from pathlib import Path

SCRIPT_DIR = Path(__file__).resolve().parent
sys.path.insert(0, str(SCRIPT_DIR))
import lfa_p20_paired_pilot as p20
from lfa_p18c_api_maturity_recheck import lfa_pairs

CORE = ('shots', 'shots_on_target', 'corners', 'possession')
ABS_TOLERANCE = {'shots': 2.0, 'shots_on_target': 1.0,
                 'corners': 1.0, 'possession': 3.0}
RUN = p20.RUN
OUT = RUN / 'p20b_field_agreement'


def compare_field(field, lfa, api):
    x, y = list(lfa), list(api)
    if len(x) != 2 or len(y) != 2:
        raise ValueError('Expected home/away pair')
    deltas = [abs(float(a) - float(b)) for a, b in zip(x, y)]
    if any(not math.isfinite(v) for v in deltas):
        raise ValueError('Nonfinite difference')
    return {'lfa': x, 'api': y, 'abs_diff': deltas,
            'exact_values': sum(v < 1e-9 for v in deltas),
            'within_tolerance_values': sum(v <= ABS_TOLERANCE[field] for v in deltas)}


def sanity(values):
    """Pure domain checks for common provider stat inconsistencies."""
    flags = []
    if all(x in values for x in ('shots', 'shots_on_target')):
        for side, index in (('HOME', 0), ('AWAY', 1)):
            if values['shots_on_target'][index] > values['shots'][index]:
                flags.append(side + '_SOT_EXCEEDS_SHOTS')
    if 'possession' in values:
        a, b = values['possession']
        if abs(a + b - 100.0) > 3.0:
            flags.append('POSSESSION_SUM_NOT_100')
    return flags


def audit():
    p19 = p20.require_manifest()
    pilot_path = RUN / 'pilot_manifest.json'
    plan = p20.load(pilot_path)
    if (plan.get('p19_cohort') != p20.COHORT or
        p20.sha(plan.get('targets')) != plan.get('pilot_sha256') or
        len(plan.get('targets') or []) != 8):
        raise SystemExit('STOP: P20 pilot manifest invalid')
    p19_lookup = {t['external_id']: t for t in p19['targets']}
    metrics = defaultdict(list)
    categories = Counter()
    results = []
    differences = []
    for t in plan['targets']:
        mid = t['external_id']
        if mid not in p19_lookup or t['canonical_id'] != p19_lookup[mid]['canonical_id']:
            raise SystemExit('STOP: P19 identity mismatch')
        recs = {}
        for source in ('LFA', 'API'):
            fn = p20.receipt_file(t, source)
            if not fn.is_file():
                categories['MISSING_RECEIPT'] += 1
                recs = {}
                break
            r = p20.load(fn)
            if (r.get('source') != source or r.get('cohort_sha256') != p20.COHORT
                or r.get('external_id') != mid
                or r.get('canonical_id') != t['canonical_id']
                or r.get('payload_sha256') != p20.sha(r.get('payload'))):
                raise SystemExit(f'STOP: corrupt receipt {source} {mid}')
            recs[source] = r
        if not recs:
            continue
        l, a = recs['LFA'], recs['API']
        t1, t2 = p20.parse_date(l.get('fetched_at_utc')), p20.parse_date(a.get('fetched_at_utc'))
        gap = abs((t2-t1).total_seconds()) if t1 and t2 else math.inf
        lfa_gate = p20.lfa_gate(t, l.get('payload'))
        api_gate, api_values = p20.api_evaluation(t, a.get('payload'))
        if (l.get('error') or a.get('error') or gap > p20.MAX_GAP_SECONDS or
            lfa_gate != 'RESEARCH_IDENTITY_VALIDATED' or
            api_gate not in ('API_CONFIRMED_EMPTY', 'API_TEAMS_VERIFIED')):
            categories['QUARANTINE'] += 1
            results.append({'canonical_id': t['canonical_id'], 'category': 'QUARANTINE',
                            'lfa_gate': lfa_gate, 'api_gate': api_gate,
                            'gap_seconds': gap if math.isfinite(gap) else None})
            continue
        lfa_values = lfa_pairs(l['payload']['data'])
        lc, ac = all(k in lfa_values for k in CORE), all(k in api_values for k in CORE)
        category = ('BOTH_CORE' if lc and ac else 'LFA_ONLY' if lc else
                    'API_ONLY' if ac else 'NEITHER_CORE')
        categories['VALID_PAIRS'] += 1
        categories[category] += 1
        categories['LFA_XG'] += int('expected_goals' in lfa_values)
        categories['API_XG'] += int('expected_goals' in api_values)
        entry = {'canonical_id': t['canonical_id'], 'lfa_id': mid,
                 'bucket': t['research_bucket'], 'category': category,
                 'gap_seconds': round(gap, 2),
                 'lfa_sanity': sanity(lfa_values), 'api_sanity': sanity(api_values),
                 'lfa_xg': lfa_values.get('expected_goals'),
                 'api_xg': api_values.get('expected_goals'),
                 'fields': {}}
        for src, val in (('LFA', lfa_values), ('API', api_values)):
            if sanity(val):
                categories[src + '_SANITY_FLAGS'] += 1
        for field in CORE:
            if field in lfa_values and field in api_values:
                c = compare_field(field, lfa_values[field], api_values[field])
                entry['fields'][field] = c
                metrics[field].extend(c['abs_diff'])
                for idx, side in enumerate(('home', 'away')):
                    if c['abs_diff'][idx] > ABS_TOLERANCE[field]:
                        differences.append({'canonical_id': t['canonical_id'],
                                            'field': field, 'side': side,
                                            'lfa': c['lfa'][idx], 'api': c['api'][idx],
                                            'abs_diff': c['abs_diff'][idx]})
        results.append(entry)
    field_summary = {}
    for field in CORE:
        diffs = metrics[field]
        if diffs:
            field_summary[field] = {'values_compared': len(diffs),
                'exact_values': sum(x < 1e-9 for x in diffs),
                'within_tolerance': sum(x <= ABS_TOLERANCE[field] for x in diffs),
                'mean_abs_diff': round(sum(diffs)/len(diffs),3),
                'max_abs_diff': max(diffs)}
    payload = {'type': 'P20B_OFFLINE_NO_HTTP_RESEARCH_ONLY',
               'created_at_utc': datetime.now(timezone.utc).isoformat(),
               'p19_cohort': p20.COHORT, 'p20_pilot_hash': plan['pilot_sha256'],
               'counts': dict(categories), 'field_agreement': field_summary,
               'outliers': sorted(differences, key=lambda r:r['abs_diff'], reverse=True),
               'rows': results,
               'methodology': ['One pilot of 8 deliberately stratified fixtures, not population-representative.',
                   'Absolute comparison of the four aligned home/away core categories.',
                   'Possession tolerance 3 percentage points; shots 2; SOT 1; corners 1.',
                   'Research identity checks and UTC assumption unchanged.',
                   'Do not use values in live model/product before independent verification.']}
    print('LFA P20B — FIELD AGREEMENT / NO HTTP / NO DATABASE WRITES')
    print('COUNTS', dict(categories))
    print('FIELD_AGREEMENT', field_summary)
    print('OUTLIERS', len(differences))
    for row in payload['outliers'][:12]:
        print(' ', row)
    for row in results:
        if row.get('lfa_sanity') or row.get('api_sanity'):
            print(' SANITY',row['canonical_id'],row['lfa_sanity'],row['api_sanity'])
    out = OUT / 'reports' / ('p20b_agreement_' + datetime.now(timezone.utc).strftime('%Y%m%dT%H%M%S%fZ') + '.json')
    p20.write_once(out,payload)
    print('REPORT',out)
    print('PRODUCTION_SAFE 0; DB READ 0; HTTP 0')
    return payload


if __name__ == '__main__':
    audit()
