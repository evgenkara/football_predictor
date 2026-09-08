"""ML-007A3 offline, score-free provenance investigation; optional operator metadata export.

The default command never connects to PostgreSQL. Metadata export is a separate,
explicit operator action and selects no score/status/label fields or full payloads.
"""
import argparse
import csv
import hashlib
import json
from collections import Counter
from datetime import datetime, timezone
from itertools import zip_longest
from pathlib import Path
from zoneinfo import ZoneInfo

from predictions.services.market_score_source import START, END, development_kickoff
from predictions.services.market_target_population import (
    BLOCKING_REASONS, QUARANTINE_REASON, PostgresSource, identities, identity_update, reconcile_reasons, sha256,
)

DEFAULT_SIDECAR = 'datasets/ml007a2_market_targets_2020_2024.csv'
DEFAULT_FEATURES = 'datasets/ml003b_core_train2020_2023_validation2024.csv'
DEFAULT_AUDIT = 'artifacts/ml/ml007a2_market_target_population.json'
DEFAULT_OUTPUT = 'artifacts/ml/ml007a3_market_provenance_forensics.json'
CAUSES = ('FEATURE_CANONICAL_ID_MISMATCH', 'EXTERNAL_LINK_MISMATCH', 'RAW_FIXTURE_ID_MISMATCH',
          'STALE_RAW_ATTACHMENT', 'KICKOFF_TIMEZONE_OR_PARSING', 'KICKOFF_PROVIDER_REVISION',
          'DUPLICATE_OR_RELINKED_FIXTURE', 'SOURCE_DATA_INCONSISTENCY', 'UNKNOWN')


def dump_new(path, value):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open('x', encoding='utf-8') as stream:
        json.dump(value, stream, indent=2, allow_nan=False)
        stream.write('\n')


def classify(row):
    """Classify observations, never infer which historical actor changed data."""
    canonical = row.get('canonical_match_id')
    if canonical is None:
        return 'UNKNOWN'
    if canonical != row['feature_match_id']:
        return 'FEATURE_CANONICAL_ID_MISMATCH'
    links, raws = row.get('external_match_id_linkage'), row.get('raw_sources')
    if links is None or raws is None:
        return 'UNKNOWN'
    if len(links) > 1 or len(raws) > 1:
        return 'DUPLICATE_OR_RELINKED_FIXTURE'
    if len(links) != 1 or links[0]['match_id'] != canonical or links[0]['external_id'] != row['api_football_external_fixture_id']:
        return 'EXTERNAL_LINK_MISMATCH'
    if len(raws) != 1:
        return 'UNKNOWN'
    raw = raws[0]
    if raw.get('response_length', 1) != 1:
        return 'SOURCE_DATA_INCONSISTENCY'
    if raw['match_id'] != canonical:
        return 'STALE_RAW_ATTACHMENT'
    if str(raw.get('fixture_id')) != row['api_football_external_fixture_id'] or str(raw.get('parameter_fixture_id')) != row['api_football_external_fixture_id']:
        return 'RAW_FIXTURE_ID_MISMATCH'
    try:
        feature = development_kickoff(row['feature_kickoff'])
        current = development_kickoff(row['canonical_kickoff'])
        provider = development_kickoff(raw['kickoff'])
    except (ValueError, TypeError, KeyError):
        return 'SOURCE_DATA_INCONSISTENCY'
    if str(row.get('canonical_tournament_id')) != str(row['feature_tournament_id']):
        return 'SOURCE_DATA_INCONSISTENCY'
    if feature != current or feature != provider:
        return 'SOURCE_DATA_INCONSISTENCY'  # revision is not proven by unequal dates
    zone = row.get('session_timezone')
    if zone:
        local = feature.astimezone(ZoneInfo(zone))
        if local != feature and (local - feature).total_seconds() == 0:
            return 'KICKOFF_TIMEZONE_OR_PARSING'
    return 'UNKNOWN'  # current equality alone does not explain the old snapshot


def delta(left, right):
    if left is None or right is None:
        return None
    try:
        return (development_kickoff(left) - development_kickoff(right)).total_seconds()
    except (ValueError, TypeError):
        return None


