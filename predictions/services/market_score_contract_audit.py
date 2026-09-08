"""ML-007A1 synthetic verification report. No DB, network, cache scan or dataset build."""
import hashlib
import json
from collections import Counter
from pathlib import Path

from predictions.services.market_score_source import SCORE_CONTRACT_VERSION, STATUS_MAPPING, resolve_market_score
from predictions.services.market_targets import TARGET_SOURCE_COLUMNS, market_targets, target_registry


ROOT = Path(__file__).resolve().parents[2]
OUTPUT = Path('artifacts/ml/ml007a1_market_score_contract.json')
FIXTURES = Path('tests/safe/fixtures/ml007a1_market_scores.json')
PROTECTED = (
    'football/models.py', 'football/services/point_in_time.py', 'football/services/elo.py',
    'data_collector/api_football/global_collector.py',
    'data_collector/management/commands/normalize_api_football_global.py',
    'predictions/services/global_dataset.py', 'predictions/services/feature_registry.py',
    'predictions/services/frozen_1x2_protocol.py', 'predictions/services/coverage_signal_audit.py',
    'predictions/services/global_1x2_baseline.py', 'predictions/services/nonlinear_challenger.py',
    'predictions/services/high_confidence_policy_audit.py', 'predictions/services/hgb_walk_forward_robustness.py',
    'predictions/services/stats_value_decomposition.py',
    'artifacts/ml/protocols/magicscore_1x2_hgb_compact_v1.freeze.json',
)


def synthetic_results():
    examples = json.loads((ROOT / FIXTURES).read_text())
    if examples['synthetic'] is not True:
        raise ValueError('Only the synthetic verification fixture set is allowed')
    results = []
    for example in examples['cases']:
        source = resolve_market_score(canonical_match_id=1, provider_external_id='101',
                                      kickoff='2024-06-01T15:00:00+00:00', raw_source_id=1,
                                      payload=example['payload'])
        results.append(dict(case=example['case'], terminal_class=source.terminal_class,
                            semantic_status=source.semantic_status, reasons=source.reasons,
                            regulation_home=source.regulation.home, regulation_away=source.regulation.away,
                            target_result=market_targets(source)))
    return results


