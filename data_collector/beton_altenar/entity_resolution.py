"""Offline-only diagnostics for unresolved BETON/API-Football identities.

Nothing in this module persists or changes matcher acceptance.  Prefix removal,
transliteration and fuzzy scores are evidence for an audit, never identities.
"""

from __future__ import annotations

import re
import unicodedata

from collections import Counter, defaultdict
from dataclasses import dataclass
from typing import Iterable

from rapidfuzz import fuzz

from .matcher import (
    BetonFixtureMatcher,
    FixtureCandidate,
    FixtureMatchResult,
    MatchClassification,
    normalize_team_name,
)
from .types import NormalizedEvent


FOOTBALL_DESIGNATORS = {
    "ac", "afc", "as", "cd", "cf", "fc", "fk", "nk", "pfc", "pfk",
    "rcd", "sc", "sk",
}
GENERIC_CATEGORIES = {
    "africa", "asia", "europe", "international", "north america",
    "oceania", "south america", "world",
}
ABBREVIATIONS = {
    "ath": "athletic",
    "dep": "deportivo",
    "int": "internacional",
    "st": "saint",
    "utd": "united",
}


def casefolded(value: str | None) -> str:
    return unicodedata.normalize("NFKC", value or "").casefold().strip()


def punctuation_normalized(value: str | None) -> str:
    return normalize_team_name(value)


def football_normalized(value: str | None) -> str:
    tokens = punctuation_normalized(value).split()
    while tokens and tokens[0] in FOOTBALL_DESIGNATORS:
        tokens.pop(0)
    while tokens and tokens[-1] in FOOTBALL_DESIGNATORS:
        tokens.pop()
    return " ".join(tokens)


def ascii_normalized(value: str | None) -> str:
    folded = unicodedata.normalize("NFKD", football_normalized(value))
    return "".join(character for character in folded if not unicodedata.combining(character))


def structure(value: str | None) -> tuple[bool, frozenset[str], bool]:
    tokens = punctuation_normalized(value).split()
    women = any(
        token in {"f", "fem", "femenino", "feminino", "ladies", "w", "wfc", "woman", "women"}
        for token in tokens
    )
    ages = frozenset(
        f"u{match.group(1)}"
        for token in tokens
        if (match := re.fullmatch(r"u(\d{1,2})", token))
    )
    youth = "youth" in tokens
    if youth:
        ages = ages | {"youth"}
    reserve = any(token in {"reserve", "reserves", "ii"} for token in tokens)
    reserve = reserve or (len(tokens) > 1 and tokens[-1] == "b")
    return women, ages, reserve


def _expanded_abbreviation(value: str) -> str:
    return " ".join(ABBREVIATIONS.get(token, token) for token in value.split())


def _token_overlap(left: str, right: str) -> float:
    left_tokens, right_tokens = set(left.split()), set(right.split())
    union = left_tokens | right_tokens
    return len(left_tokens & right_tokens) / len(union) if union else 0.0


@dataclass(frozen=True)
class NameEvidence:
    source_raw: str
    candidate_raw: str
    source_casefolded: str
    candidate_casefolded: str
    source_punctuation: str
    candidate_punctuation: str
    source_football: str
    candidate_football: str
    raw_equal: bool
    casefold_equal: bool
    punctuation_equal: bool
    football_equal: bool
    transliteration_equal: bool
    abbreviation_variant: bool
    token_overlap: float
    ratio: float
    token_set_ratio: float
    wratio: float
    gender_compatible: bool
    youth_compatible: bool
    reserve_compatible: bool

    @property
    def structure_compatible(self) -> bool:
        return self.gender_compatible and self.youth_compatible and self.reserve_compatible

    @property
    def similarity(self) -> float:
        return max(self.ratio, self.token_set_ratio, self.wratio)

    @property
    def current_matcher_strong(self) -> bool:
        return self.structure_compatible and (
            self.punctuation_equal or self.ratio >= BetonFixtureMatcher.FUZZY_MIN_AVERAGE
        )

    @property
    def diagnostic_variant(self) -> bool:
        return (
            self.football_equal
            or self.transliteration_equal
            or self.abbreviation_variant
            or (self.token_overlap >= 0.5 and self.similarity >= 70)
        )


