"""Target-side raw fixture adapter. No ORM, provider clients or feature access.

V1 certifies only FT with elapsed=90 and consistent fulltime fields.
AET/PEN fulltime semantics remain unverified: preserve components, fail closed.
"""
import hashlib
import json
from dataclasses import dataclass, replace
from datetime import datetime, timezone
from enum import StrEnum
from types import MappingProxyType


SCORE_CONTRACT_VERSION = 'global_api_football_market_source_v1'
START = datetime(2020, 1, 1, tzinfo=timezone.utc)
END = datetime(2025, 1, 1, tzinfo=timezone.utc)


class TerminalClass(StrEnum):
    REGULATION_FINAL = 'REGULATION_FINAL'
    EXTRA_TIME_FINAL = 'EXTRA_TIME_FINAL'
    PENALTY_FINAL = 'PENALTY_FINAL'
    AWARDED_OR_ADMINISTRATIVE = 'AWARDED_OR_ADMINISTRATIVE'
    ABANDONED_OR_INTERRUPTED = 'ABANDONED_OR_INTERRUPTED'
    NON_FINAL = 'NON_FINAL'
    UNKNOWN = 'UNKNOWN'


STATUS_MAPPING = MappingProxyType({
    'FT': TerminalClass.REGULATION_FINAL,
    'AET': TerminalClass.EXTRA_TIME_FINAL,
    'PEN': TerminalClass.PENALTY_FINAL,
    **{code: TerminalClass.AWARDED_OR_ADMINISTRATIVE for code in ('AWD', 'WO', 'CANC')},
    **{code: TerminalClass.ABANDONED_OR_INTERRUPTED for code in ('ABD', 'INT', 'SUSP')},
    **{code: TerminalClass.NON_FINAL for code in ('TBD', 'NS', '1H', 'HT', '2H', 'ET', 'BT', 'P', 'PST', 'LIVE')},
})


def classify_status(code):
    return STATUS_MAPPING.get(code, TerminalClass.UNKNOWN) if isinstance(code, str) else TerminalClass.UNKNOWN


class SemanticStatus(StrEnum):
    VERIFIED_REGULATION = 'VERIFIED_REGULATION'
    INELIGIBLE_STATUS = 'INELIGIBLE_STATUS'
    AMBIGUOUS = 'AMBIGUOUS'


def development_kickoff(value):
    """Check canonical AND raw kickoff before accessing terminal status or scores."""
    stamp = datetime.fromisoformat(value) if isinstance(value, str) else value
    if not isinstance(stamp, datetime) or stamp.tzinfo is None or not START <= stamp < END:
        raise ValueError('Market research requires kickoff in [2020-01-01, 2025-01-01), timezone aware')
    return stamp.astimezone(timezone.utc)


def is_goal(value):
    return type(value) is int and value >= 0


@dataclass(frozen=True, slots=True)
class ScorePair:
    home: int | None = None
    away: int | None = None

    def __post_init__(self):
        if any(value is not None and not is_goal(value) for value in (self.home, self.away)):
            raise ValueError('Scores must be nonnegative integers or null; bool/float/string rejected')

    @property
    def complete(self):
        return self.home is not None and self.away is not None

    @property
    def present(self):
        return self.home is not None or self.away is not None


