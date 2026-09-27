"""Offline team entity-resolution simulations for BETON/Altenar.

This module is deliberately separate from :mod:`matcher`: it measures safe,
explainable canonicalisation without changing production acceptance rules or
persisting inferred identities.
"""

from __future__ import annotations

import re
import unicodedata

from collections import Counter, defaultdict
from dataclasses import dataclass
from enum import StrEnum

from rapidfuzz import fuzz

from .competition_resolution import (
    CompetitionResolutionAuditor,
    _one_to_one,
    country_compatibility,
    normalize_competition_name,
)
from .entity_resolution import EntityResolutionAuditor, candidate_evidence
from .matcher import (
    BetonFixtureMatcher,
    FixtureCandidate,
    FixtureMatchResult,
    MatchClassification,
    normalize_team_name,
)
from .types import NormalizedEvent


CLUB_DESIGNATORS = {
    "ac", "ad", "afc", "aps", "as", "cd", "cf", "fc", "fk", "nk",
    "pfc", "pfk", "rcd", "sc", "se", "sk", "sv", "tsv", "vfb", "vfl", "vv",
}
WOMEN_TOKENS = {
    "f", "fem", "femenino", "feminino", "femmes", "ladies", "w", "wfc",
    "woman", "women",
}
RESERVE_TOKENS = {"res", "reserve", "reserves"}


class StructuralTag(StrEnum):
    MEN_SENIOR = "MEN_SENIOR"
    WOMEN = "WOMEN"
    YOUTH_UNSPECIFIED = "YOUTH_UNSPECIFIED"
    RESERVE = "RESERVE"
    B_TEAM = "B_TEAM"
    SECOND_TEAM = "SECOND_TEAM"
    ACADEMY = "ACADEMY"
    AMATEUR = "AMATEUR"
    UNKNOWN = "UNKNOWN"


@dataclass(frozen=True)
class TeamNameRepresentation:
    raw: str
    casefolded: str
    unicode_normalized: str
    diacritic_insensitive: str
    punctuation_normalized: str
    whitespace_normalized: str
    lexical_tokens: tuple[str, ...]
    designator_normalized: str
    structural_tags: frozenset[str]


@dataclass(frozen=True)
class TeamComparison:
    source: TeamNameRepresentation
    candidate: TeamNameRepresentation
    raw_exact: bool
    casefold_exact: bool
    unicode_exact: bool
    diacritic_insensitive_exact: bool
    designator_normalized_exact: bool
    token_set_equal: bool
    token_overlap: float
    ordered_token_similarity: float
    edit_similarity: float
    abbreviation_relationship: bool
    structural_compatible: bool
    safe_rule: str | None


def _without_diacritics(value: str) -> str:
    return "".join(
        character for character in unicodedata.normalize("NFKD", value)
        if not unicodedata.combining(character)
    )


def _structural_and_lexical(tokens: list[str]) -> tuple[frozenset[str], list[str]]:
    tags: set[str] = set()
    lexical: list[str] = []
    index = 0
    while index < len(tokens):
        token = tokens[index]
        youth = re.fullmatch(r"u(17|18|19|20|21|23)", token)
        if youth:
            tags.add(f"YOUTH_U{youth.group(1)}")
        elif token == "under" and index + 1 < len(tokens) and tokens[index + 1] in {
            "17", "18", "19", "20", "21", "23",
        }:
            tags.add(f"YOUTH_U{tokens[index + 1]}")
            index += 1
        elif token == "youth":
            tags.add(StructuralTag.YOUTH_UNSPECIFIED)
        elif token in WOMEN_TOKENS:
            tags.add(StructuralTag.WOMEN)
        elif token in RESERVE_TOKENS:
            tags.add(StructuralTag.RESERVE)
        elif token == "academy":
            tags.add(StructuralTag.ACADEMY)
        elif token in {"amateur", "amateurs"}:
            tags.add(StructuralTag.AMATEUR)
        elif token == "ii" and index == len(tokens) - 1 and lexical:
            tags.add(StructuralTag.SECOND_TEAM)
        elif token == "b" and index == len(tokens) - 1 and lexical:
            tags.add(StructuralTag.B_TEAM)
        else:
            lexical.append(token)
        index += 1
    if not tags:
        tags.add(StructuralTag.MEN_SENIOR if lexical else StructuralTag.UNKNOWN)
    return frozenset(str(tag) for tag in tags), lexical