def compare_names(source: str | None, candidate: str | None) -> NameEvidence:
    source_raw, candidate_raw = source or "", candidate or ""
    source_case, candidate_case = casefolded(source), casefolded(candidate)
    source_punct, candidate_punct = punctuation_normalized(source), punctuation_normalized(candidate)
    source_football, candidate_football = football_normalized(source), football_normalized(candidate)
    source_structure, candidate_structure = structure(source), structure(candidate)
    expanded_source = _expanded_abbreviation(source_football)
    expanded_candidate = _expanded_abbreviation(candidate_football)
    source_tokens, candidate_tokens = set(source_football.split()), set(candidate_football.split())
    abbreviation = (
        expanded_source == expanded_candidate
        or (bool(source_tokens) and source_tokens < candidate_tokens)
        or (bool(candidate_tokens) and candidate_tokens < source_tokens)
    )
    return NameEvidence(
        source_raw=source_raw,
        candidate_raw=candidate_raw,
        source_casefolded=source_case,
        candidate_casefolded=candidate_case,
        source_punctuation=source_punct,
        candidate_punctuation=candidate_punct,
        source_football=source_football,
        candidate_football=candidate_football,
        raw_equal=source_raw == candidate_raw,
        casefold_equal=source_case == candidate_case,
        punctuation_equal=source_punct == candidate_punct,
        football_equal=bool(source_football) and source_football == candidate_football,
        transliteration_equal=(
            bool(ascii_normalized(source))
            and ascii_normalized(source) == ascii_normalized(candidate)
            and source_football != candidate_football
        ),
        abbreviation_variant=abbreviation and source_football != candidate_football,
        token_overlap=_token_overlap(source_football, candidate_football),
        ratio=fuzz.ratio(source_punct, candidate_punct),
        token_set_ratio=fuzz.token_set_ratio(source_punct, candidate_punct),
        wratio=fuzz.WRatio(source_punct, candidate_punct),
        gender_compatible=source_structure[0] == candidate_structure[0],
        youth_compatible=source_structure[1] == candidate_structure[1],
        reserve_compatible=source_structure[2] == candidate_structure[2],
    )


def _best_name_evidence(source: str, names: Iterable[str]) -> NameEvidence:
    comparisons = [compare_names(source, name) for name in names if name]
    if not comparisons:
        return compare_names(source, "")
    return max(
        comparisons,
        key=lambda row: (
            row.punctuation_equal,
            row.football_equal,
            row.transliteration_equal,
            row.similarity,
        ),
    )


@dataclass(frozen=True)
class ContextEvidence:
    league_compatible: bool | None
    country_compatible: bool | None
    league_similarity: float

    @property
    def safely_aligned(self) -> bool:
        return (
            self.league_compatible is not False
            and self.country_compatible is not False
            and (self.league_compatible is True or self.country_compatible is True)
        )


@dataclass(frozen=True)
class TimeCandidateEvidence:
    fixture: FixtureCandidate
    kickoff_delta_seconds: int
    home: NameEvidence
    away: NameEvidence
    reverse_home: NameEvidence
    reverse_away: NameEvidence
    context: ContextEvidence

    @property
    def direct_average(self) -> float:
        return (self.home.similarity + self.away.similarity) / 2

    @property
    def reverse_average(self) -> float:
        return (self.reverse_home.similarity + self.reverse_away.similarity) / 2

    @property
    def orientation_consistent(self) -> bool:
        return self.direct_average >= self.reverse_average


@dataclass(frozen=True)
class AliasObservation:
    event_id: str
    source_competitor_id: str
    source_name: str
    api_team_id: str
    api_name: str
    fixture_match_id: int
    side: str
    evidence_kind: str
    confidence: str


@dataclass(frozen=True)
class EventDiagnostic:
    event: NormalizedEvent
    bucket: str
    candidates: tuple[TimeCandidateEvidence, ...]
    alias_observations: tuple[AliasObservation, ...] = ()


