"""Pure safety validation for shadow identity-rule observations."""

from __future__ import annotations

import re
import unicodedata
from collections import defaultdict
from dataclasses import dataclass
from enum import StrEnum
from typing import Any, Iterable


class RuleClassification(StrEnum):
    RULE_GENERIC_CANDIDATE = "RULE_GENERIC_CANDIDATE"
    # Kept as a readable alias for callers which predate the public label.
    GENERIC_CANDIDATE = RULE_GENERIC_CANDIDATE
    ENTITY_MAPPING_CANDIDATE = "ENTITY_MAPPING_CANDIDATE"
    NEEDS_MORE_EVIDENCE = "NEEDS_MORE_EVIDENCE"
    COLLISION_RISK = "COLLISION_RISK"
    SEMANTICALLY_UNSAFE = "SEMANTICALLY_UNSAFE"
    CONFLICTING = "CONFLICTING"


class EntityEvidenceStatus(StrEnum):
    SINGLE_OBSERVATION = "SINGLE_OBSERVATION"
    REPEATED_CONSISTENT = "REPEATED_CONSISTENT"
    MULTI_SOURCE_CONFIRMED = "MULTI_SOURCE_CONFIRMED"
    CONFLICTING = "CONFLICTING"


class PromotionReadiness(StrEnum):
    NOT_READY = "NOT_READY"
    NEEDS_PROSPECTIVE_REPETITION = "NEEDS_PROSPECTIVE_REPETITION"
    READY_FOR_MANUAL_REVIEW = "READY_FOR_MANUAL_REVIEW"


@dataclass(frozen=True)
class NameRecord:
    name: str
    entity_key: str
    source: str
    country: str | None = None
    competition: str | None = None
    observed_date: str | None = None
    fixture_id: str | int | None = None


@dataclass(frozen=True)
class RuleValidationResult:
    family: str
    transformation: str
    classification: RuleClassification
    observations: int
    distinct_fixtures: int
    distinct_dates: int
    semantic_conflicts: int
    collision_scan: dict[str, Any]
    entity_evidence: tuple[dict[str, Any], ...]
    prospective_observations: int
    distinct_prospective_dates: int
    legacy_observations: int
    conflicts: int
    promotion_readiness: PromotionReadiness


_LEADING_DESIGNATORS = frozenset({"afc", "asd", "cdm", "cf", "club", "fc", "sc"})
_CLUB_SUFFIXES = frozenset({"afc", "cf", "club", "fc", "sc"})
_COUNTRY_SUFFIXES = frozenset({"ksa", "pr", "uae", "uk", "usa"})
_YOUTH_PATTERN = re.compile(r"\bu(?:nder)?[\s-]?(17|18|19|21|23)\b", re.IGNORECASE)
_WOMEN_MARKERS = frozenset({"f", "female", "femenino", "feminino", "ladies", "w", "woman", "women"})
_RESERVE_MARKERS = frozenset({"b", "res", "reserve", "reserves", "second"})
_ENTITY_ONLY_FAMILIES = frozenset({
    "ABBREVIATION_EXPANSION",
    "INITIAL_EXPANSION",
    "YOUTH_LABEL_VARIANT",
    "RESERVE_LABEL_VARIANT",
})
_GENERIC_FAMILIES = frozenset({
    "LEADING_DESIGNATOR_VARIANT",
    "COUNTRY_SUFFIX_VARIANT",
    "CLUB_SUFFIX_VARIANT",
    "DIACRITIC_VARIANT",
})


def _normalize(value: str | None, *, strip_diacritics: bool = True) -> str:
    form = "NFKD" if strip_diacritics else "NFC"
    text = unicodedata.normalize(form, value or "")
    if strip_diacritics:
        text = "".join(char for char in text if not unicodedata.combining(char))
    return " ".join(re.findall(r"[^\W_]+", text.casefold(), flags=re.UNICODE))


def _tokens(value: str | None) -> tuple[str, ...]:
    return tuple(_normalize(value).split())


def _leading_variant(api_name: str, source_name: str) -> str | None:
    left, right = _tokens(api_name), _tokens(source_name)
    for shorter, longer in ((left, right), (right, left)):
        if len(longer) == len(shorter) + 1 and longer[1:] == shorter:
            token = longer[0]
            if token == "al" or token in _LEADING_DESIGNATORS:
                return token
    return None


def _club_suffix_variant(api_name: str, source_name: str) -> str | None:
    left, right = _tokens(api_name), _tokens(source_name)
    for shorter, longer in ((left, right), (right, left)):
        if len(longer) == len(shorter) + 1 and longer[:-1] == shorter:
            return longer[-1] if longer[-1] in _CLUB_SUFFIXES else None
    return None


