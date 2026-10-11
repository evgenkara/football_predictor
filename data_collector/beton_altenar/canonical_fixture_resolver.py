"""BETON odds-event -> canonical API-Football fixture resolver v1.2.

BETON is treated as an odds provider, not as the canonical football database.

Canonical truth:
    API-Football fixture/team/competition/kickoff.

BETON evidence:
    provider event id, competitor ids/names, competition metadata, kickoff,
    and market prices.

Important:
    kickoff equality and provider home/away equality are NOT identity
    requirements.  The resolver first identifies the unordered team pair,
    then determines DIRECT or SWAPPED orientation.

This module is shadow-only until separately promoted.
"""

from __future__ import annotations

from collections import Counter
from dataclasses import dataclass, replace
from enum import StrEnum

from .competition_resolution import (
    competition_name_similarity,
    competition_structure_compatible,
    country_compatibility,
)
from .identity_registry import EvidenceRegistry
from .matcher import FixtureCandidate
from .team_resolution import TeamComparison, compare_team_names
from .types import NormalizedEvent


class CanonicalResolutionStatus(StrEnum):
    MATCHED = "MATCHED"
    REVIEW = "REVIEW"
    UNMATCHED = "UNMATCHED"


class FixtureOrientation(StrEnum):
    DIRECT = "DIRECT"
    SWAPPED = "SWAPPED"
    UNKNOWN = "UNKNOWN"


@dataclass(frozen=True)
class CanonicalCandidateEvidence:
    fixture: FixtureCandidate
    orientation: FixtureOrientation

    # Positive means BETON kickoff is later than API kickoff.
    kickoff_delta_seconds: int

    source_home_score: float
    source_away_score: float
    weakest_team_score: float
    average_team_score: float

    competition_name_score: float
    country_compatible: bool | None
    competition_structure_compatible: bool

    source_home_registry_verified: bool
    source_away_registry_verified: bool
    competition_registry_verified: bool

    score: float
    eligible: bool
    blockers: tuple[str, ...]
    provenance: tuple[str, ...]


@dataclass(frozen=True)
class CanonicalFixtureResolution:
    source_event_id: str
    status: CanonicalResolutionStatus

    canonical_fixture_id: str | None
    canonical_match_id: int | None
    orientation: FixtureOrientation

    kickoff_delta_seconds: int | None

    best_score: float | None
    runner_up_score: float | None
    candidate_margin: float | None

    reason: str
    provenance: tuple[str, ...]

    candidate: CanonicalCandidateEvidence | None
    candidates: tuple[CanonicalCandidateEvidence, ...]

    @property
    def is_safe(self) -> bool:
        return self.status == CanonicalResolutionStatus.MATCHED