def represent_team_name(value: str | None) -> TeamNameRepresentation:
    raw = value or ""
    case = raw.casefold()
    unicode_value = unicodedata.normalize("NFKC", raw).casefold()
    semantic_value = unicode_value.replace("women's", "women").replace("womens", "women")
    semantic_value = re.sub(r"\bu[\s-]?(17|18|19|20|21|23)\b", r"u\1", semantic_value)
    punctuation = normalize_team_name(semantic_value)
    whitespace = " ".join(unicode_value.split())
    tags, lexical = _structural_and_lexical(punctuation.split())
    designators = list(lexical)
    while designators and designators[0] in CLUB_DESIGNATORS:
        designators.pop(0)
    while designators and designators[-1] in CLUB_DESIGNATORS:
        designators.pop()
    designator_value = " ".join(designators)
    return TeamNameRepresentation(
        raw=raw,
        casefolded=case,
        unicode_normalized=unicode_value,
        diacritic_insensitive=_without_diacritics(punctuation),
        punctuation_normalized=punctuation,
        whitespace_normalized=whitespace,
        lexical_tokens=tuple(lexical),
        designator_normalized=designator_value,
        structural_tags=tags,
    )


def _abbreviation_relationship(left: tuple[str, ...], right: tuple[str, ...]) -> bool:
    def acronym(tokens: tuple[str, ...]) -> str:
        return "".join(token[0] for token in tokens if token)

    if len(left) == 1 and 2 <= len(left[0]) <= 5 and len(right) >= 2:
        return left[0] == acronym(right)
    if len(right) == 1 and 2 <= len(right[0]) <= 5 and len(left) >= 2:
        return right[0] == acronym(left)
    return False


def _structural_compatible(left: frozenset[str], right: frozenset[str]) -> bool:
    reserve_family = {
        StructuralTag.RESERVE, StructuralTag.B_TEAM, StructuralTag.SECOND_TEAM,
    }

    def signature(tags):
        women = StructuralTag.WOMEN in tags
        youth = frozenset(tag for tag in tags if str(tag).startswith("YOUTH_"))
        reserve = bool(tags & reserve_family)
        academy = StructuralTag.ACADEMY in tags
        amateur = StructuralTag.AMATEUR in tags
        unknown = StructuralTag.UNKNOWN in tags
        return women, youth, reserve, academy, amateur, unknown

    return signature(left) == signature(right)


def compare_team_names(source: str | None, candidate: str | None) -> TeamComparison:
    left, right = represent_team_name(source), represent_team_name(candidate)
    left_set, right_set = set(left.lexical_tokens), set(right.lexical_tokens)
    union = left_set | right_set
    compatible = _structural_compatible(left.structural_tags, right.structural_tags)
    diacritic_exact = (
        bool(left.designator_normalized)
        and _without_diacritics(left.designator_normalized)
        == _without_diacritics(right.designator_normalized)
    )
    designator_exact = (
        bool(left.designator_normalized)
        and left.designator_normalized == right.designator_normalized
    )
    rule = None
    if compatible:
        structural = left.structural_tags
        if designator_exact and left.punctuation_normalized != right.punctuation_normalized:
            if StructuralTag.WOMEN in structural:
                rule = "WOMEN_LABEL_EQUIVALENCE"
            elif any(str(tag).startswith("YOUTH_") for tag in structural):
                rule = "YOUTH_LABEL_EQUIVALENCE"
            elif (left.structural_tags | right.structural_tags) & {
                StructuralTag.RESERVE, StructuralTag.B_TEAM, StructuralTag.SECOND_TEAM,
            }:
                rule = "RESERVE_LABEL_EQUIVALENCE"
            else:
                rule = "CLUB_DESIGNATOR_VARIANT"
        elif diacritic_exact and left.designator_normalized != right.designator_normalized:
            rule = "DIACRITIC_ONLY"
    return TeamComparison(
        source=left,
        candidate=right,
        raw_exact=left.raw == right.raw,
        casefold_exact=left.casefolded == right.casefolded,
        unicode_exact=left.unicode_normalized == right.unicode_normalized,
        diacritic_insensitive_exact=diacritic_exact,
        designator_normalized_exact=designator_exact,
        token_set_equal=bool(left_set) and left_set == right_set,
        token_overlap=len(left_set & right_set) / len(union) if union else 0.0,
        ordered_token_similarity=fuzz.ratio(" ".join(left.lexical_tokens), " ".join(right.lexical_tokens)),
        edit_similarity=fuzz.ratio(left.punctuation_normalized, right.punctuation_normalized),
        abbreviation_relationship=_abbreviation_relationship(left.lexical_tokens, right.lexical_tokens),
        structural_compatible=compatible,
        safe_rule=rule,
    )