def build_report(features, sidecar, audit_path, metadata_path=None):
    audit = json.loads(Path(audit_path).read_text())
    meta = audit['metadata']
    if meta['date_from'] != START.isoformat() or meta['date_to_exclusive'] != END.isoformat():
        raise ValueError('Only a development snapshot is accepted')
    for path, key in ((features, 'development_source_csv_sha256'), (sidecar, 'target_sidecar_sha256')):
        if sha256(path) != meta[key]:
            raise ValueError('Snapshot hash mismatch: ' + key)
    extra = json.loads(Path(metadata_path).read_text()) if metadata_path else None
    if extra and extra['audit_sidecar_sha256'] != meta['target_sidecar_sha256']:
        raise ValueError('Metadata belongs to a different sidecar')
    extra_rows = {} if extra is None else {r['feature_match_id']: r for r in extra['rows']}
    combinations, reasons, hard = Counter(), Counter(), Counter()
    affected, overlap = [], []
    total = safe = 0
    digest = hashlib.sha256()
    with Path(sidecar).open(newline='', encoding='utf-8') as stream:
        for identity, side in zip_longest(identities(features), csv.DictReader(stream)):
            if identity is None or side is None:
                raise ValueError('Feature/sidecar population length mismatch')
            kickoff = development_kickoff(side['kickoff'])
            if (str(identity['match_id']) != side['match_id'] or kickoff != identity['kickoff']
                    or side['provider'] != 'api_football' or identity['external_id'] != side['provider_external_id']):
                raise ValueError('Feature/sidecar identity mismatch')
            total += 1
            identity_update(digest, identity['match_id'])
            issues = side['unavailable_reason'].split('|') if side['unavailable_reason'] else []
            eligible = side['market_target_eligible']
            if eligible not in ('0', '1') or bool(issues) != (eligible == '0') or len(set(issues)) != len(issues):
                raise ValueError('Invalid eligibility/reason accounting')
            safe += int(eligible)
            if issues:
                combinations['|'.join(sorted(issues))] += 1
            reasons.update(issues)
            hard.update(set(issues) & BLOCKING_REASONS)
            if len(issues) > 1:
                overlap.append(dict(match_id=identity['match_id'], reasons=sorted(issues)))
            if not set(issues) & BLOCKING_REASONS:
                continue
            local = kickoff.astimezone(ZoneInfo('Europe/Kiev'))
            row = dict(feature_match_id=identity['match_id'], feature_kickoff=kickoff.isoformat(),
                feature_tournament_id=identity['tournament_id'], canonical_match_id=None,
                canonical_kickoff=None, canonical_tournament_id=None,
                api_football_external_fixture_id=identity['external_id'],
                external_match_id_linkage=None, raw_sources=None,
                raw_match_data_row_id=int(side['market_raw_source_id']) if side['market_raw_source_id'] else None,
                raw_fixture_payload_fixture_id=None, raw_fixture_kickoff=None,
                source_payload_sha256=side['source_payload_sha256'] or None,
                original_reasons=issues, evidence_status='INCOMPLETE_SNAPSHOT_METADATA',
                identity_responsibility='F_INSUFFICIENT_EVIDENCE',
                dst_fold_reproduction=dict(zone='Europe/Kiev', local_timestamp=local.isoformat(),
                    fold=local.fold, cross_zone_equal=local == kickoff,
                    delta_seconds=(local-kickoff).total_seconds(),
                    is_production_canonical_observation=False))
            observed = extra_rows.get(identity['match_id'])
            if observed:
                if observed['feature_kickoff'] != row['feature_kickoff'] or observed['api_football_external_fixture_id'] != row['api_football_external_fixture_id']:
                    raise ValueError('Metadata feature identity mismatch')
                for key in ('canonical_match_id', 'canonical_kickoff', 'canonical_tournament_id',
                            'external_match_id_linkage', 'raw_sources', 'session_timezone'):
                    row[key] = observed[key]
                row['evidence_status'] = 'LATER_READ_ONLY_METADATA_SNAPSHOT_NOT_HISTORICAL_PROOF'
                if len(row['raw_sources']) == 1:
                    raw = row['raw_sources'][0]
                    row.update(raw_fixture_payload_fixture_id=raw['fixture_id'], raw_fixture_kickoff=raw['kickoff'])
            row['mismatch_classification'] = classify(row)
            row['delta_seconds'] = dict(canonical_minus_feature=delta(row['canonical_kickoff'], row['feature_kickoff']),
                raw_minus_feature=delta(row['raw_fixture_kickoff'], row['feature_kickoff']),
                raw_minus_canonical=delta(row['raw_fixture_kickoff'], row['canonical_kickoff']))
            affected.append(row)
    if (total != audit['population']['feature_rows'] or total != audit['population']['sidecar_rows']
            or safe != audit['common_eligible_rows'] or dict(reasons) != audit['unavailable_reasons']
            or digest.hexdigest() != audit['population']['feature_match_ids_sha256']
            or digest.hexdigest() != audit['population']['sidecar_match_ids_sha256']):
        raise ValueError('Recomputed population/accounting differs from audit')
    # Detect concurrent changes, including changes after the initial digest check.
    if sha256(features) != meta['development_source_csv_sha256'] or sha256(sidecar) != meta['target_sidecar_sha256']:
        raise ValueError('Inputs changed during forensic scan')
    identity_rows = [r for r in affected if 'CANONICAL_IDENTITY_MISMATCH' in r['original_reasons']]
    return dict(task='ML-007A3', overall_verdict='BLOCKED',
        evidence=dict(audit_generated_at=meta['generated_at'], sidecar_sha256=meta['target_sidecar_sha256'],
            feature_sha256=meta['development_source_csv_sha256'], feature_rows=total, eligible_rows=safe,
            one_sidecar_row_per_feature_row=True, ordered_identity_sha256=digest.hexdigest(),
            metadata_snapshot=extra.get('generated_at') if extra else None,
            limitation='Original rejections omit canonical/raw metadata and payload hashes. Null means not observed; no invented timestamps or hashes.'),
        hard_blockers_before=dict(hard),
        root_causes=dict(confirmed_code_defect='DST-fold cross-zone datetime equality in canonical tuple comparison; UTC normalization fixes exact-instant comparison without tolerance.',
            observed_classification_counts={k: sum(r['mismatch_classification'] == k for r in affected) for k in CAUSES},
            identity_rows_matching_synthetic_dst_signature=sum(not r['dst_fold_reproduction']['cross_zone_equal'] for r in identity_rows),
            attribution='DST signature is evidence for a hypothesis, not canonical/provider identity proof.',
            identity_responsibility_counts={k: len(identity_rows) if k == 'F_INSUFFICIENT_EVIDENCE' else 0 for k in (
                'A_FEATURE_ROW_WRONG', 'B_EXTERNAL_LINK_WRONG', 'C_RAW_ASSOCIATION_WRONG',
                'D_PROVIDER_ID_REPLACED', 'E_AUDIT_EXTRACTION_WRONG', 'F_INSUFFICIENT_EVIDENCE')}),
        kickoff_mismatches=[r for r in affected if 'KICKOFF_MISMATCH' in r['original_reasons']],
        identity_mismatches=identity_rows,
        join_logic_audit=dict(join_keys='Canonical PK -> ExternalMatchId.match_id and RawMatchData.match_id; dictionaries keyed by canonical ID, not positional joins.',
            provider_filter="api_football on mappings and raw; data_type='fixture' on raw",
            duplicate_handling='Mapping aliases and multiple raw fixture rows explicitly block. No arbitrary first/latest source; ordering cannot select a different winner.',
            constraints='Raw unique(match,provider,data_type); mapping unique(provider,external_id), not unique(match,provider).',
            external_identity='Feature external ID must equal sole mapping; fixture.id and parameters.id checked by contract after raw kickoff guard.',
            canonical_reason='CANONICAL_IDENTITY_MISMATCH compares kickoff AND tournament_id, not a different canonical PK.',
            fixed='Normalize canonical datetime to UTC before exact tuple comparison. All identity, tournament, raw kickoff and score guards retained.',
            unresolved='Stored canonical timestamps/tournaments, session timezone, raw fixture IDs/dates and linkage are absent from rejected snapshot rows.'),
        unavailable_reconciliation=dict(**reconcile_reasons(combinations), marginal_reason_counts=dict(reasons),
            multi_reason_row_metadata=overlap, accounting_bug=False),
        hard_blockers_after=dict(hard),
        warnings=dict(semantic_unavailable_reasons={k: v for k, v in reasons.items()
                                                   if k not in BLOCKING_REASONS and k != QUARANTINE_REASON},
            quarantined_provenance_unavailable={k: v for k, v in reasons.items() if k == QUARANTINE_REASON},
            policy='AET/PEN fail closed. A4 raw-kickoff quarantine remains explicit and separate from semantic exclusions. No tolerance added.',
            kickoff_revision_rule_proposal='Only after independent fixture/link identity and authoritative dated schedule-revision evidence: retain all timestamps, preserve feature cutoff validity and record explicit revision provenance. No rule implemented.'),
        recommended_action='Operator: export score-free metadata for these IDs, then rebuild A2 to NEW paths with UTC comparison. Reinspect every blocker. Do not repair DB or start ML-007B without verified readiness.',
        safety=dict(database_reads=0, database_writes=0, external_api_requests=0, model_training=False,
                    labels_2025_read=False, frozen_1x2_modified=False))