def _context(event: NormalizedEvent, fixture: FixtureCandidate) -> ContextEvidence:
    league_names = (fixture.league_name or "", *fixture.league_aliases)
    league_comparisons = [compare_names(event.source_champ_name or "", name) for name in league_names if name]
    league_similarity = max((row.similarity for row in league_comparisons), default=0.0)
    league_compatible = None
    if event.source_champ_name and league_comparisons:
        league_compatible = any(
            row.punctuation_equal or row.football_equal or row.transliteration_equal or row.similarity >= 90
            for row in league_comparisons
        )

    source_country = punctuation_normalized(event.source_category_name)
    fixture_country = punctuation_normalized(fixture.country_name or fixture.country_code)
    country_compatible = None
    if source_country and source_country not in GENERIC_CATEGORIES and fixture_country:
        country_compatible = (
            source_country == fixture_country
            or ascii_normalized(source_country) == ascii_normalized(fixture_country)
        )
    return ContextEvidence(league_compatible, country_compatible, league_similarity)


def candidate_evidence(event: NormalizedEvent, fixture: FixtureCandidate) -> TimeCandidateEvidence:
    home_names = (fixture.home_name, *fixture.home_aliases)
    away_names = (fixture.away_name, *fixture.away_aliases)
    return TimeCandidateEvidence(
        fixture=fixture,
        kickoff_delta_seconds=int(abs((event.kickoff - fixture.kickoff).total_seconds())),
        home=_best_name_evidence(event.home_name or "", home_names),
        away=_best_name_evidence(event.away_name or "", away_names),
        reverse_home=_best_name_evidence(event.home_name or "", away_names),
        reverse_away=_best_name_evidence(event.away_name or "", home_names),
        context=_context(event, fixture),
    )


def _variant_kind(evidence: NameEvidence) -> str:
    if evidence.football_equal:
        return "PREFIX_SUFFIX_VARIANT"
    if evidence.transliteration_equal:
        return "TRANSLITERATION_VARIANT"
    if evidence.abbreviation_variant:
        return "ABBREVIATION_VARIANT"
    return "NAME_VARIANT"


def _label_bucket(candidate: TimeCandidateEvidence) -> str | None:
    comparisons = (candidate.home, candidate.away)
    if any(not row.gender_compatible for row in comparisons):
        return "WOMEN_LABEL_VARIANT"
    if any(not row.youth_compatible for row in comparisons):
        return "YOUTH_LABEL_VARIANT"
    if any(not row.reserve_compatible for row in comparisons):
        return "RESERVE_B_TEAM_VARIANT"
    return None


def _primary_bucket(candidates: list[TimeCandidateEvidence]) -> str:
    if not candidates:
        return "NO_TIME_CANDIDATE"
    best = candidates[0]
    if best.reverse_average >= 85 and best.reverse_average > best.direct_average + 10:
        return "HOME_AWAY_ORIENTATION_ISSUE"
    label = _label_bucket(best)
    if label and best.direct_average >= 55:
        return label
    if (
        (best.context.country_compatible is False or best.context.league_compatible is False)
        and min(best.home.similarity, best.away.similarity) >= 88
    ):
        return "LEAGUE_OR_COUNTRY_MISMATCH"
    if (
        (best.home.football_equal and best.away.current_matcher_strong)
        or (best.away.football_equal and best.home.current_matcher_strong)
    ):
        return "PREFIX_SUFFIX_VARIANT"
    if (
        (best.home.transliteration_equal and best.away.current_matcher_strong)
        or (best.away.transliteration_equal and best.home.current_matcher_strong)
    ):
        return "TRANSLITERATION_VARIANT"
    if (
        (best.home.abbreviation_variant and best.away.current_matcher_strong)
        or (best.away.abbreviation_variant and best.home.current_matcher_strong)
    ):
        return "ABBREVIATION_VARIANT"
    if len(candidates) == 1:
        return "ONE_TIME_CANDIDATE_NAME_MISMATCH"
    if len(candidates) > 1:
        return "MULTIPLE_TIME_CANDIDATES"
    return "OTHER"