def proposal_family(observation: dict[str, Any]) -> tuple[str, str]:
    raw = str(observation.get("rule") or "")
    api_name = str(observation.get("api_name") or "")
    source_name = str(observation.get("source_name") or "")
    if raw in {"CLUB_PREFIX_VARIANT", "LEADING_DESIGNATOR_VARIANT"}:
        token = _leading_variant(api_name, source_name)
        if token:
            return "LEADING_DESIGNATOR_VARIANT", token
        suffix = _club_suffix_variant(api_name, source_name)
        if suffix:
            return "CLUB_SUFFIX_VARIANT", suffix
        return "LEADING_DESIGNATOR_VARIANT", "unknown"
    if raw == "COUNTRY_SUFFIX_VARIANT":
        left, right = _tokens(api_name), _tokens(source_name)
        extra = next((longer[-1] for shorter, longer in ((left, right), (right, left))
                      if len(longer) == len(shorter) + 1 and longer[:-1] == shorter), "unknown")
        return raw, extra
    if raw in {
        "ABBREVIATION_EXPANSION", "INITIAL_EXPANSION", "CLUB_SUFFIX_VARIANT",
        "DIACRITIC_VARIANT", "YOUTH_LABEL_VARIANT", "RESERVE_LABEL_VARIANT",
    }:
        return raw, "standard"
    return raw or "UNKNOWN", "unknown"


def _transform(name: str, family: str, variant: str) -> str:
    if family == "DIACRITIC_VARIANT":
        return _normalize(name, strip_diacritics=True)
    tokens = _normalize(name, strip_diacritics=False).split()
    if family == "LEADING_DESIGNATOR_VARIANT" and tokens:
        allowed = {variant} if variant != "unknown" else set(_LEADING_DESIGNATORS)
        if tokens[0] in allowed:
            tokens.pop(0)
    elif family == "CLUB_SUFFIX_VARIANT" and tokens and tokens[-1] in _CLUB_SUFFIXES:
        if variant in {"standard", "unknown", tokens[-1]}:
            tokens.pop()
    elif family == "COUNTRY_SUFFIX_VARIANT" and tokens:
        # Deliberately finite: arbitrary terminal tokens are never removed.
        allowed = {variant} if variant in _COUNTRY_SUFFIXES else set()
        if tokens[-1] in allowed:
            tokens.pop()
    # Abbreviations, initials, youth, and reserve labels have no safe global
    # canonicalizer.  They remain unchanged for collision scanning.
    return " ".join(tokens)


def scan_global_collisions(
    records: Iterable[NameRecord],
    *,
    family: str,
    variant: str = "standard",
    example_limit: int = 10,
) -> dict[str, Any]:
    """Evaluate a caller-supplied, bounded name universe in linear time.

    The core collision index is deliberately only ``normalized_key ->
    set(entity_ids)``.  Supporting sets are accumulated in the same pass for
    diagnostics; no entity or name pairs are generated.
    """
    rows = [record for record in records if record.name and record.entity_key]
    entity_ids: dict[str, set[str]] = defaultdict(set)
    names: dict[str, set[str]] = defaultdict(set)
    sources: dict[str, set[str]] = defaultdict(set)
    countries: dict[str, set[str]] = defaultdict(set)
    competition_entities: dict[str, dict[str, set[str]]] = defaultdict(
        lambda: defaultdict(set)
    )
    date_entities: dict[str, dict[str, set[str]]] = defaultdict(lambda: defaultdict(set))
    date_fixtures: dict[str, dict[str, set[str | int]]] = defaultdict(
        lambda: defaultdict(set)
    )
    for record in rows:
        normalized = _transform(record.name, family, variant)
        entity_ids[normalized].add(record.entity_key)
        names[normalized].add(record.name)
        sources[normalized].add(record.source)
        if record.country:
            countries[normalized].add(record.country)
        if record.competition:
            competition_entities[normalized][record.competition].add(record.entity_key)
        if record.observed_date:
            date_entities[normalized][record.observed_date].add(record.entity_key)
            if record.fixture_id is not None:
                date_fixtures[normalized][record.observed_date].add(record.fixture_id)
    collision_keys = sorted(
        normalized for normalized, entities in entity_ids.items() if len(entities) > 1
    )
    safe_collapse_count = sum(
        len(values) > 1 and len(entity_ids[normalized]) == 1
        for normalized, values in names.items()
    )
    cross_country = 0
    same_competition = 0
    same_date_fixture = 0
    examples = []
    for normalized in collision_keys:
        if len(countries[normalized]) > 1:
            cross_country += 1
        if any(len(entities) > 1 for entities in competition_entities[normalized].values()):
            same_competition += 1
        if any(
            len(entities) > 1 and len(date_fixtures[normalized][date]) > 1
            for date, entities in date_entities[normalized].items()
        ):
            same_date_fixture += 1
        if len(examples) < max(0, example_limit):
            examples.append({
                "normalized": normalized,
                "entities": tuple(sorted(entity_ids[normalized])),
                "names": tuple(sorted(names[normalized])),
                "sources": tuple(sorted(sources[normalized])),
            })
    return {
        "transformation": f"{family}:{variant}",
        "total_names_evaluated": len(rows),
        "distinct_entities": len({row.entity_key for row in rows}),
        "normalized_values": len(entity_ids),
        "collision_count": len(collision_keys),
        "safe_collapse_count": safe_collapse_count,
        "collision_examples": tuple(examples),
        "cross_country_collisions": cross_country,
        "same_competition_collisions": same_competition,
        "same_date_fixture_collisions": same_date_fixture,
    }