def export_metadata(report_path, output, source_factory=PostgresSource):
    """Operator only. No scores/full payload selected, including out-of-period raw rows."""
    report = json.loads(Path(report_path).read_text())
    rows = report['identity_mismatches'] + report['kickoff_mismatches']
    by_id = {}
    for row in rows:
        development_kickoff(row['feature_kickoff'])  # before opening connection
        by_id[row['feature_match_id']] = row
    if Path(output).exists():
        raise ValueError('Existing metadata snapshot is protected')
    result = []
    with source_factory() as source:
        conn = source.connection
        zone = next(iter(conn.execute("SELECT current_setting('TimeZone')")))[0]
        # One small, bounded SELECT set per 500 affected development identities.
        selected = list(by_id.values())
        for start in range(0, len(selected), 500):
            batch = selected[start:start+500]
            ids = [r['feature_match_id'] for r in batch]
            external = [r['api_football_external_fixture_id'] for r in batch]
            original_raw_ids = [r['raw_match_data_row_id'] for r in batch if r.get('raw_match_data_row_id')]
            canonical = {r[0]: r for r in conn.execute(
                'SELECT id, start_timestamp, tournament_id FROM football_match '
                'WHERE id = ANY(%s) AND start_timestamp >= %s AND start_timestamp < %s', (ids, START, END))}
            links = list(conn.execute(
                'SELECT id, match_id, external_id FROM football_externalmatchid '
                "WHERE provider = 'api_football' AND (match_id = ANY(%s) OR external_id = ANY(%s)) ORDER BY id",
                (list(canonical), external)))
            raws = list(conn.execute(
                "SELECT id, match_id, fetched_at, data #>> '{response,0,fixture,id}', "
                "data #>> '{response,0,fixture,date}', data #>> '{parameters,id}', "
                "CASE WHEN jsonb_typeof(data->'response') = 'array' THEN jsonb_array_length(data->'response') END "
                "FROM football_rawmatchdata WHERE (match_id = ANY(%s) OR id = ANY(%s)) "
                "AND provider = 'api_football' AND data_type = 'fixture' ORDER BY id",
                (list(canonical), original_raw_ids)))
            for row in batch:
                mid = row['feature_match_id']
                can = canonical.get(mid)
                result.append(dict(feature_match_id=mid, feature_kickoff=row['feature_kickoff'],
                    api_football_external_fixture_id=row['api_football_external_fixture_id'],
                    canonical_match_id=can[0] if can else None,
                    canonical_kickoff=can[1].isoformat() if can else None,
                    canonical_tournament_id=can[2] if can else None, session_timezone=zone,
                    external_match_id_linkage=[dict(row_id=i, match_id=m, external_id=e) for i, m, e in links
                        if m == mid or e == row['api_football_external_fixture_id']],
                    raw_sources=[dict(row_id=i, match_id=m, fetched_at=f.isoformat() if f else None,
                        fixture_id=e, kickoff=k, parameter_fixture_id=p, response_length=n)
                        for i, m, f, e, k, p, n in raws
                        if m == mid or i == row.get('raw_match_data_row_id')]))
    dump_new(output, dict(generated_at=datetime.now(timezone.utc).isoformat(),
        audit_sidecar_sha256=report['evidence']['sidecar_sha256'], rows=result,
        payload_hash_semantics='Not recomputed: full payloads are deliberately not selected. Original A2 null hashes remain null.',
        temporal_limitation='Later snapshot; does not establish historical linkage or schedule revisions.'))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--features', default=DEFAULT_FEATURES)
    parser.add_argument('--sidecar', default=DEFAULT_SIDECAR)
    parser.add_argument('--audit', default=DEFAULT_AUDIT)
    parser.add_argument('--output', default=DEFAULT_OUTPUT)
    parser.add_argument('--metadata')
    parser.add_argument('--export-metadata', metavar='NEW_JSON', help='OPERATOR ONLY: read-only PostgreSQL metadata export')
    parser.add_argument('--forensics', default=DEFAULT_OUTPUT)
    args = parser.parse_args()
    if args.export_metadata:
        export_metadata(args.forensics, args.export_metadata)
    else:
        if Path(args.output).exists():
            raise ValueError('Existing forensic report is protected; choose a new output')
        dump_new(args.output, build_report(args.features, args.sidecar, args.audit, args.metadata))
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