def _alias_observation(event: NormalizedEvent, candidate: TimeCandidateEvidence) -> AliasObservation | None:
    if candidate.kickoff_delta_seconds > 5 * 60 or not candidate.orientation_consistent:
        return None
    if not candidate.context.safely_aligned:
        return None
    if not candidate.home.structure_compatible or not candidate.away.structure_compatible:
        return None
    sides = (
        (
            "home", candidate.home, candidate.away,
            event.home_source_competitor_id, event.home_name,
            candidate.fixture.home_api_team_id, candidate.fixture.home_name,
        ),
        (
            "away", candidate.away, candidate.home,
            event.away_source_competitor_id, event.away_name,
            candidate.fixture.away_api_team_id, candidate.fixture.away_name,
        ),
    )
    proposed = []
    for side, target, opponent, source_id, source_name, api_id, api_name in sides:
        if (
            not target.current_matcher_strong
            and target.diagnostic_variant
            and opponent.current_matcher_strong
            and source_id and source_name and api_id
        ):
            proposed.append(AliasObservation(
                event_id=event.source_event_id,
                source_competitor_id=source_id,
                source_name=source_name,
                api_team_id=api_id,
                api_name=api_name,
                fixture_match_id=candidate.fixture.match_id,
                side=side,
                evidence_kind=_variant_kind(target),
                confidence="HIGH_CONFIDENCE_ALIAS_CANDIDATE",
            ))
    return proposed[0] if len(proposed) == 1 else None