def build_report():
    results = synthetic_results()
    return {
        'status': 'MARKET_SCORE_CONTRACT_BLOCKED',
        'implementation': 'Typed fail-closed source adapter and pure target registry implemented for verified FT only.',
        'score_contract_version': SCORE_CONTRACT_VERSION,
        'provider_fields': ['fixture.id', 'fixture.date', 'fixture.status.short', 'fixture.status.long',
                            'fixture.status.elapsed', 'goals.home', 'goals.away',
                            *[f'score.{period}.{side}' for period in ('halftime', 'fulltime', 'extratime', 'penalty')
                              for side in ('home', 'away')]],
        'status_mapping': dict(STATUS_MAPPING),
        'unknown_status_default': 'UNKNOWN -> AMBIGUOUS -> unavailable',
        'regulation_score_rule': 'FT + Match Finished + elapsed=90 + complete nonnegative integer score.fulltime; '
            'top-level goals must agree, optional halftime must not exceed fulltime, extra/penalty components must be absent. '
            'Regulation is copied ONLY from score.fulltime. All AET/PEN remain AMBIGUOUS.',
        'ambiguity_rules': ['Unverified AET/PEN fulltime contract', 'Missing fulltime or contradictory components',
                            'Negative, boolean, string, float or partially populated scores',
                            'FT with extra-time/penalty scores or unconfirmed duration/long status',
                            'Unknown status; malformed/error/multiple-fixture envelope; identity/kickoff mismatch'],
        'market_eligibility_rules': ['Existing canonical ML-001/ML-002 eligibility remains an upstream prerequisite.',
                                    'Only VERIFIED_REGULATION under this version may produce labels.',
                                    'AWD/WO/CANC, ABD/INT/SUSP and all nonfinal statuses are ineligible.',
                                    'AET/PEN are explicitly unavailable; no goals or canonical-score fallback.'],
        'raw_storage': {'model': 'RawMatchData', 'provider': 'api_football', 'data_type': 'fixture',
                        'shape': 'get=fixtures; parameters.id; errors=[]; results=1; response=[fixture row]',
                        'uniqueness': ['match', 'provider', 'data_type'],
                        'provenance': 'raw_source_id + source_payload_sha256 + external fixture ID + canonical match ID + exact UTC kickoff + contract version',
                        'mutation_limit': 'RawMatchData is updated in place by collection; raw ID alone is not an immutable snapshot. '
                                          'Adapter pins a canonical JSON payload hash; future extraction should also record fetched_at under a stable read snapshot.'},
        'inspected_local_evidence': {
            'scope': 'Local API-Football cache metadata, then guarded single-fixture 2024 envelopes; no production DB.',
            'representative_fixture_ids': [1208064, 1208060, 1208065, 1208039],
            'representative_dates': ['2024-09-21', '2024-09-15', '2024-09-21', '2024-08-24'],
            'observed_shape': 'FT / Match Finished / elapsed=90; fulltime equals goals; halftime present; extra/penalty null pairs.',
            'aet_pen_evidence': 'No locally inspected AET/PEN source establishes the fulltime regulation contract.',
            'population_audit_performed': False,
        },
        'provider_documentation': {
            'url': 'https://www.api-football.com/news/post/how-to-get-started-with-api-football-the-complete-beginners-guide',
            'supports': 'Separate halftime/fulltime/extra-time/penalty breakdown and FT/AET status distinction.',
            'does_not_establish': 'Exact fulltime semantics for AET/PEN; no extrapolation from synthetic examples.',
            'detailed_docs': 'https://www.api-football.com/documentation-v3',
            'access_limitation': 'No extractable body via web reader; direct public-page fetch returned HTTP 403.',
        },
        'target_registry': target_registry(),
        'dataset_extension_design': {
            'proposed_identity': 'global_api_football_market_v1', 'implemented_builder': False,
            'composition': 'Existing point-in-time metadata/features + separate source metadata + market labels; '
                           'existing V1 binary goals targets are not used for market labels.',
            'source_columns': TARGET_SOURCE_COLUMNS,
            'raw_json_in_output': False,
            'eligibility': 'Apply existing CORE and API mapping eligibility first; record semantic exclusions separately. '
                           'FT-only population is a visible restriction, not the full finished universe.',
            'batch_loading_design': [
                'Use bounded canonical pages (e.g. 500) with existing eligibility and 2020 <= kickoff < 2025.',
                'Load ExternalMatchId mappings and RawMatchData metadata for page IDs in bulk; provider=api_football, data_type=fixture.',
                'Project only raw ID, match ID, fetched_at, response length, response[0].fixture.id/date before selecting full data.',
                'Reject unknown/multiple rows, conflicting aliases and any raw kickoff outside development bounds before payload fetch.',
                'In the same stable read snapshot fetch data for approved raw IDs in one bounded query; run adapter, emit scalar columns.',
                'No per-match queries, provider HTTP, canonical-score fallback or raw-source mutation. Pin source hash/fetched_at in the future export.',
            ],
        },
        'feature_leakage_guards': {'source_columns_forbidden_in_features': True,
                                  'helper': 'market_targets.assert_feature_separation',
                                  'architecture': 'Raw JSON is label-side only; pre-match services and registries unchanged.'},
        'synthetic_verification': {'cases': results,
                                   'classification_counts': dict(Counter(r['terminal_class'] for r in results)),
                                   'semantic_counts': dict(Counter(r['semantic_status'] for r in results)),
                                   'aet_pen_expected_example_limitation': 'Supplied 1-1 regulation examples are retained as synthetic intent; '
                                       'actual resolver returns unavailable because provider evidence was not established.'},
        'protected_file_sha256': {path: hashlib.sha256((ROOT / path).read_bytes()).hexdigest() for path in PROTECTED},
        'warnings': ['FT rule is deliberately conservative; duration and long-status checks may exclude otherwise valid matches.',
                     'Research score contract is not a complete bookmaker void/settlement policy.',
                     'Cache examples establish observed structure, not global completeness or AET/PEN semantics.',
                     'AET/PEN tests verify fail-closed behavior, not successful 1-1 regulation resolution.'],
        'blockers': ['Authoritative AET/PEN score.fulltime regulation semantics not established; source contract is partial.'],
        'v1_protocol': 'magicscore_1x2_hgb_compact_v1', 'v1_protocol_untouched': True,
        'development_guard': '[2020-01-01, 2025-01-01); canonical and raw timestamps checked before outcomes.',
        'safety': {'production_db_reads': 0, 'db_writes': 0, 'provider_api_requests': 0,
                   'model_fits': 0, 'dataset_builds': 0, 'holdout_labels_read': 0,
                   'verification_network_requests': 0, 'public_documentation_browsed_during_research': True},
        'next_safe_step': 'Confirm AET/PEN fulltime contract from authoritative provider evidence before broad ML-007A2. '
                          'Alternatively explicitly scope ML-007A2 to the verified FT subset; development 2020-2024 only. No training.',
    }


def main():
    report = build_report()
    destination = ROOT / OUTPUT
    if destination.is_symlink() or destination.resolve().parent != ROOT / 'artifacts/ml':
        raise ValueError('Report output must remain in artifacts/ml')
    destination.parent.mkdir(parents=True, exist_ok=True)
    destination.write_text(json.dumps(report, indent=2, allow_nan=False) + '\n', encoding='utf-8')
    print(report['status'])
    print('FT contract implemented; AET/PEN ambiguous. No model or production extraction.')
    print('2025 V1: UNTOUCHED')
    print('Report: ' + str(OUTPUT))


if __name__ == '__main__':
    main()
