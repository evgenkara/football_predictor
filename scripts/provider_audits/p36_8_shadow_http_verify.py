#!/usr/bin/env python3
"""P36.8 read-only cross-attestation of real P36.7 HTTP archives and P35 receipts.

Reads only existing append-only HTTP archives and P35 receipts; never sends HTTP,
queries databases, touches quota files, or modifies existing receipts.
"""
from __future__ import annotations
import argparse
from datetime import datetime, timezone, timedelta
import json
from pathlib import Path
import p36_7_immutable_http_observer as observer
import p36_7_lineup_shadow_observed as lineup

ROOT = Path(__file__).resolve().parents[2]
HTTP_ROOT = ROOT / 'artifacts/provider_audits/p36_7_api_football_http_observations'
LINEUP_ROOT = lineup.RUN_ROOT


def utc(value):
    x = datetime.fromisoformat(value)
    if x.tzinfo is None:
        raise ValueError('Naive UTC timestamp')
    return x.astimezone(timezone.utc)


def pair_receipt(http_data: dict, body: bytes, lineup_data: dict, attempt_bytes: bytes):
    """Validate correspondence without mutating or claiming immutable DB provenance."""
    import hashlib
    req = http_data['request']
    target = lineup_data['target']
    if req['method'] != 'GET' or req['endpoint'] != 'fixtures/lineups':
        raise ValueError('Endpoint mismatch')
    if str(req['parameters'].get('fixture')) != str(target['external_fixture_id']):
        raise ValueError('Fixture ID mismatch')
    if hashlib.sha256(attempt_bytes).hexdigest() != lineup_data['attempt_sha256']:
        raise ValueError('Attempt hash mismatch')
    payload = json.loads(body)
    if not isinstance(payload, dict) or lineup_data['payload'] != payload:
        raise ValueError('Transport payload != collector payload')
    if lineup.digest(payload) != lineup_data['payload_sha256']:
        raise ValueError('JSON digest mismatch')
    if lineup.parse_lineup_payload(payload) != lineup_data['lineup_summary']:
        raise ValueError('Lineup summary mismatch')
    start = utc(json.loads(attempt_bytes)['started_at_utc'])
    observed = utc(http_data['observed_at_utc'])
    complete = utc(lineup_data['completed_at_utc'])
    kickoff = utc(target['kickoff_utc'])
    if not start <= observed <= complete:
        raise ValueError('HTTP observation outside attempt/receipt interval')
    cutoff_minutes = lineup.CUTOFF_MINUTES[target['horizon']]
    causal = complete <= kickoff - timedelta(minutes=cutoff_minutes)
    if causal != lineup_data['causal_for_requested_cutoff']:
        raise ValueError('Cutoff eligibility mismatch')
    if (complete < kickoff) != (lineup_data['causality'] == 'PRE_KICKOFF'):
        raise ValueError('Kickoff causality mismatch')
    return {'fixture_id': str(target['external_fixture_id']),
            'canonical_id': target['canonical_match_id'],
            'horizon': target['horizon'],
            'http_status': http_data['http_status'],
            'http_observed_at': observed.isoformat(),
            'completed_at': complete.isoformat(),
            'observed_t_minus_minutes': round((kickoff - observed).total_seconds()/60, 3),
            'causal_for_requested_cutoff': causal,
            'lineup_status': lineup_data['lineup_summary']['status'],
            'xi_counts': lineup_data['lineup_summary']['xi_counts'],
            'body_sha256': http_data['body_sha256']}


def audit(http_root: Path = HTTP_ROOT, lineup_root: Path = LINEUP_ROOT):
    http_paths = sorted(http_root.glob('*/*.json.gz'))
    receipts = []
    for path in sorted(lineup_root.glob('*/*.receipt.json')):
        attempt = path.with_name(path.name.replace('.receipt.json', '.attempt.json'))
        if not attempt.is_file():
            continue
        try:
            info = json.loads(path.read_text())
            receipts.append((path, info, attempt.read_bytes()))
        except (OSError, json.JSONDecodeError):
            continue
    matches = []
    for http_path in http_paths:
        try:
            http_data, body = observer.verify_receipt(http_path)
            candidates = []
            for receipt_path, receipt, attempt in receipts:
                try:
                    result = pair_receipt(http_data, body, receipt, attempt)
                except (ValueError, TypeError, KeyError, IndexError, json.JSONDecodeError):
                    continue
                candidates.append((str(receipt_path), result))
            if len(candidates) == 1:
                path, result = candidates[0]
                matches.append({'http_receipt': str(http_path),
                                'lineup_receipt': path, **result})
                print('VERIFIED_REAL_HTTP:', json.dumps(result, sort_keys=True))
            else:
                print('UNPAIRED_OR_AMBIGUOUS:', http_path.name, 'CANDIDATES:', len(candidates))
        except (ValueError, TypeError, KeyError, OSError, json.JSONDecodeError) as exc:
            print('HTTP_RECEIPT_INVALID:', http_path.name, type(exc).__name__)
    print('REAL_HTTP_RECEIPTS:', len(http_paths),
          'CRYPTOGRAPHICALLY_PAIRED:', len(matches),
          'LINEUP_RECEIPTS:', len(receipts))
    print('READ ONLY / HTTP 0 / DB 0 / QUOTA 0')
    return len(http_paths), matches


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--http-root', type=Path, default=HTTP_ROOT)
    parser.add_argument('--lineup-root', type=Path, default=LINEUP_ROOT)
    args = parser.parse_args()
    audit(args.http_root, args.lineup_root)


if __name__ == '__main__':
    main()
