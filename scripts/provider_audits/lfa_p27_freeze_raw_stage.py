#!/usr/bin/env python3
"""P27: freeze 20 verified LIVE FOOTBALL API raw receipts as a research import staging pack.

Run FROM /data/projects/football_predictor (the P19/P20/P21 research root):
  python -B scripts/provider_audits/lfa_p27_freeze_raw_stage.py --plan
  python -B scripts/provider_audits/lfa_p27_freeze_raw_stage.py --freeze
  python -B scripts/provider_audits/lfa_p27_freeze_raw_stage.py --verify

NO HTTP / NO DJANGO / NO DB. The --freeze mode writes only new, immutable local files.
The pack is NOT a provider_data import. 'canonical_id_research_hint' is never a SAFE link.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import sys
import tempfile
from collections import Counter
from datetime import datetime, timezone
from pathlib import Path

sys.dont_write_bytecode = True
HERE = Path(__file__).resolve().parent
if str(HERE) not in sys.path:
    sys.path.insert(0, str(HERE))

from lfa_p26c_offline_preview import (
    AUDITED_SHA256, VERSION, EXPECTED, evaluate_row, static_preflight,
)
from lfa_p20_paired_pilot import P19, COHORT, RUN as PILOT, sha as p20sha
from lfa_p21_paired_wave import RUN as WAVE
from lfa_p22_discrepancy_forensics import receipt_verified, load_and_verify_manifest

STAGE = P19 / 'p27_lfa_raw_import_stage_v1'
PACK = STAGE / 'lfa_verified_raw.jsonl'
MANIFEST = STAGE / 'manifest.json'
REQUIRED = {'pairs_normalized': 20, 'core_four': 18,
            'xg_usable': 8, 'xg_zero_pair_quarantine': 1,
            'stats_values': 376, 'conflict_fields': 1,
            'value_mismatches_vs_P25': 0}


def require(cond, message):
    if not cond:
        raise SystemExit('STOP: ' + message)


def json_bytes(obj):
    return json.dumps(obj, sort_keys=True, ensure_ascii=False, separators=(',', ':'),
                      allow_nan=False).encode('utf8')


def hexdigest(blob):
    return hashlib.sha256(blob).hexdigest()


def aware_utc(s):
    require(isinstance(s, str), 'fetched_at_utc must be text')
    try:
        dt = datetime.fromisoformat(s.replace('Z', '+00:00'))
    except ValueError:
        raise SystemExit('STOP: invalid fetched_at_utc') from None
    require(dt.tzinfo is not None and dt.utcoffset() is not None,
            'fetched_at_utc lacks explicit timezone')
    return dt.astimezone(timezone.utc).isoformat()


def packet(row, target, receipt, version, stats, conflicts):
    """Only provider-native RAW becomes stage payload. No canon link or merged fields."""
    raw = receipt['payload']
    lfa_id = str(target['external_id'])
    require(isinstance(raw, dict) and raw.get('success') is True,
            'LFA success field not verified')
    require(str((raw.get('data') or {}).get('match_id')) == lfa_id,
            'LFA source ID mismatch')
    require(receipt.get('error') in (None, ''), 'receipt has fetch error')
    require(p20sha(raw) == receipt['payload_sha256'], 'payload checksum mismatch')
    require(str(row['lfa_external_id']) == lfa_id, 'P25/P19 external mismatch')
    require(int(row['canonical_id_research_hint']) == int(target['canonical_id']),
            'P25/P19 canonical research hint mismatch')
    fetch_time = aware_utc(receipt['fetched_at_utc'])
    return {
        'storage_target': 'provider_data.ProviderRawSnapshot',
        'provider_slug': 'live_football_api',
        'capability': 'team_match_stats',
        'phase': 'postmatch',
        'endpoint': '/api/v1/live_match_details',
        'request_params': {'match_id': lfa_id, 'lang': 'en'},
        'request_key': f'lfa:p19:{lfa_id}:{receipt["payload_sha256"][:16]}',
        'external_match_id': lfa_id,
        'fetched_at_utc': fetch_time,
        'content_sha256': receipt['payload_sha256'],
        'payload': raw,
        'collector_version': 'lfa_p20_p21_paired_research_v1',
        'schema_version': version,
        'semantic_status': 'success',
        'metadata': {
            'purpose': 'RESEARCH_ONLY_FROZEN_RAW',
            'canonical_id_research_hint': int(target['canonical_id']),
            'api_fixture_id_research_hint': str(target['api_fixture_id']),
            'identity_gate': 'VALID_RESEARCH_PAIR_NOT_SAFE',
            'production_safe': False,
            'product_use': False,
            'model_use': False,
            'kickoff_timezone_assumption': 'UTC_PROVISIONAL',
            'cohort_sha256': COHORT,
            'wave': row['wave'],
            'receipt_sha256': receipt['payload_sha256'],
            'paired_api_receipt_sha256': row['sources']['API']['payload_sha256'],
            'normalizer_version': version,
            'xg_zero_pair_quarantine': conflicts.get('xg', {}).get('reason') ==
                'XG_ZERO_ZERO_PLACEHOLDER_POSSIBLE',
            'recognized_stat_keys': sorted(stats.keys()),
            'conflict_keys': sorted(conflicts.keys()),
        },
    }


def validate_packet(p):
    require(isinstance(p, dict), 'packet not a dict')
    require(p.get('provider_slug') == 'live_football_api', 'bad provider')
    require(p.get('capability') == 'team_match_stats', 'bad capability')
    require(p.get('semantic_status') == 'success', 'invalid status')
    require(p.get('metadata', {}).get('identity_gate') == 'VALID_RESEARCH_PAIR_NOT_SAFE',
            'identity must stay RESEARCH_ONLY')
    require(p.get('metadata', {}).get('production_safe') is False, 'unsafe promotion')
    require(p.get('metadata', {}).get('product_use') is False, 'product admission')
    require(p.get('metadata', {}).get('model_use') is False, 'model admission')
    require(p20sha(p.get('payload')) == p.get('content_sha256'), 'raw hash corrupted')
    require(str(p.get('external_match_id')) == str(p['payload']['data']['match_id']),
            'raw identity mismatch')
    aware_utc(p['fetched_at_utc'])
    require(len(p.get('request_key', '')) <= 255, 'request key overlong')
    return True


def stage_bytes(packets):
    require(len(packets) == 20, 'expected exactly 20 packets')
    ids = [p['external_match_id'] for p in packets]
    reqs = [p['request_key'] for p in packets]
    require(len(set(ids)) == len(set(reqs)) == 20, 'duplicate match/receipt')
    for p in packets:
        validate_packet(p)
    return b''.join(json_bytes(p) + b'\n' for p in packets)


def offline_inputs(provider_root: Path):
    root = Path.cwd().resolve()
    digest = static_preflight(provider_root, root)
    for item in (str(provider_root), str(HERE)):
        if item in sys.path:
            sys.path.remove(item)
    sys.path.insert(0, str(HERE))
    sys.path.insert(0, str(provider_root))
    from provider_data.normalizers.live_football_api import (
        normalize_statistics, VERSION as installed_version)
    from lfa_p25_shadow_projection import build
    require(installed_version == VERSION, 'wrong installed normalizer version')
    rows, pp, wp = build()
    pilot, wave, _, _ = load_and_verify_manifest()
    targets = {int(t['canonical_id']): t for t in (pilot + wave)}
    require(len(rows) == len(targets) == 20, 'P19/P20/P21 cohort changed')
    packets, counts = [], Counter()
    for row in rows:
        match_id = int(row['canonical_id_research_hint'])
        t = targets[match_id]
        wave_name = row['wave']
        require(wave_name in ('P20', 'P21'), 'unknown wave')
        run = PILOT if wave_name == 'P20' else WAVE
        lfa_rec = receipt_verified(t, run, 'LFA', None if wave_name == 'P20' else wp['wave_sha256'])
        # P25.build already rechecked BOTH provider receipts and pair identity.
        o = normalize_statistics(lfa_rec['payload'])
        core, xg, quarantine, diffs = evaluate_row(row, o)
        counts['pairs_normalized'] += 1
        counts['core_four'] += int(core)
        counts['xg_usable'] += int(xg)
        counts['xg_zero_pair_quarantine'] += int(quarantine)
        counts['stats_values'] += len(o.stats)
        counts['conflict_fields'] += len(o.conflicts)
        counts['value_mismatches_vs_P25'] += len(diffs)
        require(not diffs, f'P25/P26 disagreement on match {match_id}: {diffs}')
        packets.append(packet(row, t, lfa_rec, installed_version, o.stats, o.conflicts))
    require(all(counts[k] == expected for k, expected in REQUIRED.items()),
            f'P26C counters drifted: {dict(counts)}')
    require(set(REQUIRED) == set(EXPECTED) | {'stats_values', 'conflict_fields'},
            'unexpected P26C expected keys')
    return packets, dict(counts), pp, wp, digest


def build_manifest(blob, packets, counts, pp, wp, digest):
    return {
        'format': 'LFA_P27_VERIFIED_RESEARCH_RAW_V1',
        'purpose': 'PREPARE_ONLY_NOT_IMPORTED',
        'research_only': True,
        'production_safe': False,
        'django_writes': False,
        'cohort_sha256': COHORT,
        'pilot_sha256': pp['pilot_sha256'],
        'wave_sha256': wp['wave_sha256'],
        'normalizer_sha256': digest,
        'normalizer_version': VERSION,
        'packet_count': len(packets),
        'counts': counts,
        'pack_filename': PACK.name,
        'pack_sha256': hexdigest(blob),
        'payload_hashes': [p['content_sha256'] for p in packets],
        'external_ids': [p['external_match_id'] for p in packets],
        'instructions': ['No ProviderMatchLink creation', 'No is_safe/is_verified promotion',
                         'No ProductProjection or model writes', 'No replay without separate identity approval',
                         'No API requests', 'No automatic replacement of conflicting statistics'],
    }


def create_immutable(path: Path, data: bytes):
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, temp = tempfile.mkstemp(prefix='.p27-staging-', dir=str(path.parent))
    try:
        os.fchmod(fd, 0o600)
        with os.fdopen(fd, 'wb') as fh:
            fh.write(data)
            fh.flush()
            os.fsync(fh.fileno())
        # Atomic hard link refuses to replace any existing file.
        os.link(temp, path)
    finally:
        Path(temp).unlink(missing_ok=True)


def verify_disk(expected_pack: bytes, expected_manifest: dict):
    require(PACK.is_file() and MANIFEST.is_file(), 'staging pack or manifest missing')
    require(PACK.read_bytes() == expected_pack, 'staging pack changed')
    on_disk = json.loads(MANIFEST.read_text(encoding='utf8'))
    require(on_disk == expected_manifest, 'staging manifest changed')
    require(hexdigest(PACK.read_bytes()) == on_disk['pack_sha256'], 'SHA256 mismatch')
    return True


def main():
    parser = argparse.ArgumentParser()
    group = parser.add_mutually_exclusive_group(required=True)
    group.add_argument('--plan', action='store_true')
    group.add_argument('--freeze', action='store_true')
    group.add_argument('--verify', action='store_true')
    args = parser.parse_args()
    provider_root = Path(os.environ.get('P26_PROVIDER_WORKTREE',
                                     '/tmp/magicscore-provider-pipeline-v2')).resolve()
    packets, counts, pp, wp, digest = offline_inputs(provider_root)
    blob = stage_bytes(packets)
    manifest = build_manifest(blob, packets, counts, pp, wp, digest)
    print('P27 LFA VERIFIED RAW IMPORT STAGING / NO HTTP / NO DB')
    print('COUNTS', counts, 'RAW', len(packets))
    print('PACK_SHA256', manifest['pack_sha256'])
    if args.plan:
        print('PLAN ONLY: no files written')
    elif args.freeze:
        if PACK.exists() or MANIFEST.exists():
            verify_disk(blob, manifest)
            print('ALREADY_FROZEN: bytes verified; no overwrite')
        else:
            create_immutable(PACK, blob)
            create_immutable(MANIFEST, json.dumps(manifest, indent=2, ensure_ascii=False,
                                                 sort_keys=True).encode('utf8') + b'\n')
            verify_disk(blob, manifest)
            print('FROZEN NEW PACK; local files only')
    else:
        verify_disk(blob, manifest)
        print('VERIFIED FROZEN PACK')
    print('PACK', PACK)
    print('MANIFEST', MANIFEST)
    print('RESEARCH ONLY / HTTP 0 / DATABASE 0 / SAFE 0 / PRODUCT 0 / MODEL 0')


if __name__ == '__main__':
    main()
