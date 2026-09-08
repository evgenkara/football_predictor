"""ML-007A blocked readiness audit: local source, CSV header and metadata only.

Run with python -m predictions.services.multi_market_target_readiness.
No Django setup, dataset body, provider client, or model imports are needed.
This audit deliberately cannot register targets, even if given extra columns.
"""
import csv
import hashlib
import json
from datetime import datetime, timezone
from pathlib import Path


ROOT = Path(__file__).resolve().parents[2]
DATASET = Path('datasets/ml003b_core_train2020_2023_validation2024.csv')
OUTPUT = Path('artifacts/ml/ml007a_multi_market_target_readiness.json')
START = datetime(2020, 1, 1, tzinfo=timezone.utc)
END = datetime(2025, 1, 1, tzinfo=timezone.utc)
CANDIDATES = (
    'BTTS', 'OVER_1_5', 'OVER_2_5', 'OVER_3_5',
    'HOME_OVER_0_5', 'HOME_OVER_1_5', 'AWAY_OVER_0_5', 'AWAY_OVER_1_5',
)
SOURCES = {
    'football/models.py': 'Match.status, home_score, away_score: no period-specific scalar fields.',
    'data_collector/api_football/global_collector.py':
        'STATUS_MAP; match creation and _refresh_match copy goals.home/away; '
        '_base_fixture and _store_detail_rows preserve supplied score/status in raw JSON.',
    'data_collector/management/commands/backfill_api_football.py':
        'Legacy creation also copies goals.home/away; existing canonical matches can be linked.',
    'data_collector/management/commands/normalize_api_football_global.py':
        'Statistics normalization writes MatchStatistics with raw_source; does not establish regulation Match scores.',
    'predictions/services/global_dataset.py':
        'GlobalDatasetBuilder._queryset, _is_target, iter_rows; TARGET_COLUMNS and targets.',
    'predictions/services/readiness.py': 'ML-001 SCORED and CORE eligibility.',
}


def guard_development_timestamp(value):
    """Reject unknown/naive/out-of-window timestamps before any outcome access."""
    stamp = datetime.fromisoformat(value)
    if stamp.tzinfo is None or not START <= stamp < END:
        raise ValueError('Only timezone-aware kickoffs in [2020-01-01, 2025-01-01) allowed')
    return stamp


def inspect_metadata(dataset):
    metadata = json.loads(dataset.with_suffix('.report.json').read_text(encoding='utf-8'))
    if metadata.get('schema_version') != 'global_api_football_v1' or not metadata.get('complete'):
        raise ValueError('Require a complete ML-002 global_api_football_v1 export')
    for key in ('from', 'to'):
        guard_development_timestamp(metadata['date_range'][key] + 'T00:00:00+00:00')
    first = guard_development_timestamp(metadata['first_kickoff'])
    last = guard_development_timestamp(metadata['last_kickoff'])
    if first > last or metadata['date_range']['from'] > metadata['date_range']['to']:
        raise ValueError('Invalid metadata interval')
    # Header only. Never iterate rows, even if metadata is incorrect about the body.
    with dataset.open(encoding='utf-8', newline='') as stream:
        columns = next(csv.reader(stream))
    expected = [*metadata['metadata_columns'], *metadata['feature_columns'], *metadata['target_columns']]
    if columns != expected or len(columns) != len(set(columns)):
        raise ValueError('CSV header does not match export metadata')
    if any(name.startswith('target_') for name in metadata['feature_columns']):
        raise ValueError('Target feature leakage in metadata')
    if set(metadata['feature_columns']) & set(metadata['target_columns']):
        raise ValueError('Target feature leakage in metadata')
    count = metadata['row_count']
    if type(count) is not int or count < 0:
        raise ValueError('Invalid metadata row count')
    return metadata, columns