def _side_accepted(
    comparison: TeamComparison,
    opponent: TeamComparison,
    competition_gated: bool,
) -> tuple[bool, str | None]:
    if not comparison.structural_compatible:
        return False, None
    if comparison.source.punctuation_normalized == comparison.candidate.punctuation_normalized:
        return True, "EXACT_NAME"
    if comparison.safe_rule:
        reserve_labels_differ = (
            comparison.safe_rule == "RESERVE_LABEL_EQUIVALENCE"
            and comparison.source.structural_tags != comparison.candidate.structural_tags
        )
        if reserve_labels_differ and not competition_gated:
            return False, None
        return True, comparison.safe_rule
    if (
        comparison.abbreviation_relationship
        and competition_gated
        and opponent.source.punctuation_normalized == opponent.candidate.punctuation_normalized
    ):
        return True, "ABBREVIATION_WITH_CONTEXT"
    return False, None


def _event_primary_rule(rules: tuple[str, str], gate_assisted: bool = False) -> str:
    priority = (
        "DIACRITIC_ONLY", "CLUB_DESIGNATOR_VARIANT", "PREFIX_SUFFIX_VARIANT",
        "WOMEN_LABEL_EQUIVALENCE", "YOUTH_LABEL_EQUIVALENCE",
        "RESERVE_LABEL_EQUIVALENCE", "ABBREVIATION_WITH_CONTEXT",
    )
    for rule in priority:
        if rule in rules:
            return rule
    if gate_assisted:
        return "COMPETITION_GATE_ASSISTED"
    if "EXACT_NAME" in rules:
        return "OPPONENT_ASSISTED"
    return "OTHER_SAFE_RULE"


def _competition_family_key(value: str | None) -> str:
    """Collapse only explicit API group/subdivision suffixes for filter use."""
    normalized = normalize_competition_name(value)
    normalized = re.sub(r"\s+(?:group|girone)\s+[a-z0-9]+$", "", normalized)
    normalized = re.sub(r"\s+(?:north|south|east|west|northeast|northwest|southeast|southwest)$", "", normalized)
    return normalized.strip()