def _entity_evidence(observations: list[dict[str, Any]]) -> tuple[dict[str, Any], ...]:
    grouped: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for row in observations:
        entity = str(row.get("canonical_entity") or _normalize(row.get("api_name")))
        grouped[entity].append(row)
    results = []
    for entity, rows in sorted(grouped.items()):
        sources = {str(row.get("source")) for row in rows if row.get("source")}
        fixtures = {row.get("match_id") for row in rows if row.get("match_id") is not None}
        dates = {str(row.get("date")) for row in rows if row.get("date")}
        conflicts = sum(bool(row.get("conflict") or row.get("conflicts")) for row in rows)
        if conflicts:
            status = EntityEvidenceStatus.CONFLICTING
        elif len(sources) >= 2:
            status = EntityEvidenceStatus.MULTI_SOURCE_CONFIRMED
        elif len(fixtures) >= 2 or len(dates) >= 2:
            status = EntityEvidenceStatus.REPEATED_CONSISTENT
        else:
            status = EntityEvidenceStatus.SINGLE_OBSERVATION
        results.append({
            "canonical_entity": entity,
            "canonical_names": tuple(sorted({str(row.get("api_name")) for row in rows})),
            "source_names": tuple(sorted({str(row.get("source_name")) for row in rows})),
            "sources_confirming": tuple(sorted(sources)),
            "distinct_fixtures": len(fixtures),
            "distinct_dates": len(dates),
            "exact_kickoff_confirmations": sum(bool(row.get("exact_kickoff")) for row in rows),
            "competition_confirmations": sum(bool(row.get("competition_confirmed")) for row in rows),
            "orientation_confirmations": sum(bool(row.get("orientation_confirmed")) for row in rows),
            "conflicts": conflicts,
            "status": status.value,
        })
    return tuple(results)


def _youth_category(value: str | None) -> str | None:
    match = _YOUTH_PATTERN.search(value or "")
    return f"U{match.group(1)}" if match else None


def _has_marker(value: str | None, markers: frozenset[str]) -> bool:
    return bool(set(_tokens(value)) & markers)


def _congo_identity(value: str | None) -> str | None:
    tokens = set(_tokens(value))
    if "congo" not in tokens:
        return None
    if tokens & {"democratic", "dr", "drc", "kinshasa"}:
        return "CONGO_DR"
    if tokens & {"brazzaville", "republic"}:
        return "CONGO_REPUBLIC"
    return "CONGO_UNQUALIFIED"


def _prepared_team_kind(row: dict[str, Any], side: str) -> str | None:
    """Read optional, already-prepared club/national metadata.

    Stage A does not infer a complete global taxonomy from team names.  It
    accepts common field spellings so upstream synthetic observations can
    carry that distinction without any model lookup.
    """
    for suffix in ("team_kind", "entity_kind", "team_type", "entity_type"):
        value = row.get(f"{side}_{suffix}")
        if value:
            normalized = str(value).strip().upper().replace(" ", "_")
            if normalized in {"CLUB", "CLUB_TEAM"}:
                return "CLUB"
            if normalized in {"NATIONAL", "NATIONAL_SIDE", "NATIONAL_TEAM"}:
                return "NATIONAL_TEAM"
    return None