def build_report(root=ROOT):
    metadata, columns = inspect_metadata(root / DATASET)
    count = metadata['row_count']
    unavailable = 'Not computed: regulation score semantics and source columns are unavailable; no labels read.'
    quality = dict(
        ready=False, status='BLOCKED_SCORE_SEMANTICS',
        eligible_rows=None, registered_target_rows=0,
        missing_source_rows=count,
        missing_source_rows_basis='Metadata row count: regulation/status columns absent from entire schema.',
        invalid_score_rows=None, negative_scores=None,
        ambiguous_score_semantics_rows=None, semantics_unverified_rows=count,
        ambiguity_note='Actual AET/PEN counts undetectable in CSV; unverified does not mean all matches had extra time.',
        target_class_counts=None, positive_rate=None, reason=unavailable,
    )
    return {
        'audit_version': 'ml007a_multi_market_target_readiness_v1',
        'status': 'MULTI_MARKET_TARGET_READINESS_AUDIT',
        'verdict': 'BLOCKED_SCORE_SEMANTICS',
        'dataset': {
            'path': str(DATASET), 'schema_version': metadata['schema_version'],
            'metadata_row_count': count, 'row_count_verified_against_body': False,
            'date_range': metadata['date_range'], 'metadata_columns': metadata['metadata_columns'],
            'target_columns': metadata['target_columns'], 'csv_columns': len(columns),
            'feature_columns_count': len(metadata['feature_columns']),
            'inspection': 'Export metadata and CSV header only; zero outcome rows read; no rebuild.',
        },
        'source_evidence': {
            path: {'sha256': hashlib.sha256((root / path).read_bytes()).hexdigest(), 'finding': finding}
            for path, finding in SOURCES.items()
        },
        'score_semantics': {
            'safe_for_regulation_markets': False,
            'canonical_mapping': 'API-Football top-level goals.home/away copied verbatim into Match.home_score/away_score.',
            'dataset_mapping': 'target_home_goals/target_away_goals copy canonical scores; existing binary labels derive from them.',
            'regulation_guaranteed': False,
            'extra_time_inclusion': 'Not distinguished or converted by project code.',
            'penalty_inclusion': 'No explicit penalty addition/subtraction; provider goals interpretation is not established by code.',
            'limitation': 'Code proves the source mapping, not a 90-minute score contract. No provider payloads or external documentation read.',
        },
        'eligibility': {
            'source': 'ML-001 CORE/SCORED; ML-002 GlobalDatasetBuilder._queryset and _is_target',
            'rule': 'Canonical status=finished; non-null, nonnegative home/away scores; '
                    'non-null distinct teams; tournament and season present; season belongs to tournament; '
                    'API-Football external match mapping present; kickoff in the development interval.',
            'reused_without_changes': True,
            'csv_limitation': 'Canonical/provider status and season-tournament relationship cannot be revalidated from export alone.',
            'new_exclusions_applied': False,
        },
        'target_registry': {
            'proposed_identity': 'global_api_football_market_targets_v1',
            'identity': None, 'status': 'NOT_REGISTERED', 'targets': [],
            'reason': 'All candidates depend on unconfirmed regulation scores. No executable target specifications created.',
            'push_markets_registered': False, 'handicaps_registered': False,
        },
        'targets': {name: dict(quality) for name in CANDIDATES},
        'temporal_balance': {
            name: {period: {'class_counts': None, 'positive_rate': None, 'reason': unavailable}
                   for period in ('2020', '2021', '2022', '2023', '2024', 'overall_2020_2024')}
            for name in CANDIDATES
        },
        'competition_coverage': {
            name: dict(tournaments_represented=None, top_competition_share=None,
                       top_5_share=None, top_10_share=None, reason=unavailable)
            for name in CANDIDATES
        },
        'extra_time_penalty_semantics': {
            'FT': 'Mapped to finished.', 'AET': 'Mapped to finished; original distinction lost in canonical status.',
            'PEN': 'Mapped to finished; original distinction lost in canonical status.',
            'AWD': 'Mapped to awarded; excluded by existing finished eligibility.',
            'WO': 'Mapped to walkover; excluded by existing finished eligibility.',
            'raw_preservation': 'Raw fixture storage preserves supplied score and fixture.status; availability/completeness not audited.',
            'canonical_provenance': 'External API mapping establishes identity, not exclusive score provenance; canonical matches can be shared across providers.',
            'proposed_future_rule': 'Retain existing CORE eligibility, require traceable API-Football fixture status and verified '
                'regulation score components. Use verified score.fulltime only after confirming its provider contract. '
                'Do not substitute top-level goals, score.extratime or score.penalty. Explicitly approve whether AET/PEN '
                'with valid regulation components remain eligible; otherwise record their semantic exclusion. '
                'AWD/WO remain outside finished eligibility. No such change is applied here.',
        },
        'minimal_ml002_extension': {
            'version': 'Separate future multi-market dataset version; preserve existing V1.',
            'required_columns': ['provider_status_short', 'home_regulation_goals', 'away_regulation_goals',
                                 'score_semantics_version', 'score_raw_source_id'],
            'audit_columns': ['provider_fulltime_home', 'provider_fulltime_away',
                              'provider_extratime_home', 'provider_extratime_away',
                              'provider_penalty_home', 'provider_penalty_away'],
            'prerequisites': 'Confirm raw field contracts and availability, define explicit special-status policy, '
                             'reject null/noninteger/negative regulation scores, retain raw traceability without rewriting raw data.',
            'rebuild_performed': False,
        },
        'leakage_safety': {
            'rule': 'Targets may use final match outcomes; features may use only information available before kickoff.',
            'target_fields_in_feature_columns': False,
            'frozen_core_compact_inputs_modified': False,
        },
        'blockers': ['Canonical scores do not guarantee regulation semantics for finished FT/AET/PEN population.',
                     'CSV lacks original provider status, regulation components and score provenance.'],
        'warnings': ['Existing ML-002 market labels are canonical prediction outcomes, not certified betting settlement labels.',
                     'Null statistics mean unavailable, not zero. Metadata counts are not body-verified.',
                     'No safely-defined target population exists; temporal balance and competition concentration are not assessable.'],
        'future_priority': ['BTTS', 'OVER_2_5', 'OVER_1_5', 'OVER_3_5', 'team totals'],
        'next_safe_step': 'Authorize a separate ML-002 regulation-score provenance extension and resolve score semantics; '
                          'rerun readiness before ML-007B BTTS / O-U 2.5 baselines on 2020-2024 only.',
        'safety': dict(outcome_rows_read=0, database_reads=0, database_writes=0,
                       network_requests=0, model_fits=0, dataset_rebuilt=False),
        'v1_final_holdout': {'protocol': 'magicscore_1x2_hgb_compact_v1', 'untouched': True,
                            'guard': '[2020-01-01, 2025-01-01); metadata checked before opening CSV header; body never read.'},
    }


