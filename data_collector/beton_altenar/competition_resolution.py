"""Offline competition-identity audit and gated rematching simulation."""

from __future__ import annotations

import re
import unicodedata

from collections import Counter, defaultdict
from dataclasses import dataclass

from rapidfuzz import fuzz

from .entity_resolution import (
    EntityResolutionAuditor,
    EventDiagnostic,
    candidate_evidence,
    punctuation_normalized,
)
from .matcher import (
    BetonFixtureMatcher,
    FixtureCandidate,
    FixtureMatchResult,
    MatchClassification,
)
from .types import NormalizedEvent


GENERIC_CATEGORIES = {
    "africa", "asia", "europe", "international", "north america",
    "oceania", "south america", "world",
}


def normalize_competition_name(value: str | None) -> str:
    text = unicodedata.normalize("NFKC", value or "").casefold()
    text = text.replace("women's", "women").replace("womens", "women")
    text = re.sub(r"\bu[\s-]?(\d{1,2})\b", r"u\1", text)
    text = re.sub(r"\bdiv\.?\b", "division", text)
    text = re.sub(r"\b(\d+)(?:st|nd|rd|th)\b", r"\1", text)
    return " ".join(re.sub(r"[^\w]+", " ", text).split())


def competition_structure(value: str | None) -> tuple[bool, frozenset[str], bool, str | None]:
    normalized = normalize_competition_name(value)
    tokens = set(normalized.split())
    # Single-letter group suffixes (for example ``Girone F`` or ``Group W``)
    # are common competition subdivisions, so they are not safe gender markers.
    women = bool(tokens & {"fem", "feminino", "femenino", "ladies", "woman", "women"})
    ages = frozenset(
        token for token in tokens if re.fullmatch(r"u\d{1,2}", token)
    )
    if "youth" in tokens:
        ages = ages | {"youth"}
    # A league suffix such as Group B, Division B or II is not evidence of a
    # reserve competition. Require an explicit reserve concept at this level.
    reserve = bool(tokens & {"reserve", "reserves"}) or "b team" in normalized
    kind = None
    if tokens & {"cup", "copa", "pokal", "trophy"}:
        kind = "CUP"
    elif tokens & {"division", "league", "liga", "ligue", "serie"}:
        kind = "LEAGUE"
    return women, ages, reserve, kind


def competition_name_similarity(left: str | None, right: str | None) -> float:
    return fuzz.WRatio(normalize_competition_name(left), normalize_competition_name(right))


def _country_key(value: str | None) -> str:
    normalized = punctuation_normalized(value)
    folded = unicodedata.normalize("NFKD", normalized)
    return "".join(character for character in folded if not unicodedata.combining(character))


def country_compatibility(event: NormalizedEvent, fixture: FixtureCandidate) -> bool | None:
    source = _country_key(event.source_category_name)
    target = _country_key(fixture.country_name)
    if not source or source in GENERIC_CATEGORIES or not target:
        return None
    if source == target:
        return True
    source_iso = (event.source_category_iso or "").casefold()
    target_code = (fixture.country_code or "").casefold()
    if source_iso and target_code and source_iso == target_code:
        return True
    return False


def competition_structure_compatible(event: NormalizedEvent, fixture: FixtureCandidate) -> bool:
    source = competition_structure(event.source_champ_name)
    target = competition_structure(fixture.league_name)
    if source[:3] != target[:3]:
        return False
    return not (source[3] and target[3] and source[3] != target[3])


@dataclass(frozen=True)
class CompetitionObservation:
    event: NormalizedEvent
    fixture: FixtureCandidate
    evidence_source: str


def _one_to_one(results: list[FixtureMatchResult]) -> list[FixtureMatchResult]:
    fixture_counts = Counter(
        result.fixture.match_id
        for result in results
        if result.classification == MatchClassification.MATCHED_HIGH_CONFIDENCE and result.fixture
    )
    final = []
    for result in results:
        if result.fixture and fixture_counts[result.fixture.match_id] > 1:
            final.append(FixtureMatchResult(
                event=result.event,
                classification=MatchClassification.AMBIGUOUS,
                fixture=None,
                candidates=result.candidates,
                reason="MULTIPLE_BETON_EVENTS_FOR_FIXTURE",
            ))
        else:
            final.append(result)
    return final