@dataclass(frozen=True, slots=True)
class MarketScoreSource:
    canonical_match_id: int
    provider_external_id: str
    kickoff: datetime
    raw_source_id: int
    provider: str = 'api_football'
    score_contract_version: str = SCORE_CONTRACT_VERSION
    source_payload_sha256: str | None = None
    provider_status_short: str | None = None
    provider_status_long: str | None = None
    provider_elapsed: int | None = None
    terminal_class: TerminalClass = TerminalClass.UNKNOWN
    goals: ScorePair = ScorePair()
    halftime: ScorePair = ScorePair()
    fulltime: ScorePair = ScorePair()
    extratime: ScorePair = ScorePair()
    penalty: ScorePair = ScorePair()
    regulation: ScorePair = ScorePair()
    regulation_score_source: str | None = None
    semantic_status: SemanticStatus = SemanticStatus.AMBIGUOUS
    reasons: tuple[str, ...] = ('UNRESOLVED',)

    def __post_init__(self):
        development_kickoff(self.kickoff)
        if not all(type(v) is int and v > 0 for v in (self.canonical_match_id, self.raw_source_id)):
            raise ValueError('Positive canonical and raw source IDs required')
        if not isinstance(self.provider_external_id, str) or not self.provider_external_id.isascii() or not self.provider_external_id.isdecimal() or int(self.provider_external_id) <= 0:
            raise ValueError('Positive numeric external ID string required')
        if not all(isinstance(getattr(self, name), ScorePair) for name in
                   ('goals', 'halftime', 'fulltime', 'extratime', 'penalty', 'regulation')):
            raise TypeError('Typed ScorePair components required')

    @property
    def regulation_score_available(self):
        return self.regulation.complete and self.semantic_status == SemanticStatus.VERIFIED_REGULATION

    @property
    def market_target_eligible(self):
        # Defensive checks also protect consumers against inconsistent constructed/replaced objects.
        return (
            self.regulation_score_available and not self.reasons
            and self.provider == 'api_football' and self.score_contract_version == SCORE_CONTRACT_VERSION
            and isinstance(self.source_payload_sha256, str) and len(self.source_payload_sha256) == 64
            and all(char in '0123456789abcdef' for char in self.source_payload_sha256)
            and self.provider_status_short == 'FT' and self.terminal_class == TerminalClass.REGULATION_FINAL
            and self.provider_status_long == 'Match Finished'
            and type(self.provider_elapsed) is int and self.provider_elapsed == 90
            and self.regulation_score_source == 'response[0].score.fulltime'
            and self.regulation == self.fulltime == self.goals
            and not self.extratime.present and not self.penalty.present
            and (not self.halftime.present or (self.halftime.complete
                 and self.halftime.home <= self.fulltime.home and self.halftime.away <= self.fulltime.away))
        )

    @property
    def extra_time_present(self):
        return self.provider_status_short == 'AET' or self.extratime.present

    @property
    def penalties_present(self):
        return self.provider_status_short == 'PEN' or self.penalty.present

    @property
    def awarded_or_administrative(self):
        return self.terminal_class == TerminalClass.AWARDED_OR_ADMINISTRATIVE


def _pair(block, name, issues):
    if block is None:
        return ScorePair()
    if not isinstance(block, dict):
        issues.append('INVALID_' + name.upper())
        return ScorePair()
    values = (block.get('home'), block.get('away'))
    if any(v is not None and not is_goal(v) for v in values):
        issues.append('INVALID_' + name.upper())
        return ScorePair()
    pair = ScorePair(*values)
    if pair.present and not pair.complete:
        issues.append('INCOMPLETE_' + name.upper())
    return pair


