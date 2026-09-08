"""Pure regulation target registry; consumes resolved sources only, never canonical scores."""
from dataclasses import asdict, dataclass

from predictions.services.market_score_source import (
    MarketScoreSource, SCORE_CONTRACT_VERSION, SemanticStatus, development_kickoff,
)


TARGET_REGISTRY_VERSION = 'global_api_football_market_targets_v1'
TARGET_SOURCE_COLUMNS = (
    'provider_status_short', 'provider_status_long', 'provider_elapsed', 'terminal_class',
    'market_raw_source_id', 'market_provider', 'market_provider_external_id', 'score_contract_version', 'source_payload_sha256',
    *(f'{period}_{side}_goals' for period in ('goals', 'halftime', 'fulltime', 'extratime', 'penalty', 'regulation')
      for side in ('home', 'away')),
    'regulation_score_source', 'regulation_score_available', 'market_target_eligible',
    'extra_time_present', 'penalties_present', 'awarded_or_administrative', 'semantic_status', 'semantic_reasons',
)


@dataclass(frozen=True, slots=True)
class TargetSpec:
    target_id: str
    family: str
    threshold: float | None
    classes: tuple[str, str]
    formula: str
    formula_version: str = 'regulation_binary_v1'
    score_contract_version: str = SCORE_CONTRACT_VERSION
    required_semantic_status: str = SemanticStatus.VERIFIED_REGULATION
    push_possible: bool = False
    settlement_scope: str = 'regulation_time'
    required_source_columns: tuple[str, str] = ('regulation_home_goals', 'regulation_away_goals')


TARGET_SPECS = (
    TargetSpec('BTTS', 'btts', None, ('NO', 'YES'), 'home > 0 and away > 0'),
    *(TargetSpec(f'OVER_{n}_5', 'total', n + 0.5, ('UNDER', 'OVER'), f'home + away >= {n + 1}') for n in (1, 2, 3)),
    *(TargetSpec(f'{side.upper()}_OVER_{n}_5', side + '_total', n + 0.5, ('UNDER', 'OVER'), f'{side} >= {n + 1}')
      for side in ('home', 'away') for n in (0, 1)),
)


def target_registry():
    return {'identity': TARGET_REGISTRY_VERSION, 'status': 'ACTIVE_FOR_VERIFIED_FT_ONLY',
            'scope_limitation': 'AET/PEN remain AMBIGUOUS under score source V1; no implicit eligibility expansion.',
            'targets': [asdict(spec) for spec in TARGET_SPECS]}


def assert_feature_separation(feature_columns):
    forbidden = set(TARGET_SOURCE_COLUMNS) | {spec.target_id for spec in TARGET_SPECS}
    if any(name in forbidden or name.startswith(('target_', 'market_')) for name in feature_columns):
        raise ValueError('Post-match target source field in pre-match features')


def market_targets(source: MarketScoreSource):
    if not isinstance(source, MarketScoreSource):
        raise TypeError('Only a resolved MarketScoreSource is accepted')
    development_kickoff(source.kickoff)
    if not source.market_target_eligible:
        return {'available': False, 'reason': list(source.reasons) or ['INELIGIBLE_SCORE_SOURCE'],
                'targets': {spec.target_id: None for spec in TARGET_SPECS}}
    home, away = source.regulation.home, source.regulation.away
    values = {}
    for spec in TARGET_SPECS:
        if spec.family == 'btts':
            value = home > 0 and away > 0
        else:
            quantity = {'total': home + away, 'home_total': home, 'away_total': away}[spec.family]
            value = quantity > spec.threshold
        values[spec.target_id] = int(value)
    return {'available': True, 'reason': [], 'targets': values}