class CanonicalFixtureResolver:
    """Precision-first resolver from BETON odds events to API fixtures."""

    # Time is supporting evidence rather than identity.
    # Keep Pass 1 bounded while allowing the known 45m/1h/2h disagreements.
    MAX_CANDIDATE_DELTA_SECONDS = 6 * 3600

    # Team-pair thresholds are deliberately conservative.
    MIN_WEAKEST_TEAM_SCORE = 68.0
    MIN_AVERAGE_TEAM_SCORE = 78.0

    # Require separation from another credible fixture.
    MIN_FIXTURE_MARGIN = 8.0

    # Avoid accepting a fixture when DIRECT and SWAPPED are both plausible.
    MIN_ORIENTATION_MARGIN = 8.0

    def __init__(
        self,
        *,
        team_registry: EvidenceRegistry | None = None,
        competition_registry: EvidenceRegistry | None = None,
    ):
        self.team_registry = team_registry
        self.competition_registry = competition_registry

    @staticmethod
    def _comparison_score(comparison: TeamComparison) -> float:
        """Convert existing explainable team comparison into [0, 100]."""
        if not comparison.structural_compatible:
            return 0.0

        if (
            comparison.raw_exact
            or comparison.casefold_exact
            or comparison.unicode_exact
        ):
            return 100.0

        if (
            comparison.designator_normalized_exact
            or comparison.diacritic_insensitive_exact
        ):
            return 99.0

        if comparison.token_set_equal:
            return 97.0

        return max(
            comparison.ordered_token_similarity,
            comparison.edit_similarity,
            comparison.token_overlap * 100.0,
        )

    @staticmethod
    def _time_score(delta_seconds: int) -> float:
        delta = abs(delta_seconds)

        if delta <= 20 * 60:
            return 100.0
        if delta <= 60 * 60:
            return 92.0
        if delta <= 2 * 3600:
            return 85.0
        if delta <= 4 * 3600:
            return 72.0
        return 60.0

    @staticmethod
    def _fixture_side(
        fixture: FixtureCandidate,
        *,
        home: bool,
    ) -> tuple[str, str | None]:
        if home:
            return fixture.home_name, fixture.home_api_team_id
        return fixture.away_name, fixture.away_api_team_id

    @staticmethod
    def _verified_target(
        registry: EvidenceRegistry | None,
        provider_id: str | None,
    ) -> str | None:
        if registry is None or provider_id is None:
            return None
        return registry.verified_target(str(provider_id))

    def _evaluate_orientation(
        self,
        event: NormalizedEvent,
        fixture: FixtureCandidate,
        orientation: FixtureOrientation,
    ) -> CanonicalCandidateEvidence:
        assert event.kickoff is not None
        assert event.home_name is not None
        assert event.away_name is not None

        if orientation == FixtureOrientation.DIRECT:
            target_home_name, target_home_id = self._fixture_side(
                fixture, home=True
            )
            target_away_name, target_away_id = self._fixture_side(
                fixture, home=False
            )
        elif orientation == FixtureOrientation.SWAPPED:
            target_home_name, target_home_id = self._fixture_side(
                fixture, home=False
            )
            target_away_name, target_away_id = self._fixture_side(
                fixture, home=True
            )
        else:
            raise ValueError("UNKNOWN orientation cannot be evaluated")

        home_cmp = compare_team_names(event.home_name, target_home_name)
        away_cmp = compare_team_names(event.away_name, target_away_name)

        home_score = self._comparison_score(home_cmp)
        away_score = self._comparison_score(away_cmp)

        home_verified_target = self._verified_target(
            self.team_registry,
            event.home_source_competitor_id,
        )
        away_verified_target = self._verified_target(
            self.team_registry,
            event.away_source_competitor_id,
        )

        home_registry_verified = bool(
            home_verified_target is not None
            and target_home_id is not None
            and str(home_verified_target) == str(target_home_id)
        )
        away_registry_verified = bool(
            away_verified_target is not None
            and target_away_id is not None
            and str(away_verified_target) == str(target_away_id)
        )

        blockers: list[str] = []
        provenance: list[str] = []

        if home_verified_target is not None:
            if target_home_id is None or str(home_verified_target) != str(target_home_id):
                blockers.append("HOME_VERIFIED_TEAM_CONFLICT")
            else:
                provenance.append("HOME_VERIFIED_TEAM_ID")

        if away_verified_target is not None:
            if target_away_id is None or str(away_verified_target) != str(target_away_id):
                blockers.append("AWAY_VERIFIED_TEAM_CONFLICT")
            else:
                provenance.append("AWAY_VERIFIED_TEAM_ID")

        if not home_cmp.structural_compatible:
            blockers.append("HOME_STRUCTURAL_CONFLICT")

        if not away_cmp.structural_compatible:
            blockers.append("AWAY_STRUCTURAL_CONFLICT")

        weakest = min(home_score, away_score)
        average = (home_score + away_score) / 2.0

        if home_registry_verified and away_registry_verified:
            team_pair_accepted = True
            provenance.append("BOTH_TEAMS_VERIFIED_BY_REGISTRY")
        elif home_registry_verified:
            team_pair_accepted = away_score >= 65.0
            provenance.append("HOME_VERIFIED_TEAM_PLUS_AWAY_NAME")
        elif away_registry_verified:
            team_pair_accepted = home_score >= 65.0
            provenance.append("AWAY_VERIFIED_TEAM_PLUS_HOME_NAME")
        else:
            team_pair_accepted = (
                weakest >= self.MIN_WEAKEST_TEAM_SCORE
                and average >= self.MIN_AVERAGE_TEAM_SCORE
            )
            if team_pair_accepted:
                provenance.append("TWO_SIDED_NAME_EVIDENCE")

        if not team_pair_accepted:
            blockers.append("WEAK_TEAM_PAIR")

        country = country_compatibility(event, fixture)
        competition_structure = competition_structure_compatible(
            event, fixture
        )

        verified_competition_target = self._verified_target(
            self.competition_registry,
            event.source_champ_id,
        )
        competition_registry_verified = bool(
            verified_competition_target is not None
            and fixture.api_league_id is not None
            and str(verified_competition_target)
            == str(fixture.api_league_id)
        )

        if verified_competition_target is not None:
            if (
                fixture.api_league_id is None
                or str(verified_competition_target)
                != str(fixture.api_league_id)
            ):
                blockers.append("VERIFIED_COMPETITION_CONFLICT")
            else:
                provenance.append("VERIFIED_COMPETITION_ID")

        # A verified competition mapping may override noisy provider country
        # metadata. Without such verification, explicit country disagreement
        # remains fail-closed.
        if country is False and not competition_registry_verified:
            blockers.append("COUNTRY_CONFLICT")

        # BETON competition labels are supporting evidence, not canonical truth.
        #
        # A provider competition may encode a structural class that API-Football
        # omits from the league label (for example BETON "U20 Friendly Games"
        # versus API "Friendlies"). If BOTH team-name comparisons independently
        # carry the same explicit structural class, that team evidence is
        # stronger than the competition-label disagreement.
        #
        # MEN_SENIOR/UNKNOWN are deliberately not considered explicit evidence:
        # this prevents a generic/senior-looking pair from silently overriding
        # a Women/Youth/Reserve competition conflict.
        def explicit_structure(tags):
            return frozenset(
                str(tag)
                for tag in tags
                if str(tag) not in {"MEN_SENIOR", "UNKNOWN"}
            )

        home_source_structure = explicit_structure(
            home_cmp.source.structural_tags
        )
        home_target_structure = explicit_structure(
            home_cmp.candidate.structural_tags
        )
        away_source_structure = explicit_structure(
            away_cmp.source.structural_tags
        )
        away_target_structure = explicit_structure(
            away_cmp.candidate.structural_tags
        )

        explicit_team_structure_aligned = bool(
            home_source_structure
            and away_source_structure
            and home_source_structure == home_target_structure
            and away_source_structure == away_target_structure
        )

        if not competition_structure and not competition_registry_verified:
            if explicit_team_structure_aligned:
                provenance.append(
                    "COMPETITION_STRUCTURE_OVERRIDDEN_BY_EXPLICIT_TEAM_STRUCTURE"
                )
            else:
                blockers.append("COMPETITION_STRUCTURE_CONFLICT")

        competition_score = competition_name_similarity(
            event.source_champ_name,
            fixture.league_name,
        )

        kickoff_delta = int(
            (event.kickoff - fixture.kickoff).total_seconds()
        )

        score = (
            0.58 * weakest
            + 0.24 * average
            + 0.08 * competition_score
            + 0.10 * self._time_score(kickoff_delta)
        )

        if home_registry_verified:
            score += 3.0
        if away_registry_verified:
            score += 3.0
        if competition_registry_verified:
            score += 4.0

        score = min(100.0, score)

        if country is True:
            provenance.append("COUNTRY_COMPATIBLE")
        elif country is None:
            provenance.append("COUNTRY_NOT_INFORMATIVE")

        if competition_structure:
            provenance.append("COMPETITION_STRUCTURE_COMPATIBLE")

        provenance.append(
            f"KICKOFF_DELTA_SECONDS:{kickoff_delta:+d}"
        )
        provenance.append(f"ORIENTATION:{orientation.value}")

        return CanonicalCandidateEvidence(
            fixture=fixture,
            orientation=orientation,
            kickoff_delta_seconds=kickoff_delta,
            source_home_score=round(home_score, 3),
            source_away_score=round(away_score, 3),
            weakest_team_score=round(weakest, 3),
            average_team_score=round(average, 3),
            competition_name_score=round(competition_score, 3),
            country_compatible=country,
            competition_structure_compatible=competition_structure,
            source_home_registry_verified=home_registry_verified,
            source_away_registry_verified=away_registry_verified,
            competition_registry_verified=competition_registry_verified,
            score=round(score, 3),
            eligible=not blockers,
            blockers=tuple(sorted(set(blockers))),
            provenance=tuple(provenance),
        )

    def _evaluate_fixture(
        self,
        event: NormalizedEvent,
        fixture: FixtureCandidate,
    ) -> CanonicalCandidateEvidence:
        direct = self._evaluate_orientation(
            event,
            fixture,
            FixtureOrientation.DIRECT,
        )
        swapped = self._evaluate_orientation(
            event,
            fixture,
            FixtureOrientation.SWAPPED,
        )

        ordered = sorted(
            (direct, swapped),
            key=lambda row: (
                not row.eligible,
                -row.score,
                row.orientation.value,
            ),
        )

        best, other = ordered

        # If both directions are independently credible and too close, the
        # canonical orientation is unsafe even though the unordered pair may
        # look plausible.
        if (
            best.eligible
            and other.eligible
            and best.score - other.score < self.MIN_ORIENTATION_MARGIN
        ):
            blockers = tuple(sorted(set(
                best.blockers + ("ORIENTATION_AMBIGUOUS",)
            )))
            return replace(
                best,
                eligible=False,
                blockers=blockers,
                provenance=best.provenance
                + (
                    f"OTHER_ORIENTATION_SCORE:{other.score:.3f}",
                ),
            )

        return best

    def resolve(
        self,
        event: NormalizedEvent,
        fixtures: list[FixtureCandidate],
    ) -> CanonicalFixtureResolution:
        if (
            event.kickoff is None
            or event.home_name is None
            or event.away_name is None
        ):
            return CanonicalFixtureResolution(
                source_event_id=event.source_event_id,
                status=CanonicalResolutionStatus.UNMATCHED,
                canonical_fixture_id=None,
                canonical_match_id=None,
                orientation=FixtureOrientation.UNKNOWN,
                kickoff_delta_seconds=None,
                best_score=None,
                runner_up_score=None,
                candidate_margin=None,
                reason="MISSING_PROVIDER_TEAM_IDENTITY",
                provenance=(),
                candidate=None,
                candidates=(),
            )

        # team_order_verified means BETON competitor ordering is internally
        # trustworthy. It does NOT mean it must equal API home/away ordering.
        if not event.team_order_verified:
            return CanonicalFixtureResolution(
                source_event_id=event.source_event_id,
                status=CanonicalResolutionStatus.UNMATCHED,
                canonical_fixture_id=None,
                canonical_match_id=None,
                orientation=FixtureOrientation.UNKNOWN,
                kickoff_delta_seconds=None,
                best_score=None,
                runner_up_score=None,
                candidate_margin=None,
                reason="UNVERIFIED_BETON_COMPETITOR_ORDER",
                provenance=(),
                candidate=None,
                candidates=(),
            )

        candidates: list[CanonicalCandidateEvidence] = []

        for fixture in fixtures:
            if fixture.kickoff.tzinfo is None or event.kickoff.tzinfo is None:
                continue

            delta = abs(
                (event.kickoff - fixture.kickoff).total_seconds()
            )

            if delta > self.MAX_CANDIDATE_DELTA_SECONDS:
                continue

            candidates.append(
                self._evaluate_fixture(event, fixture)
            )

        candidates.sort(
            key=lambda row: (
                not row.eligible,
                -row.score,
                abs(row.kickoff_delta_seconds),
                row.fixture.match_id,
            )
        )

        if not candidates:
            return CanonicalFixtureResolution(
                source_event_id=event.source_event_id,
                status=CanonicalResolutionStatus.UNMATCHED,
                canonical_fixture_id=None,
                canonical_match_id=None,
                orientation=FixtureOrientation.UNKNOWN,
                kickoff_delta_seconds=None,
                best_score=None,
                runner_up_score=None,
                candidate_margin=None,
                reason="NO_CANONICAL_FIXTURE_IN_CANDIDATE_HORIZON",
                provenance=(),
                candidate=None,
                candidates=(),
            )

        eligible = [row for row in candidates if row.eligible]

        if not eligible:
            best = candidates[0]
            return CanonicalFixtureResolution(
                source_event_id=event.source_event_id,
                status=CanonicalResolutionStatus.UNMATCHED,
                canonical_fixture_id=None,
                canonical_match_id=None,
                orientation=FixtureOrientation.UNKNOWN,
                kickoff_delta_seconds=best.kickoff_delta_seconds,
                best_score=best.score,
                runner_up_score=None,
                candidate_margin=None,
                reason=(
                    "NO_ELIGIBLE_CANONICAL_FIXTURE:"
                    + ",".join(best.blockers)
                ),
                provenance=best.provenance,
                candidate=best,
                candidates=tuple(candidates),
            )

        best = eligible[0]
        runner_up = eligible[1] if len(eligible) > 1 else None
        margin = (
            best.score - runner_up.score
            if runner_up is not None
            else None
        )

        if (
            runner_up is not None
            and margin is not None
            and margin < self.MIN_FIXTURE_MARGIN
        ):
            return CanonicalFixtureResolution(
                source_event_id=event.source_event_id,
                status=CanonicalResolutionStatus.REVIEW,
                canonical_fixture_id=None,
                canonical_match_id=None,
                orientation=FixtureOrientation.UNKNOWN,
                kickoff_delta_seconds=best.kickoff_delta_seconds,
                best_score=best.score,
                runner_up_score=runner_up.score,
                candidate_margin=round(margin, 3),
                reason="MULTIPLE_PLAUSIBLE_CANONICAL_FIXTURES",
                provenance=best.provenance,
                candidate=best,
                candidates=tuple(candidates),
            )

        return CanonicalFixtureResolution(
            source_event_id=event.source_event_id,
            status=CanonicalResolutionStatus.MATCHED,
            canonical_fixture_id=str(
                best.fixture.api_football_fixture_id
            ),
            canonical_match_id=best.fixture.match_id,
            orientation=best.orientation,
            kickoff_delta_seconds=best.kickoff_delta_seconds,
            best_score=best.score,
            runner_up_score=(
                runner_up.score if runner_up else None
            ),
            candidate_margin=(
                round(margin, 3) if margin is not None else None
            ),
            reason="UNIQUE_CANONICAL_FIXTURE",
            provenance=best.provenance,
            candidate=best,
            candidates=tuple(candidates),
        )

    def resolve_all(
        self,
        events: list[NormalizedEvent],
        fixtures: list[FixtureCandidate],
    ) -> tuple[CanonicalFixtureResolution, ...]:
        results = [
            self.resolve(event, fixtures)
            for event in events
        ]

        counts = Counter(
            row.canonical_fixture_id
            for row in results
            if row.status == CanonicalResolutionStatus.MATCHED
            and row.canonical_fixture_id is not None
        )

        final: list[CanonicalFixtureResolution] = []

        for row in results:
            if (
                row.status == CanonicalResolutionStatus.MATCHED
                and row.canonical_fixture_id is not None
                and counts[row.canonical_fixture_id] > 1
            ):
                final.append(replace(
                    row,
                    status=CanonicalResolutionStatus.REVIEW,
                    canonical_fixture_id=None,
                    canonical_match_id=None,
                    orientation=FixtureOrientation.UNKNOWN,
                    reason=(
                        "MULTIPLE_BETON_EVENTS_FOR_CANONICAL_FIXTURE"
                    ),
                    provenance=row.provenance
                    + ("COLLISION_FAIL_CLOSED",),
                ))
            else:
                final.append(row)

        return tuple(final)