def match_with_fixture_sets(
    events: list[NormalizedEvent],
    fixture_sets: dict[str, list[FixtureCandidate]],
) -> list[FixtureMatchResult]:
    matcher = BetonFixtureMatcher()
    return _one_to_one([
        matcher.match(event, fixture_sets.get(event.source_event_id, []))
        for event in events
    ])


class CompetitionResolutionAuditor:
    """Derive conservative competition maps and simulate gates in memory."""

    def __init__(self, fixtures: list[FixtureCandidate]):
        self.fixtures = fixtures
        self.fixture_by_match_id = {fixture.match_id: fixture for fixture in fixtures}

    def audit(
        self,
        events: list[NormalizedEvent],
        baseline: list[FixtureMatchResult] | None = None,
        entity_report: dict | None = None,
    ) -> dict:
        baseline = baseline or BetonFixtureMatcher().match_all(events, self.fixtures)
        entity_report = entity_report or EntityResolutionAuditor(self.fixtures).audit(events, baseline)
        observations = self._observations(baseline, entity_report)
        competition_maps = self._aggregate_maps(events, observations)
        high_maps = {
            row["beton_champ_id"]: row
            for row in competition_maps
            if row["classification"] == "HIGH_CONFIDENCE_COMPETITION_MAP"
        }

        all_sets = {event.source_event_id: self._time_candidates(event) for event in events}
        competition_sets, competition_gate_stats = self._competition_fixture_sets(
            events, all_sets, high_maps
        )
        country_sets, country_gate_stats = self._country_fixture_sets(events, all_sets, high_maps)
        competition_results = match_with_fixture_sets(events, competition_sets)
        country_results = match_with_fixture_sets(events, country_sets)

        high_team_aliases = {
            row["beton_competitor_id"]: row
            for row in entity_report["team_aliases"]
            if row["confidence_class"] == "HIGH_CONFIDENCE_ALIAS_CANDIDATE"
        }
        combined_results, aliases_used = self._match_with_aliases(
            events, competition_sets, high_team_aliases
        )
        multiple_analysis = self._multiple_candidate_analysis(
            entity_report["event_diagnostics"], all_sets, competition_sets, high_maps
        )
        mismatch_analysis = self._mismatch_analysis(
            entity_report["event_diagnostics"], high_maps
        )
        simulations = {
            "baseline": self._simulation_summary(baseline, baseline),
            "country_gate": self._simulation_summary(country_results, baseline, **country_gate_stats),
            "competition_gate": self._simulation_summary(
                competition_results, baseline, **competition_gate_stats
            ),
            "competition_gate_team_aliases": self._simulation_summary(
                combined_results,
                baseline,
                aliases_required=len(aliases_used),
                rejected_due_to_competition_mismatch=competition_gate_stats[
                    "rejected_due_to_competition_mismatch"
                ],
            ),
        }
        conflicts = self._conflict_audit(competition_maps)
        newly_resolved = self._resolved_examples(
            events, baseline, combined_results, all_sets, competition_sets, high_maps
        )
        unresolved = self._unresolved_examples(
            events, combined_results, entity_report["event_diagnostics"], high_maps
        )
        return {
            "event_count": len(events),
            "baseline_matched": simulations["baseline"]["matched"],
            "baseline_unmatched": simulations["baseline"]["unmatched"],
            "competition_maps": competition_maps,
            "competition_map_counts": dict(sorted(Counter(
                row["classification"] for row in competition_maps
            ).items())),
            "high_maps": high_maps,
            "multiple_candidate_analysis": multiple_analysis,
            "mismatch_analysis": mismatch_analysis,
            "simulations": simulations,
            "conflicts": conflicts,
            "newly_resolved_examples": newly_resolved,
            "still_unresolved_examples": unresolved,
        }

    def _time_candidates(self, event: NormalizedEvent) -> list[FixtureCandidate]:
        if not event.kickoff:
            return []
        return [
            fixture for fixture in self.fixtures
            if fixture.kickoff.tzinfo is not None
            and abs((event.kickoff - fixture.kickoff).total_seconds())
            <= BetonFixtureMatcher.MAX_DELTA_SECONDS
        ]

    def _observations(self, baseline, entity_report):
        observations: list[CompetitionObservation] = []
        seen = set()
        for result in baseline:
            if result.classification == MatchClassification.MATCHED_HIGH_CONFIDENCE and result.fixture:
                key = (result.event.source_event_id, result.fixture.match_id)
                seen.add(key)
                observations.append(CompetitionObservation(result.event, result.fixture, "BASELINE_MATCH"))

        high_competitors = {
            row["beton_competitor_id"]
            for row in entity_report["team_aliases"]
            if row["confidence_class"] == "HIGH_CONFIDENCE_ALIAS_CANDIDATE"
        }
        for diagnostic in entity_report["event_diagnostics"]:
            for alias in diagnostic.alias_observations:
                if alias.source_competitor_id not in high_competitors:
                    continue
                fixture = self.fixture_by_match_id.get(alias.fixture_match_id)
                key = (diagnostic.event.source_event_id, alias.fixture_match_id)
                if fixture and key not in seen:
                    seen.add(key)
                    observations.append(CompetitionObservation(
                        diagnostic.event, fixture, "SAFE_TEAM_ALIAS_DIAGNOSTIC"
                    ))
        return observations

    def _aggregate_maps(self, events, observations):
        event_by_champ = defaultdict(list)
        for event in events:
            if event.source_champ_id:
                event_by_champ[event.source_champ_id].append(event)
        by_champ = defaultdict(lambda: defaultdict(list))
        for observation in observations:
            if observation.event.source_champ_id and observation.fixture.api_league_id:
                by_champ[observation.event.source_champ_id][
                    observation.fixture.api_league_id
                ].append(observation)

        rows = []
        for champ_id, champ_events in event_by_champ.items():
            targets = by_champ.get(champ_id, {})
            if not targets:
                first = champ_events[0]
                rows.append({
                    "beton_champ_id": champ_id,
                    "beton_champ_name": first.source_champ_name,
                    "beton_category_id": first.source_category_id,
                    "beton_category_name": first.source_category_name,
                    "beton_category_iso": first.source_category_iso,
                    "api_league_id": None,
                    "api_league_name": None,
                    "api_country": None,
                    "api_seasons": [],
                    "api_league_types": [],
                    "support_count": 0,
                    "contradiction_count": 0,
                    "support_ratio": 0.0,
                    "evidence_sources": [],
                    "name_similarity": 0.0,
                    "safety_issues": ["NO_EVENT_IDENTITY_EVIDENCE"],
                    "classification": "INSUFFICIENT_EVIDENCE",
                })
                continue
            total = sum(len(items) for items in targets.values())
            conflicting = len(targets) > 1
            for league_id, items in targets.items():
                first = items[0]
                contradiction_count = total - len(items)
                country_values = [
                    country_compatibility(item.event, item.fixture) for item in items
                ]
                structure_values = [
                    competition_structure_compatible(item.event, item.fixture) for item in items
                ]
                sources = Counter(item.evidence_source for item in items)
                safety_issues = []
                if conflicting:
                    safety_issues.append("MULTIPLE_API_LEAGUE_TARGETS")
                if any(value is False for value in country_values):
                    safety_issues.append("COUNTRY_CONFLICT")
                if not all(structure_values):
                    safety_issues.append("COMPETITION_STRUCTURE_CONFLICT")
                if not sources["BASELINE_MATCH"]:
                    safety_issues.append("NO_BASELINE_MATCH_SUPPORT")
                if conflicting:
                    classification = "CONFLICTING_COMPETITION_MAP"
                elif len(items) >= 2 and not safety_issues:
                    classification = "HIGH_CONFIDENCE_COMPETITION_MAP"
                else:
                    classification = "REVIEW_COMPETITION_MAP"
                rows.append({
                    "beton_champ_id": league_id and first.event.source_champ_id,
                    "beton_champ_name": first.event.source_champ_name,
                    "beton_category_id": first.event.source_category_id,
                    "beton_category_name": first.event.source_category_name,
                    "beton_category_iso": first.event.source_category_iso,
                    "api_league_id": league_id,
                    "api_league_name": first.fixture.league_name,
                    "api_country": first.fixture.country_name,
                    "api_seasons": sorted({str(item.fixture.api_season) for item in items if item.fixture.api_season is not None}),
                    "api_league_types": sorted({item.fixture.league_type for item in items if item.fixture.league_type}),
                    "support_count": len({item.event.source_event_id for item in items}),
                    "contradiction_count": contradiction_count,
                    "support_ratio": len(items) / total,
                    "evidence_sources": dict(sorted(sources.items())),
                    "name_similarity": round(competition_name_similarity(
                        first.event.source_champ_name, first.fixture.league_name
                    ), 2),
                    "safety_issues": safety_issues,
                    "classification": classification,
                })
        order = {
            "HIGH_CONFIDENCE_COMPETITION_MAP": 0,
            "REVIEW_COMPETITION_MAP": 1,
            "CONFLICTING_COMPETITION_MAP": 2,
            "INSUFFICIENT_EVIDENCE": 3,
        }
        return sorted(rows, key=lambda row: (
            order[row["classification"]], -row["support_count"], row["beton_champ_id"]
        ))

    @staticmethod
    def _competition_fixture_sets(events, all_sets, high_maps):
        result = {}
        mapped_events = rejected = removed = 0
        for event in events:
            candidates = all_sets[event.source_event_id]
            mapping = high_maps.get(event.source_champ_id)
            if mapping:
                mapped_events += 1
                gated = [
                    fixture for fixture in candidates
                    if fixture.api_league_id == mapping["api_league_id"]
                ]
                removed += len(candidates) - len(gated)
                if candidates and not gated:
                    rejected += 1
                result[event.source_event_id] = gated
            else:
                result[event.source_event_id] = candidates
        return result, {
            "mapped_events": mapped_events,
            "candidates_removed": removed,
            "rejected_due_to_competition_mismatch": rejected,
        }

    @staticmethod
    def _country_fixture_sets(events, all_sets, high_maps):
        result = {}
        gated_events = removed = rejected = 0
        for event in events:
            candidates = all_sets[event.source_event_id]
            if event.source_champ_id in high_maps:
                result[event.source_event_id] = candidates
                continue
            reliable = [
                fixture for fixture in candidates
                if country_compatibility(event, fixture) is True
            ]
            has_reliable_country = any(
                country_compatibility(event, fixture) is not None for fixture in candidates
            )
            if has_reliable_country:
                gated_events += 1
                result[event.source_event_id] = reliable
                removed += len(candidates) - len(reliable)
                if candidates and not reliable:
                    rejected += 1
            else:
                result[event.source_event_id] = candidates
        return result, {
            "mapped_events": gated_events,
            "candidates_removed": removed,
            "rejected_due_to_competition_mismatch": rejected,
        }

    def _match_with_aliases(self, events, fixture_sets, aliases):
        results = []
        aliases_by_event_candidate = {}
        for event in events:
            accepted = []
            for fixture in fixture_sets[event.source_event_id]:
                evidence = candidate_evidence(event, fixture)
                home_alias = aliases.get(event.home_source_competitor_id or "")
                away_alias = aliases.get(event.away_source_competitor_id or "")
                home_mapped = bool(
                    home_alias and home_alias["api_football_team_id"] == fixture.home_api_team_id
                )
                away_mapped = bool(
                    away_alias and away_alias["api_football_team_id"] == fixture.away_api_team_id
                )
                if not evidence.home.structure_compatible or not evidence.away.structure_compatible:
                    continue
                home_exact = home_mapped or evidence.home.punctuation_equal
                away_exact = away_mapped or evidence.away.punctuation_equal
                home_score = 100.0 if home_mapped else evidence.home.ratio
                away_score = 100.0 if away_mapped else evidence.away.ratio
                fuzzy = (
                    evidence.kickoff_delta_seconds <= BetonFixtureMatcher.FUZZY_MAX_DELTA_SECONDS
                    and min(home_score, away_score) >= BetonFixtureMatcher.FUZZY_MIN_WEAK
                    and (home_score + away_score) / 2 >= BetonFixtureMatcher.FUZZY_MIN_AVERAGE
                )
                if (home_exact and away_exact) or fuzzy:
                    accepted.append((fixture, home_alias if home_mapped else None, away_alias if away_mapped else None))
            if len(accepted) == 1:
                fixture, home_alias, away_alias = accepted[0]
                aliases_by_event_candidate[event.source_event_id] = (home_alias, away_alias)
                results.append(FixtureMatchResult(
                    event, MatchClassification.MATCHED_HIGH_CONFIDENCE, fixture, (),
                    "UNIQUE_TEAM_IDENTITY_WITH_IN_MEMORY_ALIAS",
                ))
            elif len(accepted) > 1:
                results.append(FixtureMatchResult(
                    event, MatchClassification.AMBIGUOUS, None, (),
                    "MULTIPLE_CREDIBLE_FIXTURES_WITH_IN_MEMORY_ALIAS",
                ))
            else:
                results.append(FixtureMatchResult(
                    event, MatchClassification.UNMATCHED, None, (),
                    "NO_CREDIBLE_UNIQUE_FIXTURE",
                ))
        results = _one_to_one(results)
        accepted_ids = {
            result.event.source_event_id
            for result in results
            if result.classification == MatchClassification.MATCHED_HIGH_CONFIDENCE
        }
        aliases_used = {
            alias["beton_competitor_id"]
            for event_id, alias_pair in aliases_by_event_candidate.items()
            if event_id in accepted_ids
            for alias in alias_pair if alias
        }
        return results, aliases_used

    @staticmethod
    def _simulation_summary(results, baseline, **extra):
        counts = Counter(result.classification for result in results)
        baseline_by_id = {result.event.source_event_id: result.classification for result in baseline}
        newly = sum(
            result.classification == MatchClassification.MATCHED_HIGH_CONFIDENCE
            and baseline_by_id[result.event.source_event_id] != MatchClassification.MATCHED_HIGH_CONFIDENCE
            for result in results
        )
        became_ambiguous = sum(
            result.classification == MatchClassification.AMBIGUOUS
            and baseline_by_id[result.event.source_event_id] != MatchClassification.AMBIGUOUS
            for result in results
        )
        total = len(results)
        return {
            "matched": counts[MatchClassification.MATCHED_HIGH_CONFIDENCE],
            "additional_matched": newly,
            "ambiguous": counts[MatchClassification.AMBIGUOUS],
            "became_ambiguous": became_ambiguous,
            "unmatched": counts[MatchClassification.UNMATCHED],
            "coverage_pct": 100 * counts[MatchClassification.MATCHED_HIGH_CONFIDENCE] / total if total else 0.0,
            **extra,
        }

    @staticmethod
    def _multiple_candidate_analysis(diagnostics, all_sets, competition_sets, high_maps):
        counts = Counter()
        for diagnostic in diagnostics:
            if diagnostic.bucket != "MULTIPLE_TIME_CANDIDATES":
                continue
            event_id = diagnostic.event.source_event_id
            before = len(all_sets[event_id])
            if diagnostic.event.source_champ_id not in high_maps:
                counts["no_high_confidence_competition_map"] += 1
                continue
            after = len(competition_sets[event_id])
            if after == 0:
                counts["mapped_league_no_kickoff_candidate"] += 1
            elif after == 1:
                counts["gate_reduces_to_exactly_one"] += 1
            elif after < before:
                counts["gate_reduces_but_still_multiple"] += 1
            else:
                counts["map_available_still_multiple_unchanged"] += 1
        counts["map_available_but_still_multiple_total"] = (
            counts["gate_reduces_but_still_multiple"]
            + counts["map_available_still_multiple_unchanged"]
        )
        counts["total"] = sum(
            value for key, value in counts.items()
            if key not in {"map_available_but_still_multiple_total", "total"}
        )
        return dict(sorted(counts.items()))

    @staticmethod
    def _mismatch_analysis(diagnostics, high_maps):
        counts = Counter()
        examples = defaultdict(list)
        for diagnostic in diagnostics:
            if diagnostic.bucket != "LEAGUE_OR_COUNTRY_MISMATCH":
                continue
            event = diagnostic.event
            best = diagnostic.candidates[0] if diagnostic.candidates else None
            mapping = high_maps.get(event.source_champ_id)
            if not best:
                category = "TRUE_INVENTORY_MISMATCH"
            elif not competition_structure_compatible(event, best.fixture):
                category = "WOMEN_YOUTH_RESERVE_COMPETITION_MISMATCH"
            elif _country_key(event.source_category_name) in GENERIC_CATEGORIES:
                category = "NEUTRAL_OR_INTERNATIONAL_COUNTRY_STRUCTURE"
            elif mapping and best.fixture.api_league_id == mapping["api_league_id"]:
                if min(best.home.ratio, best.away.ratio) >= 93:
                    category = "PREVIOUS_DIAGNOSTIC_FALSE_NEGATIVE"
                else:
                    category = "EQUIVALENT_COMPETITION_NAMES_DIFFER"
            elif best.context.country_compatible is False:
                category = "BETON_CATEGORY_CLASSIFICATION_DIFFERS"
            elif best.context.country_compatible is True:
                category = "API_COMPETITION_HIERARCHY_DIFFERS"
            else:
                category = "TRUE_INVENTORY_MISMATCH"
            counts[category] += 1
            if len(examples[category]) < 5:
                examples[category].append({
                    "event_id": event.source_event_id,
                    "beton_event": event.source_event_name,
                    "beton_competition": event.source_champ_name,
                    "beton_category": event.source_category_name,
                    "api_fixture": (
                        f"{best.fixture.home_name} vs. {best.fixture.away_name}" if best else None
                    ),
                    "api_league": best.fixture.league_name if best else None,
                    "api_country": best.fixture.country_name if best else None,
                })
        return {"counts": dict(sorted(counts.items())), "examples": dict(examples)}

    @staticmethod
    def _conflict_audit(maps):
        by_champ = defaultdict(list)
        for row in maps:
            if row["classification"] == "CONFLICTING_COMPETITION_MAP":
                by_champ[row["beton_champ_id"]].append(row)
        result = []
        for champ_id, rows in by_champ.items():
            countries = {row["api_country"] for row in rows if row["api_country"]}
            if len(countries) > 1:
                cause = "SAME_SOURCE_CHAMP_POINTS_ACROSS_COUNTRIES_OR_BAD_EVENT_INFERENCE"
            elif any("COMPETITION_STRUCTURE_CONFLICT" in row["safety_issues"] for row in rows):
                cause = "WOMEN_YOUTH_RESERVE_OR_CUP_LEAGUE_STRUCTURE"
            elif len({row["api_league_id"] for row in rows}) > 1:
                cause = "API_TAXONOMY_SPLIT_OR_BAD_EVENT_INFERENCE"
            else:
                cause = "INSUFFICIENT_TO_DISAMBIGUATE"
            result.append({
                "beton_champ_id": champ_id,
                "beton_champ_name": rows[0]["beton_champ_name"],
                "cause": cause,
                "targets": [
                    {
                        "api_league_id": row["api_league_id"],
                        "api_league_name": row["api_league_name"],
                        "api_country": row["api_country"],
                        "support": row["support_count"],
                        "evidence_sources": row["evidence_sources"],
                    }
                    for row in rows
                ],
            })
        return sorted(result, key=lambda row: row["beton_champ_id"])

    @staticmethod
    def _resolved_examples(events, baseline, combined, all_sets, competition_sets, high_maps):
        baseline_by_id = {row.event.source_event_id: row for row in baseline}
        examples = []
        for result in combined:
            if (
                result.classification != MatchClassification.MATCHED_HIGH_CONFIDENCE
                or baseline_by_id[result.event.source_event_id].classification
                == MatchClassification.MATCHED_HIGH_CONFIDENCE
            ):
                continue
            mapping = high_maps.get(result.event.source_champ_id)
            evidence = candidate_evidence(result.event, result.fixture)
            examples.append({
                "event_id": result.event.source_event_id,
                "beton_event": result.event.source_event_name,
                "beton_champ_id": result.event.source_champ_id,
                "beton_competition": result.event.source_champ_name,
                "competition_map": (
                    f"{mapping['api_league_id']}:{mapping['api_league_name']}" if mapping else None
                ),
                "kickoff_candidates_before": len(all_sets[result.event.source_event_id]),
                "kickoff_candidates_after": len(competition_sets[result.event.source_event_id]),
                "api_fixture": f"{result.fixture.home_name} vs. {result.fixture.away_name}",
                "kickoff_delta_seconds": evidence.kickoff_delta_seconds,
                "home_ratio": round(evidence.home.ratio, 2),
                "away_ratio": round(evidence.away.ratio, 2),
                "result": "MATCHED_HIGH_CONFIDENCE_IN_MEMORY_SIMULATION",
            })
        return examples

    @staticmethod
    def _unresolved_examples(events, combined, diagnostics, high_maps):
        diagnostic_by_id = {row.event.source_event_id: row for row in diagnostics}
        examples = []
        for result in combined:
            if result.classification != MatchClassification.UNMATCHED:
                continue
            diagnostic = diagnostic_by_id.get(result.event.source_event_id)
            examples.append({
                "event_id": result.event.source_event_id,
                "beton_event": result.event.source_event_name,
                "beton_competition": result.event.source_champ_name,
                "has_high_competition_map": result.event.source_champ_id in high_maps,
                "reason_bucket": diagnostic.bucket if diagnostic else "UNKNOWN",
            })
            if len(examples) == 20:
                break
        return examples