def _semantic_conflict_markers(row: dict[str, Any]) -> tuple[str, ...]:
    left = str(row.get("api_name") or "")
    right = str(row.get("source_name") or "")
    markers: set[str] = set()

    left_congo = _congo_identity(left)
    right_congo = _congo_identity(right)
    if left_congo and right_congo and left_congo != right_congo:
        markers.add("NATIONAL_TEAM_SEMANTIC_CONFLICT")

    left_age = _youth_category(left)
    right_age = _youth_category(right)
    if left_age != right_age and (left_age or right_age):
        markers.add("AGE_CATEGORY_MISMATCH")
    if _has_marker(left, _WOMEN_MARKERS) != _has_marker(right, _WOMEN_MARKERS):
        markers.add("WOMEN_MEN_MISMATCH")
    if _has_marker(left, _RESERVE_MARKERS) != _has_marker(right, _RESERVE_MARKERS):
        markers.add("RESERVE_SENIOR_MISMATCH")

    left_kind = _prepared_team_kind(row, "api")
    right_kind = _prepared_team_kind(row, "source")
    if left_kind and right_kind and left_kind != right_kind:
        markers.add("CLUB_NATIONAL_TEAM_MISMATCH")

    semantic_terms = (
        "NATIONAL_TEAM",
        "CLUB_NATIONAL",
        "AGE_CATEGORY",
        "WOMEN_MEN",
        "RESERVE_SENIOR",
    )
    for conflict in row.get("conflicts") or ():
        text = str(conflict).upper()
        if any(term in text for term in semantic_terms):
            markers.add(text)
    if row.get("semantic_conflict"):
        markers.add("EXPLICIT_SEMANTIC_CONFLICT")
    return tuple(sorted(markers))


def validate_rule_proposals(
    observations: Iterable[dict[str, Any]],
    name_universe: Iterable[NameRecord],
) -> list[RuleValidationResult]:
    observation_rows = [dict(row) for row in observations]
    universe = list(name_universe)
    grouped: dict[tuple[str, str], list[dict[str, Any]]] = defaultdict(list)
    for row in observation_rows:
        grouped[proposal_family(row)].append(row)
    results = []
    for (family, variant), rows in sorted(grouped.items()):
        scan = scan_global_collisions(universe, family=family, variant=variant)
        semantic_conflicts = sum(bool(_semantic_conflict_markers(row)) for row in rows)
        conflicts = sum(bool(row.get("conflict") or row.get("conflicts")) for row in rows)
        fixtures = {row.get("match_id") for row in rows if row.get("match_id") is not None}
        dates = {str(row.get("date")) for row in rows if row.get("date")}
        prospective = [row for row in rows if row.get("context_kind") == "PROSPECTIVE"]
        prospective_dates = {str(row.get("date")) for row in prospective if row.get("date")}
        legacy = [row for row in rows if row.get("context_kind") != "PROSPECTIVE"]
        evidence = _entity_evidence(rows)

        al_sensitive = family == "LEADING_DESIGNATOR_VARIANT" and variant == "al"
        collision_evidence = scan["safe_collapse_count"] > 0
        if semantic_conflicts:
            classification = RuleClassification.SEMANTICALLY_UNSAFE
        elif conflicts:
            classification = RuleClassification.CONFLICTING
        elif scan["collision_count"] and family in _GENERIC_FAMILIES:
            classification = RuleClassification.COLLISION_RISK
        elif family in _ENTITY_ONLY_FAMILIES or al_sensitive:
            classification = RuleClassification.ENTITY_MAPPING_CANDIDATE
        elif family in _GENERIC_FAMILIES and (
            len(fixtures) >= 3 and len(prospective_dates) >= 2
            and len({row.get("source") for row in prospective}) >= 2
            and collision_evidence
        ):
            classification = RuleClassification.GENERIC_CANDIDATE
        else:
            classification = RuleClassification.NEEDS_MORE_EVIDENCE

        if semantic_conflicts or conflicts or classification in {
            RuleClassification.COLLISION_RISK,
            RuleClassification.SEMANTICALLY_UNSAFE,
            RuleClassification.CONFLICTING,
        }:
            readiness = PromotionReadiness.NOT_READY
        elif len(prospective_dates) >= 2 and len(fixtures) >= 3 and len({row.get("source") for row in prospective}) >= 2:
            readiness = PromotionReadiness.READY_FOR_MANUAL_REVIEW
        else:
            readiness = PromotionReadiness.NEEDS_PROSPECTIVE_REPETITION

        results.append(RuleValidationResult(
            family=family,
            transformation=f"{family}:{variant}",
            classification=classification,
            observations=len(rows),
            distinct_fixtures=len(fixtures),
            distinct_dates=len(dates),
            semantic_conflicts=semantic_conflicts,
            collision_scan=scan,
            entity_evidence=evidence,
            prospective_observations=len(prospective),
            distinct_prospective_dates=len(prospective_dates),
            legacy_observations=len(legacy),
            conflicts=conflicts,
            promotion_readiness=readiness,
        ))
    return results