def console_report(report):
    lines = ['MAGICSCORE MULTI-MARKET TARGET READINESS', '', 'SCORE SEMANTICS',
             report['score_semantics']['canonical_mapping'],
             'Regulation score contract: UNCONFIRMED', '',
             'TARGET                  READY   ROWS      POSITIVE RATE']
    lines.extend(f'{name:<24}NO      N/A       N/A' for name in CANDIDATES)
    lines.extend(['', 'TEMPORAL STABILITY', '2020-2024: unavailable; no target labels inspected.',
                  '', 'EXTRA TIME / PENALTIES', 'FT/AET/PEN -> finished; AWD -> awarded; WO -> walkover.',
                  '', 'BLOCKERS', *report['blockers'], '', 'NEXT RECOMMENDED MARKET',
                  'BTTS, then O/U 2.5, conditional on resolving semantics. ML-007B is blocked.',
                  '', '2025 V1: UNTOUCHED', 'Report: ' + str(OUTPUT)])
    return '\n'.join(lines)


def main():
    report = build_report()
    destination = ROOT / OUTPUT
    if destination.is_symlink() or destination.resolve().parent != ROOT / 'artifacts/ml':
        raise ValueError('Audit output must remain in artifacts/ml')
    destination.parent.mkdir(parents=True, exist_ok=True)
    destination.write_text(json.dumps(report, indent=2, allow_nan=False) + '\n', encoding='utf-8')
    print(console_report(report))


if __name__ == '__main__':
    main()