class EntityResolutionAuditor:
    def __init__(self, fixtures: list[FixtureCandidate]):
        self.fixtures = fixtures

    def audit(
        self,
        events: list[NormalizedEvent],
        baseline: list[FixtureMatchResult] | None = None,
    ) -> dict:
        baseline = baseline or BetonFixtureMatcher().match_all(events, self.fixtures)
        baseline_by_event = {result.event.source_event_id: result for result in baseline}
        unmatched = [
            event for event in events
            if baseline_by_event[event.source_event_id].classification == MatchClassification.UNMATCHED
        ]
        event_diagnostics: list[EventDiagnostic] = []
        raw_observations: list[AliasObservation] = []
        for event in unmatched:
            candidates = []
            if event.kickoff and event.home_name and event.away_name:
                candidates = [
                    candidate_evidence(event, fixture)
                    for fixture in self.fixtures
                    if fixture.kickoff.tzinfo is not None
                    and abs((event.kickoff - fixture.kickoff).total_seconds())
                    <= BetonFixtureMatcher.MAX_DELTA_SECONDS
                ]
            candidates.sort(key=lambda row: (
                -row.direct_average,
                not row.context.safely_aligned,
                row.kickoff_delta_seconds,
                row.fixture.match_id,
            ))
            observations = [
                observation
                for candidate in candidates
                if (observation := _alias_observation(event, candidate)) is not None
            ]
            # A safe proposal must resolve to exactly one fixture/team candidate.
            unique_observations = {
                (row.source_competitor_id, row.api_team_id, row.fixture_match_id): row
                for row in observations
            }
            accepted = tuple(unique_observations.values()) if len(unique_observations) == 1 else ()
            raw_observations.extend(unique_observations.values())
            event_diagnostics.append(EventDiagnostic(
                event=event,
                bucket=_primary_bucket(candidates),
                candidates=tuple(candidates),
                alias_observations=accepted,
            ))

        team_aliases = self._aggregate_team_aliases(raw_observations)
        high_aliases = {
            row["beton_competitor_id"]: row
            for row in team_aliases
            if row["confidence_class"] == "HIGH_CONFIDENCE_ALIAS_CANDIDATE"
        }
        simulated = self._simulate(events, baseline, high_aliases)
        league_aliases = self._aggregate_leagues(baseline, event_diagnostics, simulated["matches"])
        examples = self._examples(event_diagnostics, team_aliases)
        return {
            "event_count": len(events),
            "baseline_matched": sum(
                result.classification == MatchClassification.MATCHED_HIGH_CONFIDENCE
                for result in baseline
            ),
            "baseline_ambiguous": sum(
                result.classification == MatchClassification.AMBIGUOUS for result in baseline
            ),
            "baseline_unmatched": len(unmatched),
            "reason_buckets": dict(sorted(Counter(row.bucket for row in event_diagnostics).items())),
            "team_aliases": team_aliases,
            "league_aliases": league_aliases,
            "simulation": {key: value for key, value in simulated.items() if key != "matches"},
            "examples": examples,
            "event_diagnostics": event_diagnostics,
        }

    @staticmethod
    def _aggregate_team_aliases(observations: list[AliasObservation]) -> list[dict]:
        targets = defaultdict(lambda: defaultdict(list))
        for row in observations:
            targets[row.source_competitor_id][row.api_team_id].append(row)
        result = []
        for source_id, by_target in targets.items():
            conflict_count = sum(len(rows) for rows in by_target.values()) - max(map(len, by_target.values()))
            for api_id, rows in by_target.items():
                confidence = (
                    "HIGH_CONFIDENCE_ALIAS_CANDIDATE"
                    if len(by_target) == 1
                    else "CONFLICTING"
                )
                first = rows[0]
                result.append({
                    "beton_competitor_id": source_id,
                    "beton_name": first.source_name,
                    "api_football_team_id": api_id,
                    "api_football_name": first.api_name,
                    "support_count": len({row.event_id for row in rows}),
                    "conflict_count": conflict_count,
                    "confidence_class": confidence,
                    "evidence_kinds": sorted({row.evidence_kind for row in rows}),
                    "event_ids": sorted({row.event_id for row in rows}),
                })
        return sorted(result, key=lambda row: (
            row["confidence_class"] != "HIGH_CONFIDENCE_ALIAS_CANDIDATE",
            -row["support_count"],
            row["beton_name"],
        ))

    def _simulate(self, events, baseline, high_aliases):
        baseline_ids = {
            result.event.source_event_id
            for result in baseline
            if result.classification == MatchClassification.MATCHED_HIGH_CONFIDENCE
        }
        proposed = []
        for event in events:
            if event.source_event_id in baseline_ids or not event.kickoff:
                continue
            candidates = []
            for fixture in self.fixtures:
                delta = abs((event.kickoff - fixture.kickoff).total_seconds())
                if delta > BetonFixtureMatcher.MAX_DELTA_SECONDS:
                    continue
                evidence = candidate_evidence(event, fixture)
                home_alias = high_aliases.get(event.home_source_competitor_id or "")
                away_alias = high_aliases.get(event.away_source_competitor_id or "")
                home_ok = evidence.home.current_matcher_strong or (
                    home_alias and home_alias["api_football_team_id"] == fixture.home_api_team_id
                )
                away_ok = evidence.away.current_matcher_strong or (
                    away_alias and away_alias["api_football_team_id"] == fixture.away_api_team_id
                )
                if home_ok and away_ok and evidence.home.structure_compatible and evidence.away.structure_compatible:
                    candidates.append((fixture, evidence, home_alias, away_alias))
            if len(candidates) == 1:
                proposed.append((event, *candidates[0]))

        fixture_counts = Counter(row[1].match_id for row in proposed)
        accepted = [row for row in proposed if fixture_counts[row[1].match_id] == 1]
        aliases_used = {
            alias["beton_competitor_id"]
            for _event, _fixture, evidence, home_alias, away_alias in accepted
            for alias, already_strong in (
                (home_alias, evidence.home.current_matcher_strong),
                (away_alias, evidence.away.current_matcher_strong),
            )
            if alias and not already_strong
        }
        final_matched = len(baseline_ids) + len(accepted)
        return {
            "additional_matched": len(accepted),
            "final_matched": final_matched,
            "remaining_unmatched": len(events) - final_matched,
            "coverage_pct": 100 * final_matched / len(events) if events else 0.0,
            "aliases_required": len(aliases_used),
            "alias_competitor_ids_used": sorted(aliases_used),
            "matches": accepted,
        }

    @staticmethod
    def _aggregate_leagues(baseline, diagnostics, simulated_matches):
        observations = []
        for result in baseline:
            if result.classification == MatchClassification.MATCHED_HIGH_CONFIDENCE and result.fixture:
                observations.append((result.event, result.fixture))
        observations.extend((event, fixture) for event, fixture, *_rest in simulated_matches)
        mappings = defaultdict(lambda: defaultdict(list))
        for event, fixture in observations:
            if event.source_champ_id and fixture.api_league_id:
                mappings[event.source_champ_id][fixture.api_league_id].append((event, fixture))
        result = []
        for champ_id, targets in mappings.items():
            for league_id, rows in targets.items():
                first_event, first_fixture = rows[0]
                conflicts = sum(len(items) for items in targets.values()) - len(rows)
                context = _context(first_event, first_fixture)
                if len(targets) > 1:
                    confidence = "CONFLICTING"
                elif context.safely_aligned:
                    confidence = "HIGH_CONFIDENCE_ALIAS_CANDIDATE"
                else:
                    confidence = "NEEDS_REVIEW"
                result.append({
                    "beton_champ_id": champ_id,
                    "beton_champ_name": first_event.source_champ_name,
                    "api_football_league_id": league_id,
                    "api_football_league_name": first_fixture.league_name,
                    "support_count": len({event.source_event_id for event, _fixture in rows}),
                    "conflict_count": conflicts,
                    "confidence_class": confidence,
                })
        return sorted(result, key=lambda row: (
            row["confidence_class"] != "HIGH_CONFIDENCE_ALIAS_CANDIDATE",
            -row["support_count"],
            row["beton_champ_name"] or "",
        ))

    @staticmethod
    def _examples(diagnostics, aliases):
        alias_event_ids = {
            event_id
            for alias in aliases
            if alias["confidence_class"] == "HIGH_CONFIDENCE_ALIAS_CANDIDATE"
            for event_id in alias["event_ids"]
        }
        safe = sorted(
            (row for row in diagnostics if row.event.source_event_id in alias_event_ids),
            key=lambda row: (row.bucket, row.event.source_event_id),
        )
        rejected = sorted(
            (row for row in diagnostics if row.event.source_event_id not in alias_event_ids),
            key=lambda row: (row.bucket, row.event.source_event_id),
        )
        # Keep the report representative rather than allowing the largest bucket
        # or the safe proposals to consume every example slot.
        rejected_by_bucket = defaultdict(list)
        for row in rejected:
            rejected_by_bucket[row.bucket].append(row)
        diverse_rejected = [rows[0] for _bucket, rows in sorted(rejected_by_bucket.items())]
        remaining_rejected = [row for row in rejected if row not in diverse_rejected]
        ordered = safe[:10] + diverse_rejected
        ordered.extend((safe[10:] + remaining_rejected)[:max(0, 20 - len(ordered))])
        examples = []
        for diagnostic in ordered[:20]:
            candidate = diagnostic.candidates[0] if diagnostic.candidates else None
            examples.append({
                "event_id": diagnostic.event.source_event_id,
                "beton_event": diagnostic.event.source_event_name,
                "bucket": diagnostic.bucket,
                "disposition": (
                    "SAFE_ALIAS_CANDIDATE"
                    if diagnostic.event.source_event_id in alias_event_ids
                    else "REJECTED_OR_UNRESOLVED"
                ),
                "candidate_count": len(diagnostic.candidates),
                "api_fixture": (
                    f"{candidate.fixture.home_name} vs. {candidate.fixture.away_name}"
                    if candidate else None
                ),
                "kickoff_delta_seconds": candidate.kickoff_delta_seconds if candidate else None,
                "home_similarity": round(candidate.home.similarity, 2) if candidate else None,
                "away_similarity": round(candidate.away.similarity, 2) if candidate else None,
                "league_compatible": candidate.context.league_compatible if candidate else None,
                "country_compatible": candidate.context.country_compatible if candidate else None,
                "gender_compatible": candidate.home.gender_compatible and candidate.away.gender_compatible if candidate else None,
                "youth_compatible": candidate.home.youth_compatible and candidate.away.youth_compatible if candidate else None,
                "reserve_compatible": candidate.home.reserve_compatible and candidate.away.reserve_compatible if candidate else None,
                "orientation_consistent": candidate.orientation_consistent if candidate else None,
                "alias_candidates": [
                    {
                        "beton": row.source_name,
                        "api_football": row.api_name,
                        "classification": row.confidence,
                        "evidence": row.evidence_kind,
                    }
                    for row in diagnostic.alias_observations
                ],
            })
        return examples
