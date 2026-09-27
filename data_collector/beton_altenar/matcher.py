"""Conservative, read-only reconciliation with canonical API-Football fixtures."""

from __future__ import annotations

import re
import unicodedata
import logging

from collections import Counter
from dataclasses import dataclass
from datetime import datetime
from enum import StrEnum

from rapidfuzz import fuzz

from .types import NormalizedEvent


logger = logging.getLogger(__name__)


class MatchClassification(StrEnum):
    MATCHED_HIGH_CONFIDENCE = "MATCHED_HIGH_CONFIDENCE"
    AMBIGUOUS = "AMBIGUOUS"
    UNMATCHED = "UNMATCHED"


@dataclass(frozen=True)
class FixtureCandidate:
    match_id: int
    api_football_fixture_id: str
    kickoff: datetime
    home_name: str
    away_name: str
    league_name: str | None = None
    country_code: str | None = None
    home_aliases: tuple[str, ...] = ()
    away_aliases: tuple[str, ...] = ()
    home_team_id: int | None = None
    away_team_id: int | None = None
    home_api_team_id: str | None = None
    away_api_team_id: str | None = None
    tournament_id: int | None = None
    api_league_id: str | None = None
    league_aliases: tuple[str, ...] = ()
    country_name: str | None = None
    api_season: int | str | None = None
    league_type: str | None = None


@dataclass(frozen=True)
class CandidateEvidence:
    fixture: FixtureCandidate
    kickoff_delta_seconds: int
    home_similarity: float
    away_similarity: float
    exact_names: bool


@dataclass(frozen=True)
class FixtureMatchResult:
    event: NormalizedEvent
    classification: MatchClassification
    fixture: FixtureCandidate | None
    candidates: tuple[CandidateEvidence, ...]
    reason: str


def normalize_team_name(value: str | None) -> str:
    """Apply only case, Unicode, apostrophe, punctuation and whitespace cleanup."""
    text = unicodedata.normalize("NFKC", value or "").casefold()
    text = text.replace("’", "'").replace("`", "'")
    return " ".join(re.sub(r"[^\w]+", " ", text, flags=re.UNICODE).split())


def _structure(value: str | None) -> tuple[bool, frozenset[str], bool]:
    normalized = normalize_team_name(value)
    tokens = normalized.split()
    women = any(
        token in {"w", "women", "woman", "ladies", "wfc", "fem", "feminino", "femenino"}
        for token in tokens
    )
    age_groups = frozenset(
        f"u{match.group(1)}"
        for token in tokens
        if (match := re.fullmatch(r"u[-_ ]?(\d{1,2})", token))
    )
    reserve = any(token in {"reserves", "reserve", "ii"} for token in tokens)
    reserve = reserve or (len(tokens) > 1 and tokens[-1] == "b")
    return women, age_groups, reserve


def _compatible(source: str | None, candidate: str | None) -> bool:
    return _structure(source) == _structure(candidate)


def _best_similarity(source: str, names: tuple[str, ...]) -> tuple[float, bool]:
    source_key = normalize_team_name(source)
    keys = {normalize_team_name(name) for name in names if name}
    if source_key in keys:
        return 100.0, True
    scores = [fuzz.ratio(source_key, key) for key in keys]
    return (max(scores) if scores else 0.0), False


class BetonFixtureMatcher:
    """Reject ambiguity; accept only a unique exact or extremely close pairing."""

    MAX_DELTA_SECONDS = 20 * 60
    FUZZY_MAX_DELTA_SECONDS = 10 * 60
    FUZZY_MIN_WEAK = 93.0
    FUZZY_MIN_AVERAGE = 96.0

    def match(self, event: NormalizedEvent, fixtures: list[FixtureCandidate]) -> FixtureMatchResult:
        if not event.kickoff or not event.home_name or not event.away_name:
            return FixtureMatchResult(event, MatchClassification.UNMATCHED, None, (), "MISSING_IDENTITY")
        if not event.team_order_verified:
            return FixtureMatchResult(event, MatchClassification.UNMATCHED, None, (), "UNVERIFIED_TEAM_ORDER")

        credible: list[CandidateEvidence] = []
        for fixture in fixtures:
            if event.kickoff.tzinfo is None or fixture.kickoff.tzinfo is None:
                continue
            delta = int(abs((event.kickoff - fixture.kickoff).total_seconds()))
            if delta > self.MAX_DELTA_SECONDS:
                continue
            home_names = (fixture.home_name, *fixture.home_aliases)
            away_names = (fixture.away_name, *fixture.away_aliases)
            if not any(_compatible(event.home_name, name) for name in home_names):
                continue
            if not any(_compatible(event.away_name, name) for name in away_names):
                continue
            home_score, home_exact = _best_similarity(event.home_name, home_names)
            away_score, away_exact = _best_similarity(event.away_name, away_names)
            exact = home_exact and away_exact
            fuzzy_pass = (
                delta <= self.FUZZY_MAX_DELTA_SECONDS
                and min(home_score, away_score) >= self.FUZZY_MIN_WEAK
                and (home_score + away_score) / 2 >= self.FUZZY_MIN_AVERAGE
            )
            if exact or fuzzy_pass:
                credible.append(CandidateEvidence(
                    fixture=fixture,
                    kickoff_delta_seconds=delta,
                    home_similarity=home_score,
                    away_similarity=away_score,
                    exact_names=exact,
                ))

        credible.sort(key=lambda row: (
            not row.exact_names,
            row.kickoff_delta_seconds,
            -(row.home_similarity + row.away_similarity),
            row.fixture.match_id,
        ))
        if not credible:
            return FixtureMatchResult(
                event, MatchClassification.UNMATCHED, None, (), "NO_CREDIBLE_UNIQUE_FIXTURE"
            )
        if len(credible) > 1:
            return FixtureMatchResult(
                event, MatchClassification.AMBIGUOUS, None, tuple(credible), "MULTIPLE_CREDIBLE_FIXTURES"
            )
        return FixtureMatchResult(
            event,
            MatchClassification.MATCHED_HIGH_CONFIDENCE,
            credible[0].fixture,
            tuple(credible),
            "UNIQUE_EXACT_NAMES" if credible[0].exact_names else "UNIQUE_HIGH_SIMILARITY_NAMES",
        )

    def match_all(
        self,
        events: list[NormalizedEvent],
        fixtures: list[FixtureCandidate],
    ) -> list[FixtureMatchResult]:
        results = [self.match(event, fixtures) for event in events]
        fixture_counts = Counter(
            result.fixture.match_id
            for result in results
            if result.classification == MatchClassification.MATCHED_HIGH_CONFIDENCE and result.fixture
        )
        final: list[FixtureMatchResult] = []
        for result in results:
            if result.fixture and fixture_counts[result.fixture.match_id] > 1:
                final.append(FixtureMatchResult(
                    result.event,
                    MatchClassification.AMBIGUOUS,
                    None,
                    result.candidates,
                    "MULTIPLE_BETON_EVENTS_FOR_FIXTURE",
                ))
            else:
                final.append(result)
        counts = Counter(result.classification for result in final)
        logger.info(
            "beton_match_summary matched=%s ambiguous=%s unmatched=%s",
            counts[MatchClassification.MATCHED_HIGH_CONFIDENCE],
            counts[MatchClassification.AMBIGUOUS],
            counts[MatchClassification.UNMATCHED],
        )
        return final
