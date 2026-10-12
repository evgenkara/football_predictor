#!/usr/bin/env python3
"""P33.12: offline quality gate for LFA calendar cross-match evidence.

Inputs: existing immutable P33.10 + P33.11 reports. No HTTP, no Django,
no PostgreSQL, no requests. Never creates provider identity mappings.
Output: one NEW immutable report, written only after validating chain hashes.

Execute from project root:
  PYTHONPATH="$PWD:$PWD/scripts/provider_audits" python -B \
      scripts/provider_audits/lfa_p33_12_identity_quality_gate.py
"""
from __future__ import annotations

from collections import Counter
from datetime import datetime, timezone
from hashlib import sha256
import json
from pathlib import Path

PROTOCOL = 'LFA_P33_12_IDENTITY_QUALITY_GATE_OFFLINE'
OVERLAP_N = 34
PROSPECTIVE_N = 10
TOTAL_N = 45


def sha_file(path):
    return sha256(path.read_bytes()).hexdigest()


def read_json(path):
    result = json.loads(path.read_bytes())
    if not isinstance(result, dict):
        raise ValueError(f'Invalid JSON object: {path}')
    return result


def date_evidence(entry):
    """Independent UTC date support, NOT an LFA identity confirmation."""
    days = entry['lfa_calendar_days']
    if len(days) != 2 or len(set(days)) != 2:
        return None
    candidates = entry['candidates']
    if len(candidates) != 1:
        return None
    c = candidates[0]
    offsets = c['minutes_offset_per_calendar_day']
    if set(offsets) != set(days):
        raise ValueError('Candidate has unexpected calendar days')
    exact = [day for day in days if abs(float(offsets[day])) < 0.01]
    distant = [day for day in days if abs(float(offsets[day])) >= 720]
    if len(exact) != 1 or len(distant) != 1:
        return None
    if not c.get('canonical_external_id_providers', {}).get('api_football'):
        return None
    # P33.10 independently found this CANONICAL fixture based on names + clock;
    # the provider provenance is attached to CANONICAL and never to the LFA ID.
    return exact[0]


def classify_entry(entry):
    kind = entry['kind']
    candidates = entry['candidates']
    if kind == 'OVERLAP':
        supported_day = date_evidence(entry)
        if supported_day is not None:
            category = 'INDEPENDENT_CANONICAL_DATE_CANDIDATE'
        elif candidates:
            category = 'UNRESOLVED_MULTIPLE_OR_WEAK_CANDIDATES'
        else:
            category = 'UNRESOLVED_NO_CANONICAL_CANDIDATE'
        return {
            'lfa_id': entry['lfa_id'], 'kind': kind, 'status': category,
            'supported_canonical_utc_day': supported_day,
            'lfa_kickoff_date_verified': False,
            'lfa_identity_mapping_verified': False,
            'candidate_canonical_match_ids': [x['canonical_match_id'] for x in candidates],
        }
    if kind == 'PROSPECTIVE_ARCHIVE':
        return {
            'lfa_id': entry['lfa_id'], 'kind': kind,
            'status': 'STALE_ARCHIVE_CANDIDATE_HTTP_NOT_AUTHORIZED',
            'supported_canonical_utc_day': None,
            'lfa_kickoff_date_verified': False,
            'lfa_identity_mapping_verified': False,
            'candidate_canonical_match_ids': [x['canonical_match_id'] for x in candidates],
        }
    if kind == 'P32_ONE_MATCH':
        return {
            'lfa_id': entry['lfa_id'], 'kind': kind,
            'status': 'ONE_MATCH_P32_CLOSED_NOT_POPULATION_EVIDENCE',
            'supported_canonical_utc_day': None,
            'lfa_kickoff_date_verified': False,  # Frozen LFA calendar corroborated; no independent LFA-ID match
            'lfa_identity_mapping_verified': False,
            'candidate_canonical_match_ids': [x['canonical_match_id'] for x in candidates],
        }
    raise ValueError(f'Unexpected entry kind: {kind}')