class TeamEntityResolutionAuditor:
    """Run high-precision, in-memory team canonicalisation simulations."""

    def __init__(self, fixtures: list[FixtureCandidate]):
        self.fixtures = fixtures
        self.competition_auditor = CompetitionResolutionAuditor(fixtures)

    def audit(
        self,
        events: list[NormalizedEvent],
        baseline: list[FixtureMatchResult] | None = None,
        entity_report: dict | None = None,
        competition_report: dict | None = None,
    ) -> dict:
        baseline = baseline or BetonFixtureMatcher().match_all(events, self.fixtures)
        entity_report = entity_report or EntityResolutionAuditor(self.fixtures).audit(events, baseline)
        competition_report = competition_report or self.competition_auditor.audit(
            events, baseline, entity_report
        )
        all_sets = {
            event.source_event_id: self.competition_auditor._time_candidates(event)
            for event in events
        }
        high_sets, _stats = self.competition_auditor._competition_fixture_sets(
            events, all_sets, competition_report["high_maps"]
        )
        family_maps = self._competition_families(competition_report["competition_maps"])
        family_sets = self._family_fixture_sets(events, high_sets, family_maps)

        lexical_results, lexical_details, lexical_safety = self._match_safe_rules(
            events, all_sets, baseline, gated_champs=set()
        )
        high_results, high_details, high_safety = self._match_safe_rules(
            events, high_sets, baseline,
            gated_champs=set(competition_report["high_maps"]),
        )
        family_results, family_details, family_safety = self._match_safe_rules(
            events, family_sets, baseline,
            gated_champs=set(competition_report["high_maps"]) | set(family_maps),
        )
        aliases = {
            row["beton_competitor_id"]: row
            for row in entity_report["team_aliases"]
            if row["confidence_class"] == "HIGH_CONFIDENCE_ALIAS_CANDIDATE"
        }
        alias_results, alias_details, alias_safety = self._match_safe_rules(
            events, family_sets, baseline,
            gated_champs=set(competition_report["high_maps"]) | set(family_maps),
            aliases=aliases,
        )
        aliases_used = {
            competitor_id
            for detail in alias_details.values()
            for competitor_id in detail.get("aliases_used", ())
        }
        simulations = {
            "baseline": self.competition_auditor._simulation_summary(baseline, baseline),
            "safe_lexical": self.competition_auditor._simulation_summary(lexical_results, baseline),
            "competition_safe": self.competition_auditor._simulation_summary(high_results, baseline),
            "family_safe": self.competition_auditor._simulation_summary(family_results, baseline),
            "family_safe_aliases": self.competition_auditor._simulation_summary(
                alias_results, baseline, aliases_required=len(aliases_used)
            ),
        }
        alias_review = self._classify_existing_aliases(
            entity_report["team_aliases"], entity_report["event_diagnostics"]
        )
        family_by_id = {result.event.source_event_id: result for result in family_results}
        lexical_by_id = {result.event.source_event_id: result for result in lexical_results}
        baseline_by_id = {result.event.source_event_id: result for result in baseline}
        contributions = Counter()
        for event_id, detail in family_details.items():
            if (
                baseline_by_id[event_id].classification == MatchClassification.MATCHED_HIGH_CONFIDENCE
                or family_by_id[event_id].classification != MatchClassification.MATCHED_HIGH_CONFIDENCE
            ):
                continue
            primary = (
                "COMPETITION_GATE_ASSISTED"
                if lexical_by_id[event_id].classification != MatchClassification.MATCHED_HIGH_CONFIDENCE
                else detail["primary_rule"]
            )
            detail["primary_rule"] = primary
            contributions[primary] += 1
        segment_coverage = self._segment_coverage(events, baseline, family_results)
        newly = self._newly_resolved_examples(
            events, baseline_by_id, family_by_id, family_details, all_sets, family_sets
        )
        rejected = self._rejected_examples(events, family_by_id, family_safety, family_sets)
        unresolved = Counter(
            diagnostic.bucket
            for diagnostic in entity_report["event_diagnostics"]
            if family_by_id[diagnostic.event.source_event_id].classification
            != MatchClassification.MATCHED_HIGH_CONFIDENCE
        )
        structural = Counter()
        for counter in (lexical_safety, high_safety, family_safety):
            structural.update(counter)
        return {
            "event_count": len(events),
            "baseline_matched": simulations["baseline"]["matched"],
            "baseline_unmatched": simulations["baseline"]["unmatched"],
            "simulations": simulations,
            "competition_families": family_maps,
            "rule_contribution": dict(sorted(contributions.items())),
            "structural_safety": dict(sorted(family_safety.items())),
            "alias_review": alias_review,
            "true_alias_candidates": [
                row for row in alias_review["rows"]
                if row["classification"] == "PROPOSED_SOURCE_TEAM_ALIAS"
            ],
            "segment_coverage": segment_coverage,
            "newly_resolved_examples": newly,
            "rejected_lookalike_examples": rejected,
            "remaining_unmatched_reasons": dict(sorted(unresolved.items())),
            # Audit-only details consumed by the reverse target-universe audit.
            # They are immutable in-memory objects and are never persisted.
            "mode_results": {
                "baseline": baseline,
                "safe_resolution": family_results,
                "safe_resolution_plus_aliases": alias_results,
            },
            "mode_details": {
                "safe_resolution": family_details,
                "safe_resolution_plus_aliases": alias_details,
            },
            "family_candidate_reduction": sum(
                len(high_sets[event.source_event_id]) - len(family_sets[event.source_event_id])
                for event in events
            ),
            "pre_family_results": lexical_results,
        }

    @staticmethod
    def _competition_families(rows: list[dict]) -> dict[str, dict]:
        grouped = defaultdict(list)
        for row in rows:
            if row["classification"] == "CONFLICTING_COMPETITION_MAP":
                grouped[row["beton_champ_id"]].append(row)
        result = {}
        for champ_id, targets in grouped.items():
            league_ids = {row["api_league_id"] for row in targets if row["api_league_id"]}
            unsafe = {
                issue for row in targets for issue in row["safety_issues"]
                if issue not in {
                    "MULTIPLE_API_LEAGUE_TARGETS", "NO_BASELINE_MATCH_SUPPORT",
                }
            }
            countries = {row["api_country"] for row in targets if row["api_country"]}
            if len(league_ids) >= 2 and len(countries) <= 1 and not unsafe:
                result[champ_id] = {
                    "classification": "ONE_TO_MANY_COMPETITION_FAMILY",
                    "api_league_ids": frozenset(league_ids),
                    "api_country": next(iter(countries), None),
                    "family_keys": frozenset(
                        _competition_family_key(row["api_league_name"])
                        for row in targets if row["api_league_name"]
                    ),
                    "beton_champ_name": targets[0]["beton_champ_name"],
                    "support_count": sum(row["support_count"] for row in targets),
                }
        return result

    @staticmethod
    def _family_fixture_sets(events, high_sets, family_maps):
        result = {}
        for event in events:
            candidates = high_sets[event.source_event_id]
            family = family_maps.get(event.source_champ_id)
            result[event.source_event_id] = (
                [
                    fixture for fixture in candidates
                    if fixture.api_league_id in family["api_league_ids"]
                    or (
                        country_compatibility(event, fixture) is not False
                        and _competition_family_key(fixture.league_name) in family["family_keys"]
                    )
                ]
                if family else candidates
            )
        return result

    def _match_safe_rules(self, events, fixture_sets, baseline, gated_champs, aliases=None):
        aliases = aliases or {}
        baseline_by_id = {row.event.source_event_id: row for row in baseline}
        results = []
        details = {}
        safety = Counter()
        for event in events:
            existing = baseline_by_id[event.source_event_id]
            if existing.classification == MatchClassification.MATCHED_HIGH_CONFIDENCE:
                results.append(existing)
                continue
            accepted = []
            for fixture in fixture_sets[event.source_event_id]:
                home = compare_team_names(event.home_name, fixture.home_name)
                away = compare_team_names(event.away_name, fixture.away_name)
                if not home.structural_compatible or not away.structural_compatible:
                    if not home.structural_compatible:
                        self._count_structural_rejection(safety, home, away)
                    if not away.structural_compatible:
                        self._count_structural_rejection(safety, away, home)
                    continue
                gated = bool(event.source_champ_id in gated_champs)
                home_ok, home_rule = _side_accepted(home, away, gated)
                away_ok, away_rule = _side_accepted(away, home, gated)
                home_alias = aliases.get(event.home_source_competitor_id or "")
                away_alias = aliases.get(event.away_source_competitor_id or "")
                home_alias_ok = bool(
                    home_alias and home_alias["api_football_team_id"] == fixture.home_api_team_id
                )
                away_alias_ok = bool(
                    away_alias and away_alias["api_football_team_id"] == fixture.away_api_team_id
                )
                if home_alias_ok and not home_ok:
                    home_ok, home_rule = True, "SOURCE_SPECIFIC_ALIAS"
                else:
                    home_alias = None
                if away_alias_ok and not away_ok:
                    away_ok, away_rule = True, "SOURCE_SPECIFIC_ALIAS"
                else:
                    away_alias = None
                if home_ok and away_ok:
                    accepted.append((
                        fixture, home, away, home_rule, away_rule,
                        home_alias if home_alias_ok else None,
                        away_alias if away_alias_ok else None,
                    ))
            if len(accepted) == 1:
                fixture, home, away, home_rule, away_rule, home_alias, away_alias = accepted[0]
                rules = (home_rule or "OTHER_SAFE_RULE", away_rule or "OTHER_SAFE_RULE")
                details[event.source_event_id] = {
                    "primary_rule": _event_primary_rule(rules),
                    "side_rules": rules,
                    "fixture": fixture,
                    "home": home,
                    "away": away,
                    "aliases_used": tuple(
                        alias["beton_competitor_id"]
                        for alias in (home_alias, away_alias) if alias
                    ),
                }
                results.append(FixtureMatchResult(
                    event, MatchClassification.MATCHED_HIGH_CONFIDENCE, fixture, (),
                    f"AUDIT_SAFE_RULE:{details[event.source_event_id]['primary_rule']}",
                ))
            elif len(accepted) > 1:
                results.append(FixtureMatchResult(
                    event, MatchClassification.AMBIGUOUS, None, (),
                    "MULTIPLE_SAFE_RULE_FIXTURES",
                ))
            else:
                results.append(FixtureMatchResult(
                    event, MatchClassification.UNMATCHED, None, (),
                    "NO_SAFE_RULE_FIXTURE",
                ))
        return _one_to_one(results), details, safety

    @staticmethod
    def _count_structural_rejection(counter, comparison, opponent):
        # Count structural safety interventions only for lexical lookalikes or
        # candidates with an independently exact opponent, not every fixture
        # sharing the broad kickoff window.
        lexical_similarity = fuzz.ratio(
            comparison.source.designator_normalized,
            comparison.candidate.designator_normalized,
        )
        opponent_exact = (
            opponent.source.punctuation_normalized
            == opponent.candidate.punctuation_normalized
        )
        if lexical_similarity < 85 and not opponent_exact:
            return
        tags = comparison.source.structural_tags | comparison.candidate.structural_tags
        if StructuralTag.WOMEN in tags:
            counter["women_rejected"] += 1
        elif any(str(tag).startswith("YOUTH_") for tag in tags):
            counter["youth_rejected"] += 1
        elif tags & {StructuralTag.RESERVE, StructuralTag.B_TEAM, StructuralTag.SECOND_TEAM}:
            counter["reserve_rejected"] += 1
        else:
            counter["other_structure_rejected"] += 1

    @staticmethod
    def _classify_existing_aliases(team_aliases, diagnostics=()):
        diagnostics_by_event = {
            row.event.source_event_id: row for row in diagnostics
        }
        rows = []
        counts = Counter()
        for alias in team_aliases:
            if alias["confidence_class"] != "HIGH_CONFIDENCE_ALIAS_CANDIDATE":
                continue
            comparison = compare_team_names(alias["beton_name"], alias["api_football_name"])
            if comparison.safe_rule:
                classification = "GENERIC_RULE_RESOLVABLE"
                reason = comparison.safe_rule
            elif comparison.structural_compatible:
                classification = "PROPOSED_SOURCE_TEAM_ALIAS"
                reason = "LEXICAL_IDENTITY_NOT_DERIVABLE_BY_SAFE_GENERIC_RULE"
            else:
                classification = "UNCERTAIN"
                reason = "STRUCTURAL_IDENTITY_DISAGREES"
            counts[classification] += 1
            evidence = []
            for event_id in alias.get("event_ids", []):
                diagnostic = diagnostics_by_event.get(event_id)
                if not diagnostic:
                    continue
                for observation in diagnostic.alias_observations:
                    if observation.source_competitor_id != alias["beton_competitor_id"]:
                        continue
                    candidate = next(
                        (
                            row for row in diagnostic.candidates
                            if row.fixture.match_id == observation.fixture_match_id
                        ),
                        None,
                    )
                    if not candidate:
                        continue
                    opponent = candidate.away if observation.side == "home" else candidate.home
                    evidence.append({
                        "event_id": event_id,
                        "beton_event": diagnostic.event.source_event_name,
                        "api_fixture": f"{candidate.fixture.home_name} vs. {candidate.fixture.away_name}",
                        "kickoff_delta_seconds": candidate.kickoff_delta_seconds,
                        "competition": {
                            "beton_champ_id": diagnostic.event.source_champ_id,
                            "beton_champ_name": diagnostic.event.source_champ_name,
                            "api_league_id": candidate.fixture.api_league_id,
                            "api_league_name": candidate.fixture.league_name,
                            "league_compatible": candidate.context.league_compatible,
                            "country_compatible": candidate.context.country_compatible,
                        },
                        "opponent": {
                            "punctuation_exact": opponent.punctuation_equal,
                            "current_matcher_strong": opponent.current_matcher_strong,
                            "similarity": round(opponent.similarity, 2),
                        },
                    })
            rows.append({
                **alias,
                "classification": classification,
                "reason": reason,
                "event_evidence": evidence,
            })
        return {"counts": dict(sorted(counts.items())), "rows": rows}

    @staticmethod
    def _segment(event: NormalizedEvent) -> str:
        tags = frozenset().union(*(
            represent_team_name(name).structural_tags
            for name in (event.home_name, event.away_name) if name
        ))
        champ = normalize_team_name(event.source_champ_name)
        category = normalize_team_name(event.source_category_name)
        if StructuralTag.WOMEN in tags or any(
            token in champ.split() for token in ("women", "ladies", "fem", "femenino", "feminino")
        ):
            return "women"
        if any(str(tag).startswith("YOUTH_") for tag in tags) or re.search(r"\bu\d{2}\b", champ):
            return "youth"
        if tags & {StructuralTag.RESERVE, StructuralTag.B_TEAM, StructuralTag.SECOND_TEAM}:
            return "reserve_b_teams"
        if StructuralTag.AMATEUR in tags or "amateur" in category:
            return "amateur"
        if category in {"world", "europe", "asia", "africa", "south america", "north america"}:
            return "international"
        if any(value in champ for value in (
            "premier league", "serie a", "laliga", "bundesliga", "ligue 1", "eredivisie",
        )):
            return "top_domestic_leagues"
        if any(value in champ for value in (
            "division", "liga", "league", "serie", "ligue", "championship",
        )):
            return "lower_domestic_leagues"
        return "other"

    def _segment_coverage(self, events, baseline, final):
        baseline_by_id = {row.event.source_event_id: row.classification for row in baseline}
        final_by_id = {row.event.source_event_id: row.classification for row in final}
        counts = defaultdict(Counter)
        for event in events:
            segment = self._segment(event)
            counts[segment]["events"] += 1
            counts[segment]["baseline_matched"] += (
                baseline_by_id[event.source_event_id] == MatchClassification.MATCHED_HIGH_CONFIDENCE
            )
            counts[segment]["family_safe_matched"] += (
                final_by_id[event.source_event_id] == MatchClassification.MATCHED_HIGH_CONFIDENCE
            )
        return {
            segment: {
                **values,
                "baseline_coverage_pct": round(100 * values["baseline_matched"] / values["events"], 2),
                "family_safe_coverage_pct": round(100 * values["family_safe_matched"] / values["events"], 2),
            }
            for segment, values in sorted(counts.items())
        }

    @staticmethod
    def _newly_resolved_examples(events, baseline, final, details, all_sets, family_sets):
        examples = []
        for event in events:
            event_id = event.source_event_id
            result = final[event_id]
            if (
                baseline[event_id].classification == MatchClassification.MATCHED_HIGH_CONFIDENCE
                or result.classification != MatchClassification.MATCHED_HIGH_CONFIDENCE
            ):
                continue
            detail = details[event_id]
            examples.append({
                "event_id": event_id,
                "beton_event": event.source_event_name,
                "api_fixture": f"{result.fixture.home_name} vs. {result.fixture.away_name}",
                "primary_rule": detail["primary_rule"],
                "side_rules": detail["side_rules"],
                "kickoff_candidates_before": len(all_sets[event_id]),
                "kickoff_candidates_after": len(family_sets[event_id]),
                "competition": event.source_champ_name,
            })
        return examples

    @staticmethod
    def _rejected_examples(events, final, safety, fixture_sets):
        examples = []
        for event in events:
            if final[event.source_event_id].classification == MatchClassification.MATCHED_HIGH_CONFIDENCE:
                continue
            for fixture in fixture_sets[event.source_event_id]:
                home = compare_team_names(event.home_name, fixture.home_name)
                away = compare_team_names(event.away_name, fixture.away_name)
                lookalike = (
                    fuzz.ratio(home.source.designator_normalized, home.candidate.designator_normalized) >= 85
                    or fuzz.ratio(away.source.designator_normalized, away.candidate.designator_normalized) >= 85
                )
                if (not home.structural_compatible or not away.structural_compatible) and lookalike:
                    examples.append({
                        "event_id": event.source_event_id,
                        "beton_event": event.source_event_name,
                        "api_fixture": f"{fixture.home_name} vs. {fixture.away_name}",
                        "home_structures": [sorted(home.source.structural_tags), sorted(home.candidate.structural_tags)],
                        "away_structures": [sorted(away.source.structural_tags), sorted(away.candidate.structural_tags)],
                        "reason": "STRUCTURAL_MISMATCH_OVERRIDES_LEXICAL_SIMILARITY",
                    })
                    break
            if len(examples) >= 100:
                break
        return examples
