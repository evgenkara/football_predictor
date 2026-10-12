"""Canonical, offline BETON-to-API fixture safe-resolution pipeline.

This module centralizes orchestration only.  The matching and audit rules live
in their existing modules and are deliberately not changed here.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime

from .competition_resolution import CompetitionResolutionAuditor
from .entity_resolution import EntityResolutionAuditor
from .matcher import (
    BetonFixtureMatcher,
    FixtureCandidate,
    FixtureMatchResult,
    MatchClassification,
)
from .team_resolution import TeamEntityResolutionAuditor
from .types import NormalizedEvent


@dataclass(frozen=True)
class SafeFixtureResolution:
    """Canonical final resolution and human-readable provenance for one event."""

    source_event_id: str
    api_match_id: int | None
    classification: MatchClassification
    resolution_stage: str
    safe_rule: str | None
    provenance: str
    kickoff: datetime | None
    source_home_name: str | None
    source_away_name: str | None
    api_home_name: str | None
    api_away_name: str | None
    baseline_classification: MatchClassification
    baseline_reason: str
    match_result: FixtureMatchResult


@dataclass(frozen=True)
class SafeFixtureResolutionRun:
    """One execution of the canonical pipeline, including shadow diagnostics."""

    resolutions: tuple[SafeFixtureResolution, ...]
    baseline_results: tuple[FixtureMatchResult, ...]
    safe_results: tuple[FixtureMatchResult, ...]
    entity_report: dict
    competition_report: dict
    team_report: dict

    @property
    def safe_fixture_ids(self) -> frozenset[int]:
        return frozenset(
            row.api_match_id
            for row in self.resolutions
            if row.classification == MatchClassification.MATCHED_HIGH_CONFIDENCE
            and row.api_match_id is not None
        )


def resolve_safe_fixtures(
    events: list[NormalizedEvent],
    fixtures: list[FixtureCandidate],
    *,
    include_aliases: bool = False,
) -> SafeFixtureResolutionRun:
    """Resolve fixtures through the canonical non-alias safe pipeline.

    Alias-assisted results are retained inside ``team_report`` as shadow
    evidence, but are never accepted as the returned final result.
    """
    if include_aliases:
        raise ValueError(
            "Alias-assisted BETON fixture resolution is shadow-only and cannot be accepted"
        )

    baseline = BetonFixtureMatcher().match_all(events, fixtures)
    entity_report = EntityResolutionAuditor(fixtures).audit(events, baseline)
    competition_report = CompetitionResolutionAuditor(fixtures).audit(
        events, baseline, entity_report,
    )
    team_report = TeamEntityResolutionAuditor(fixtures).audit(
        events, baseline, entity_report, competition_report,
    )
    safe_results = team_report["mode_results"]["safe_resolution"]
    safe_details = team_report["mode_details"]["safe_resolution"]
    baseline_by_event = {row.event.source_event_id: row for row in baseline}

    resolutions = []
    for result in safe_results:
        event = result.event
        baseline_result = baseline_by_event[event.source_event_id]
        fixture = result.fixture
        if result.classification != MatchClassification.MATCHED_HIGH_CONFIDENCE:
            stage = "UNRESOLVED"
            safe_rule = None
            provenance = result.reason
        elif baseline_result.classification == MatchClassification.MATCHED_HIGH_CONFIDENCE:
            stage = "BASELINE"
            safe_rule = None
            provenance = f"BASELINE:{baseline_result.reason}"
        else:
            detail = safe_details[event.source_event_id]
            stage = "SAFE_RULE"
            safe_rule = detail["primary_rule"]
            provenance = (
                f"SAFE_RULE:{safe_rule};side_rules={detail['side_rules']}"
            )
        resolutions.append(SafeFixtureResolution(
            source_event_id=event.source_event_id,
            api_match_id=fixture.match_id if fixture else None,
            classification=result.classification,
            resolution_stage=stage,
            safe_rule=safe_rule,
            provenance=provenance,
            kickoff=event.kickoff,
            source_home_name=event.home_name,
            source_away_name=event.away_name,
            api_home_name=fixture.home_name if fixture else None,
            api_away_name=fixture.away_name if fixture else None,
            baseline_classification=baseline_result.classification,
            baseline_reason=baseline_result.reason,
            match_result=result,
        ))

    return SafeFixtureResolutionRun(
        resolutions=tuple(resolutions),
        baseline_results=tuple(baseline),
        safe_results=tuple(safe_results),
        entity_report=entity_report,
        competition_report=competition_report,
        team_report=team_report,
    )