def construct_report(source_10, source_11, sha10, sha11):
    if (source_10.get('protocol') != 'LFA_P33_10_PRODUCTION_READ_ONLY_CROSSMATCH'
            or source_11.get('protocol') != 'LFA_P33_11_CANONICAL_PROVENANCE_READ_ONLY'
            or source_10.get('production_database') != 'football_predictor'
            or source_11.get('p33_10_sha256') != sha10
            or source_10.get('overlap_lfa_ids') != OVERLAP_N
            or source_10.get('prospective_lfa_ids') != PROSPECTIVE_N
            or source_10.get('unique_targets') != TOTAL_N
            or source_10.get('direct_external_hits')
            or source_10.get('direct_link_hits')
            or source_10.get('canonical_rows_scanned', 0) <= 0):
        raise ValueError('Frozen report protocols, population or hash chain mismatch')
    entries = source_11.get('rows')
    if not isinstance(entries, list) or len(entries) != TOTAL_N:
        raise ValueError('Frozen P33.11 population mismatch')
    identities = [e['lfa_id'] for e in entries]
    if len(set(identities)) != TOTAL_N:
        raise ValueError('Duplicate LFA IDs in frozen P33.11 cohort')
    kinds = Counter(e['kind'] for e in entries)
    if kinds != {'OVERLAP': 34, 'PROSPECTIVE_ARCHIVE': 10, 'P32_ONE_MATCH': 1}:
        raise ValueError('Frozen P33.11 cohort structure drift')
    decisions = [classify_entry(e) for e in entries]
    counts = Counter(d['status'] for d in decisions)
    if (counts['INDEPENDENT_CANONICAL_DATE_CANDIDATE'] != 9
            or counts['UNRESOLVED_NO_CANONICAL_CANDIDATE'] != 25
            or counts['STALE_ARCHIVE_CANDIDATE_HTTP_NOT_AUTHORIZED'] != 10
            or counts['ONE_MATCH_P32_CLOSED_NOT_POPULATION_EVIDENCE'] != 1):
        raise ValueError('Unexpected evidence counts: frozen analysis should not silently drift')
    days = Counter(d['supported_canonical_utc_day'] for d in decisions
                   if d.get('supported_canonical_utc_day') is not None)
    if days != {'2026-10-09': 4, '2026-10-10': 5}:
        raise ValueError('Independent date candidate distribution changed')
    return {
        'protocol': PROTOCOL,
        'generated_at_utc': datetime.now(timezone.utc).isoformat(),
        'source_p33_10_sha256': sha10,
        'source_p33_11_sha256': sha11,
        'direct_verified_lfa_mappings': 0,
        'cohort': dict(kinds),
        'classification_counts': dict(counts),
        'candidate_utc_day_distribution': dict(days),
        'decisions': decisions,
        'interpretation': (
            '9 canonical fixture date candidates corroborated by pre-existing '
            'API-Football mappings; none is a confirmed LFA-to-canonical mapping. '
            '25 overlapping LFA IDs unresolved. Calendar response dates MUST NOT '
            'be promoted to match kickoff dates. This dataset cannot measure '
            'population coverage or incremental LFA predictive value.'
        ),
        'next_gate': {
            'http': 'HOLD_UNTIL_PROVIDER_BALANCE_VERIFIED_AND_NEW_FROZEN_COHORT',
            'mapping': 'NO_AUTOMATIC_LFA_MATCH_LINKING',
            'training': 'NO_UNVERIFIED_KICKOFF_OR_IDENTITY_USE',
            'evaluation': 'REQUIRE_PER_ENDPOINT_TIMESTAMPS_AND_PROVIDER_OVERLAP',
        },
        'restrictions': [
            'HTTP 0', 'DB QUERIES 0', 'DB WRITES 0', 'NO_MAPPING_PROMOTION',
            'IMMUTABLE_RAW_UNCHANGED', 'MODEL 0', 'PRODUCT 0',
        ],
    }


def main():
    import lfa_p32_prematch_prospective_probe as p32
    directory = p32.RUN.parent / 'p33_crossprovider_forensic_v1'
    src10 = directory / 'p33_10_production_readonly_report_v1.json'
    src11 = directory / 'p33_11_canonical_provenance_v1.json'
    out = directory / 'p33_12_identity_quality_gate_v1.json'
    if out.exists():
        raise RuntimeError(f'Immutable report already exists: {out}')
    doc10, doc11 = read_json(src10), read_json(src11)
    sha10, sha11 = sha_file(src10), sha_file(src11)
    result = construct_report(doc10, doc11, sha10, sha11)
    # Reuse project write-once primitive: no partial overwrite on reruns.
    p32.p30.write_once(out, result)
    print('===== LFA P33.12 / IDENTITY QUALITY GATE =====')
    print('OVERLAP:', result['cohort']['OVERLAP'])
    print('CANONICAL DATE CANDIDATES:', result['classification_counts']['INDEPENDENT_CANONICAL_DATE_CANDIDATE'])
    print('UTC-DAY CANDIDATES:', result['candidate_utc_day_distribution'])
    print('UNRESOLVED:', result['classification_counts']['UNRESOLVED_NO_CANONICAL_CANDIDATE'])
    print('FROZEN PROSPECTIVE:', result['cohort']['PROSPECTIVE_ARCHIVE'], 'HTTP_NOT_AUTHORIZED')
    print('VERIFIED LFA IDENTITY MAPPINGS: 0')
    print('HTTP HOLD: UNVERIFIED PROVIDER BALANCE; NO NEW COHORT')
    print('REPORT:', out)
    print('HTTP 0 / DB 0 / RAW UNCHANGED / MODEL 0 / PRODUCT 0')


if __name__ == '__main__':
    main()