def resolve_market_score(*, canonical_match_id, provider_external_id, kickoff,
                         raw_source_id, payload, provider='api_football', data_type='fixture'):
    """Consume exactly one RawMatchData fixture envelope with explicit linked identity.

    Caller must obtain canonical eligibility and ExternalMatchId identity in batches.
    An out-of-period canonical/raw kickoff raises; other payload defects fail closed.
    Neither Match goals nor Match.raw_data is an accepted fallback input.
    """
    kickoff = development_kickoff(kickoff)
    if not all(type(v) is int and v > 0 for v in (canonical_match_id, raw_source_id)):
        raise ValueError('Positive canonical and raw source IDs required')
    if not isinstance(provider_external_id, str) or not provider_external_id.isascii() or not provider_external_id.isdecimal():
        raise ValueError('Explicit API-Football numeric external ID string required')
    if int(provider_external_id) <= 0:
        raise ValueError('Positive external ID required')
    source = MarketScoreSource(canonical_match_id, provider_external_id, kickoff, raw_source_id, provider)

    def ambiguous(reason):
        return replace(source, reasons=(reason,))

    if provider != 'api_football' or data_type != 'fixture':
        return ambiguous('WRONG_RAW_SOURCE_KIND')
    if not isinstance(payload, dict) or payload.get('get') != 'fixtures':
        return ambiguous('INVALID_FIXTURE_ENVELOPE')
    if payload.get('errors') not in ([], {}) or type(payload.get('results')) is not int or payload['results'] != 1:
        return ambiguous('INVALID_RESPONSE_METADATA')
    response = payload.get('response')
    if not isinstance(response, list) or len(response) != 1 or not isinstance(response[0], dict):
        return ambiguous('EXPECTED_SINGLE_FIXTURE')
    row = response[0]
    fixture = row.get('fixture')
    if not isinstance(fixture, dict):
        return ambiguous('MISSING_FIXTURE_METADATA')
    raw_date = fixture.get('date')
    if not isinstance(raw_date, str):
        return ambiguous('MISSING_RAW_KICKOFF')
    try:
        parsed = datetime.fromisoformat(raw_date)
    except ValueError:
        return ambiguous('INVALID_RAW_KICKOFF')
    raw_kickoff = development_kickoff(parsed)  # Before any status/score access, including identity-mismatch rows.
    params = payload.get('parameters')
    if (type(fixture.get('id')) is not int or str(fixture['id']) != provider_external_id
            or not isinstance(params, dict) or str(params.get('id')) != provider_external_id):
        return ambiguous('FIXTURE_ID_MISMATCH')
    try:
        payload_digest = hashlib.sha256(json.dumps(payload, sort_keys=True, separators=(',', ':'),
                                                  allow_nan=False, ensure_ascii=True).encode()).hexdigest()
    except (TypeError, ValueError):
        return ambiguous('NON_JSON_PAYLOAD')
    source = replace(source, source_payload_sha256=payload_digest)
    # Identity defects must not be masked by a simultaneous raw date mismatch.
    # This pure adapter cannot prove DB linkage: mismatch stays hard here.
    if raw_kickoff != kickoff:
        return ambiguous('KICKOFF_MISMATCH')
    status = fixture.get('status')
    if not isinstance(status, dict):
        return ambiguous('MISSING_PROVIDER_STATUS')
    short, long = status.get('short'), status.get('long')
    if not isinstance(short, str) or not isinstance(long, str) or not long:
        return ambiguous('INVALID_PROVIDER_STATUS')
    terminal = classify_status(short)
    source = replace(source, provider_status_short=short, provider_status_long=long,
                     provider_elapsed=status.get('elapsed') if type(status.get('elapsed')) is int else None,
                     terminal_class=terminal)
    issues = []
    score = row.get('score')
    if not isinstance(score, dict):
        score = {}
        issues.append('INVALID_SCORE_BLOCK')
    pairs = {name: _pair(score.get(name), name, issues) for name in ('halftime', 'fulltime', 'extratime', 'penalty')}
    goals = _pair(row.get('goals'), 'goals', issues)
    source = replace(source, goals=goals, **pairs)
    if terminal in (TerminalClass.AWARDED_OR_ADMINISTRATIVE, TerminalClass.ABANDONED_OR_INTERRUPTED, TerminalClass.NON_FINAL):
        return replace(source, semantic_status=SemanticStatus.INELIGIBLE_STATUS,
                       reasons=tuple(['EXCLUDED_PROVIDER_STATUS', *issues]))
    if terminal != TerminalClass.REGULATION_FINAL:
        return replace(source, reasons=tuple(['UNVERIFIED_AET_PEN_FULLTIME_CONTRACT' if short in ('AET', 'PEN')
                                              else 'UNKNOWN_PROVIDER_STATUS', *issues]))
    if type(source.provider_elapsed) is not int or source.provider_elapsed != 90:
        issues.append('REGULATION_DURATION_UNCONFIRMED')
    if source.provider_status_long != 'Match Finished':
        issues.append('FT_LONG_STATUS_UNCONFIRMED')
    if not source.fulltime.complete:
        issues.append('MISSING_FULLTIME')
    if not goals.complete or goals != source.fulltime:
        issues.append('FT_GOALS_FULLTIME_MISMATCH')
    if source.extratime.present or source.penalty.present:
        issues.append('FT_HAS_EXTRA_TIME_OR_PENALTIES')
    if source.halftime.complete and source.fulltime.complete and (
        source.halftime.home > source.fulltime.home or source.halftime.away > source.fulltime.away
    ):
        issues.append('HALFTIME_EXCEEDS_FULLTIME')
    if issues:
        return replace(source, reasons=tuple(issues))
    return replace(source, regulation=source.fulltime, regulation_score_source='response[0].score.fulltime',
                   semantic_status=SemanticStatus.VERIFIED_REGULATION, reasons=())
