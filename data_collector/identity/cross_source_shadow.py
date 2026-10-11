"""Pure cross-source identity evidence evaluator for shadow research only."""

from __future__ import annotations

import re
import unicodedata
from collections import defaultdict
from dataclasses import dataclass
from difflib import SequenceMatcher
from enum import StrEnum
from typing import Any, Iterable


class ShadowClassification(StrEnum):
    STRONG = "SHADOW_STRONG"
    SUPPORTING = "SHADOW_SUPPORTING"
    INSUFFICIENT = "SHADOW_INSUFFICIENT"
    CONFLICT = "SHADOW_CONFLICT"
    UNSAFE = "SHADOW_UNSAFE"


class RuleProposalStatus(StrEnum):
    SINGLE_OBSERVATION = "SINGLE_OBSERVATION"
    REPEATED_CONSISTENT = "REPEATED_CONSISTENT"
    CONFLICTING = "CONFLICTING"
    CANDIDATE_FOR_VALIDATION = "CANDIDATE_FOR_VALIDATION"


@dataclass(frozen=True)
class ShadowIdentityResult:
    match_id: int
    classification: ShadowClassification
    evidence_score: int
    source_agreement: str
    kickoff: dict[str, Any]
    competition: dict[str, Any]
    orientation: dict[str, Any]
    home: dict[str, Any]
    away: dict[str, Any]
    structure: dict[str, Any]
    market_evidence: dict[str, Any]
    passed_gates: tuple[str, ...]
    failed_gates: tuple[str, ...]
    conflicts: tuple[str, ...]
    suggested_rules: tuple[dict[str, Any], ...]
    strong_path: str | None


_GENERIC_PREFIXES = frozenset({"fc", "sc", "afc", "cf", "asd", "cdm", "club"})
_COUNTRY_SUFFIXES = frozenset({"uae", "pr", "ksa", "usa", "uk"})
_WOMEN = frozenset({"women", "woman", "w", "femenino", "feminino", "ladies"})
_RESERVE = frozenset({"reserve", "reserves", "res", "b"})
_NATIONAL_MARKERS = frozenset({"republic", "national"})


def _normalize(value: str | None) -> str:
    folded = unicodedata.normalize("NFKD", value or "")
    ascii_value = "".join(char for char in folded if not unicodedata.combining(char))
    return " ".join(re.findall(r"[a-z0-9]+", ascii_value.casefold()))


def _tokens(value: str | None) -> tuple[str, ...]:
    return tuple(_normalize(value).split())


def _age(tokens: Iterable[str]) -> int | None:
    for token in tokens:
        matched = re.fullmatch(r"u(?:nder)?(\d{2})", token)
        if matched:
            return int(matched.group(1))
    return None


def _structure(value: str | None) -> dict[str, Any]:
    tokens = set(_tokens(value))
    age = _age(tokens)
    congo = _congo_family(value)
    return {
        "age_category": f"U{age}" if age else "SENIOR_OR_UNSPECIFIED",
        "women": bool(tokens & _WOMEN),
        "reserve": bool(tokens & _RESERVE),
        "national_hint": bool(tokens & _NATIONAL_MARKERS or age),
        "team_kind": (
            "NATIONAL_TEAM" if congo or tokens & _NATIONAL_MARKERS
            else "YOUTH_OR_NATIONAL_UNRESOLVED" if age
            else "CLUB_OR_UNSPECIFIED"
        ),
        "country_identity": congo,
    }


def _congo_family(value: str | None) -> str | None:
    tokens = set(_tokens(value))
    if "congo" not in tokens:
        return None
    if tokens & {"dr", "drc", "democratic"}:
        return "CONGO_DR"
    if "republic" in tokens:
        return "CONGO_REPUBLIC"
    return "CONGO_UNQUALIFIED"


def _structural_conflicts(api_name: str | None, source_name: str | None) -> list[str]:
    api = _structure(api_name)
    source = _structure(source_name)
    conflicts = []
    if api["women"] != source["women"]:
        conflicts.append("WOMEN_MEN_MISMATCH")
    if api["reserve"] != source["reserve"]:
        conflicts.append("RESERVE_SENIOR_MISMATCH")
    if api["age_category"] != source["age_category"]:
        conflicts.append("AGE_CATEGORY_MISMATCH")
    api_congo, source_congo = _congo_family(api_name), _congo_family(source_name)
    if api_congo and source_congo and api_congo != source_congo:
        conflicts.append("NATIONAL_TEAM_SEMANTIC_CONFLICT")
    return conflicts


def _initial_expansion(short: tuple[str, ...], long: tuple[str, ...]) -> bool:
    if len(short) != len(long):
        return False
    differences = 0
    for left, right in zip(short, long):
        if left == right:
            continue
        if len(left) == 1 and right.startswith(left):
            differences += 1
            continue
        return False
    return differences > 0


def _compact_initial_expansion(short: tuple[str, ...], long: tuple[str, ...]) -> bool:
    if len(short) < 2 or len(long) <= len(short):
        return False
    for index, token in enumerate(short):
        if len(token) < 2 or index == len(short) - 1:
            continue
        expansion_count = len(token)
        if index + expansion_count > len(long):
            continue
        expanded = long[index:index + expansion_count]
        if "".join(item[0] for item in expanded) != token:
            continue
        particles = {"da", "de", "del", "do", "dos", "van", "von"}
        short_tail = tuple(item for item in short[index + 1:] if item not in particles)
        long_tail = tuple(item for item in long[index + expansion_count:] if item not in particles)
        if short_tail == long_tail:
            return True
    return False


def _abbreviation_expansion(left: tuple[str, ...], right: tuple[str, ...]) -> bool:
    if len(left) != len(right):
        return False
    changed = False
    for a, b in zip(left, right):
        if a == b:
            continue
        shorter, longer = sorted((a, b), key=len)
        if len(shorter) < 3 or not longer.startswith(shorter):
            return False
        changed = True
    return changed


def _strip_affixes(tokens: tuple[str, ...]) -> tuple[tuple[str, ...], list[str]]:
    value = list(tokens)
    rules = []
    if value and value[0] in _GENERIC_PREFIXES:
        rules.append("CLUB_PREFIX_VARIANT")
        value.pop(0)
    if value and value[-1] in _COUNTRY_SUFFIXES:
        rules.append("COUNTRY_SUFFIX_VARIANT")
        value.pop()
    return tuple(value), rules


def _side_evidence(
    api_name: str | None,
    source_name: str | None,
    *,
    deterministic_safe_rule: bool = False,
    verified_mapping: bool = False,
) -> dict[str, Any]:
    api_tokens, source_tokens = _tokens(api_name), _tokens(source_name)
    conflicts = _structural_conflicts(api_name, source_name)
    methods = []
    proposals = []
    exact = bool(api_tokens and api_tokens == source_tokens)
    if exact:
        methods.append("EXACT_NAME")
    if deterministic_safe_rule:
        methods.append("DETERMINISTIC_SAFE_RULE")
    if verified_mapping:
        methods.append("EXISTING_VERIFIED_ENTITY_MAPPING")

    stripped_api, api_affixes = _strip_affixes(api_tokens)
    stripped_source, source_affixes = _strip_affixes(source_tokens)
    affix_relation = bool(stripped_api) and (
        stripped_api == stripped_source
        or _compact_initial_expansion(stripped_api, stripped_source)
        or _compact_initial_expansion(stripped_source, stripped_api)
        or _initial_expansion(stripped_api, stripped_source)
        or _initial_expansion(stripped_source, stripped_api)
        or _abbreviation_expansion(stripped_api, stripped_source)
        or _abbreviation_expansion(stripped_source, stripped_api)
    )
    if not exact and affix_relation and (api_affixes or source_affixes):
        methods.append("PROVIDER_AFFIX_VARIANT")
        for rule in dict.fromkeys([*api_affixes, *source_affixes]):
            proposals.append(rule)
    # Arabic club feeds commonly add/remove a leading AL.  Keep this local to
    # the observation: it is a proposal, never a globally accepted alias.
    if not exact and api_tokens and source_tokens:
        no_al_api = api_tokens[1:] if api_tokens[0] == "al" else api_tokens
        no_al_source = source_tokens[1:] if source_tokens[0] == "al" else source_tokens
        if no_al_api == no_al_source and api_tokens != source_tokens:
            methods.append("PROVIDER_PREFIX_DIFFERENCE")
            proposals.append("CLUB_PREFIX_VARIANT")

    if _compact_initial_expansion(stripped_api, stripped_source) or _compact_initial_expansion(stripped_source, stripped_api):
        methods.append("ABBREVIATION_EXPANSION")
        proposals.append("ABBREVIATION_EXPANSION")
    if _initial_expansion(stripped_api, stripped_source) or _initial_expansion(stripped_source, stripped_api):
        methods.append("INITIAL_EXPANSION")
        proposals.append("INITIAL_EXPANSION")
    if _abbreviation_expansion(stripped_api, stripped_source) or _abbreviation_expansion(stripped_source, stripped_api):
        methods.append("ABBREVIATION_EXPANSION")
        proposals.append("ABBREVIATION_EXPANSION")
    if api_tokens and source_tokens and (
        set(api_tokens) < set(source_tokens) or set(source_tokens) < set(api_tokens)
    ):
        methods.append("NORMALIZED_TOKEN_RELATIONSHIP")

    fuzzy = round(100.0 * SequenceMatcher(None, " ".join(api_tokens), " ".join(source_tokens)).ratio(), 3)
    strong_methods = {
        "EXACT_NAME", "DETERMINISTIC_SAFE_RULE", "EXISTING_VERIFIED_ENTITY_MAPPING",
        "PROVIDER_AFFIX_VARIANT", "PROVIDER_PREFIX_DIFFERENCE",
        "ABBREVIATION_EXPANSION", "INITIAL_EXPANSION",
    }
    supported = bool(strong_methods.intersection(methods)) and not conflicts
    deterministic = bool({
        "EXACT_NAME", "DETERMINISTIC_SAFE_RULE", "EXISTING_VERIFIED_ENTITY_MAPPING",
    }.intersection(methods)) and not conflicts
    return {
        "api": api_name,
        "source": source_name,
        "exact_name": exact,
        "deterministic_safe_rule": deterministic_safe_rule,
        "existing_verified_entity_mapping": verified_mapping,
        "normalized_token_relationship": "NORMALIZED_TOKEN_RELATIONSHIP" in methods,
        "provider_specific_affix_difference": bool(
            {"PROVIDER_AFFIX_VARIANT", "PROVIDER_PREFIX_DIFFERENCE"}.intersection(methods)
        ),
        "unsupported_fuzzy_similarity": fuzzy,
        "semantic_conflict": bool(conflicts),
        "structural_conflicts": tuple(conflicts),
        "methods": tuple(dict.fromkeys(methods)),
        "supported": supported,
        "deterministic": deterministic,
        "rule_proposals": tuple(dict.fromkeys(proposals)),
    }


def _candidate_side(candidate: dict[str, Any] | None, side: str, source: str) -> dict[str, Any] | None:
    if candidate is None:
        return None
    if source == "BETON":
        safe = candidate.get(f"{side}_rule") not in {None, "NO_SAFE_RULE"}
    else:
        safe = bool(candidate.get(f"exact_or_safe_{side}"))
    return {
        "name": candidate.get(side),
        "safe": safe,
        "mapped": bool(candidate.get(f"{side}_verified_entity_mapping", False)),
    }


def _kickoff(candidate: dict[str, Any] | None) -> dict[str, Any]:
    if candidate is None:
        return {"state": "NOT_AVAILABLE", "delta_seconds": None, "compatible": False}
    delta = int(candidate.get("kickoff_delta_seconds", 10**9))
    state = "EXACT" if delta == 0 else "SMALL_DELTA" if delta <= 300 else "INCOMPATIBLE"
    return {"state": state, "delta_seconds": delta, "compatible": state != "INCOMPATIBLE"}


def _competition(api_name: str | None, candidate: dict[str, Any] | None) -> dict[str, Any]:
    if candidate is None:
        return {"state": "NOT_AVAILABLE", "api": api_name, "source": None, "compatible": False}
    source_name = candidate.get("competition") or candidate.get("tournament")
    if _normalize(api_name) and _normalize(api_name) == _normalize(source_name):
        state = "EXACT"
    elif candidate.get("competition_known_equivalent"):
        state = "KNOWN_EQUIVALENT"
    elif candidate.get("competition_compatible"):
        state = "COMPATIBLE"
    else:
        state = "INCOMPATIBLE"
    return {"state": state, "api": api_name, "source": source_name, "compatible": state != "INCOMPATIBLE"}


def _market(candidate: dict[str, Any] | None, source: str) -> dict[str, Any]:
    if candidate is None:
        return {"usable": False, "markets": ()}
    keys = (
        ("candidate_has_complete_1x2", "1X2"),
        ("candidate_has_complete_total_2_5", "TOTAL_2_5"),
        ("candidate_has_complete_btts", "BTTS"),
    ) if source == "BETON" else (
        ("candidate_has_1x2", "1X2"),
        ("candidate_has_total_2_5", "TOTAL_2_5"),
        ("candidate_has_btts", "BTTS"),
    )
    markets = tuple(label for key, label in keys if candidate.get(key))
    return {"usable": bool(markets), "markets": markets}


def _assigned_elsewhere(candidate: dict[str, Any] | None, source: str) -> bool:
    if candidate is None:
        return False
    if source == "BETON":
        return bool(candidate.get("assigned_to_different_fixture"))
    return bool(candidate.get("competing_mapped_api_fixture_ids"))


def evaluate_cross_source_identity(
    api_fixture,
    beton_candidate: dict[str, Any] | None = None,
    oddspapi_candidate: dict[str, Any] | None = None,
    *,
    observation_date: str | None = None,
) -> ShadowIdentityResult:
    """Evaluate evidence without mutating or accepting any production mapping."""
    sources = {"BETON": beton_candidate, "ODDSPAPI": oddspapi_candidate}
    kickoff = {source: _kickoff(candidate) for source, candidate in sources.items()}
    competition = {
        source: _competition(api_fixture.league_name, candidate)
        for source, candidate in sources.items()
    }
    side_evidence: dict[str, dict[str, dict[str, Any]]] = {"home": {}, "away": {}}
    structure_conflicts = []
    for side, api_name in (("home", api_fixture.home_name), ("away", api_fixture.away_name)):
        for source, candidate in sources.items():
            details = _candidate_side(candidate, side, source)
            if details is None:
                continue
            evidence = _side_evidence(
                api_name, details["name"],
                deterministic_safe_rule=details["safe"],
                verified_mapping=details["mapped"],
            )
            side_evidence[side][source] = evidence
            structure_conflicts.extend(
                f"{source}_{side.upper()}_{value}" for value in evidence["structural_conflicts"]
            )

    orientation = {}
    for source, candidate in sources.items():
        if candidate is None:
            orientation[source] = "UNRESOLVED"
            continue
        direct = all(side_evidence[side][source]["supported"] for side in ("home", "away"))
        reverse_home = _side_evidence(api_fixture.home_name, candidate.get("away"))["supported"]
        reverse_away = _side_evidence(api_fixture.away_name, candidate.get("home"))["supported"]
        orientation[source] = "SAME" if direct else "REVERSED" if reverse_home and reverse_away else "UNRESOLVED"

    present = [source for source, candidate in sources.items() if candidate is not None]
    source_agreement = (
        "BETON + ODDSPAPI INDEPENDENT AGREEMENT" if len(present) == 2
        and all(
            side_evidence[side][source]["supported"]
            for side in ("home", "away") for source in present
        )
        else "BETON ONLY" if present == ["BETON"]
        else "ODDSPAPI ONLY" if present == ["ODDSPAPI"]
        else "MULTI_SOURCE_PARTIAL_OR_DISAGREEMENT" if len(present) == 2
        else "NO_SOURCE_CANDIDATE"
    )
    cross_side_evidence = {}
    if len(present) == 2:
        for side in ("home", "away"):
            cross_side_evidence[side] = _side_evidence(
                sources["BETON"].get(side), sources["ODDSPAPI"].get(side),
            )
    path_a = len(present) == 2 and source_agreement == "BETON + ODDSPAPI INDEPENDENT AGREEMENT"
    path_b = False
    path_b_corroborating_source = None
    if len(present) == 2 and not path_a:
        for strong_source, corroborating_source in (("BETON", "ODDSPAPI"), ("ODDSPAPI", "BETON")):
            strong_both = all(
                side_evidence[side][strong_source]["deterministic"] for side in ("home", "away")
            )
            corroborates_both = all(
                side_evidence[side][corroborating_source]["supported"]
                or cross_side_evidence[side]["supported"]
                for side in ("home", "away")
            )
            corroborates_uncertain = any(
                not side_evidence[side][corroborating_source]["supported"]
                and cross_side_evidence[side]["supported"]
                for side in ("home", "away")
            )
            if strong_both and corroborates_both and corroborates_uncertain:
                path_b = True
                path_b_corroborating_source = corroborating_source
                break
    if path_b:
        source_agreement = "DETERMINISTIC SOURCE + INDEPENDENT TRANSFORMATION CORROBORATION"
        if orientation[path_b_corroborating_source] == "UNRESOLVED":
            orientation[path_b_corroborating_source] = "SAME_CORROBORATED"
    markets = {source: _market(candidate, source) for source, candidate in sources.items()}
    market_available = any(value["usable"] for value in markets.values())
    assigned = [source for source, candidate in sources.items() if _assigned_elsewhere(candidate, source)]
    semantic_conflicts = [
        f"{source}_{side.upper()}_SEMANTIC_CONFLICT"
        for side in ("home", "away")
        for source, evidence in side_evidence[side].items()
        if evidence["semantic_conflict"]
    ]
    reversed_sources = [source for source in present if orientation[source] == "REVERSED"]
    national_ambiguity = any("NATIONAL_TEAM" in conflict for conflict in structure_conflicts)
    source_structural_conflicts = [
        f"{source}_STRUCTURAL_INCOMPATIBILITY"
        for source, candidate in sources.items()
        if candidate is not None and not candidate.get("structural_compatible", True)
    ]

    gates = {
        "KICKOFF_COMPATIBLE": bool(present) and all(kickoff[source]["compatible"] for source in present),
        "COMPETITION_COMPATIBLE": bool(present) and all(competition[source]["compatible"] for source in present),
        "ORIENTATION_CONSISTENT": bool(present) and all(
            orientation[source] in {"SAME", "SAME_CORROBORATED"} for source in present
        ),
        "SOURCE_STRUCTURE_COMPATIBLE": not source_structural_conflicts,
        "BOTH_SIDES_SUPPORTED": bool(present) and (
            (path_a or path_b) if len(present) == 2 else all(
                side_evidence[side][source]["supported"]
                for side in ("home", "away") for source in present
            )
        ),
        "NO_SEMANTIC_TEAM_CONFLICT": not semantic_conflicts,
        "NO_DIFFERENT_FIXTURE_ASSIGNMENT": not assigned,
        "NO_NATIONAL_TEAM_AMBIGUITY": not national_ambiguity,
        "USABLE_STORED_MARKET": market_available,
    }
    gates["INDEPENDENT_SAME_PAIR_EVIDENCE"] = path_a or path_b

    conflicts = [
        *structure_conflicts,
        *source_structural_conflicts,
        *semantic_conflicts,
        *(f"{source}_REVERSED_ORIENTATION" for source in reversed_sources),
        *(f"{source}_ASSIGNED_TO_DIFFERENT_FIXTURE" for source in assigned),
    ]
    if len(present) == 2 and not gates["BOTH_SIDES_SUPPORTED"]:
        source_names_differ = any(
            _normalize(sources["BETON"].get(side)) != _normalize(sources["ODDSPAPI"].get(side))
            for side in ("home", "away")
        )
        if source_names_differ:
            conflicts.append("SOURCE_TEAM_IDENTITIES_NOT_PROVEN_EQUIVALENT")

    hard_unsafe = bool(
        structure_conflicts or source_structural_conflicts
        or semantic_conflicts or reversed_sources or national_ambiguity
    )
    if hard_unsafe:
        classification = ShadowClassification.UNSAFE
    elif assigned:
        classification = ShadowClassification.CONFLICT
    elif all(gates.values()):
        classification = ShadowClassification.STRONG
    elif len(present) == 2 and conflicts and not any(
        side_evidence[side][source]["supported"]
        for side in ("home", "away") for source in present
    ):
        classification = ShadowClassification.CONFLICT
    elif any(
        evidence["supported"] for by_source in side_evidence.values() for evidence in by_source.values()
    ):
        classification = ShadowClassification.SUPPORTING
    else:
        classification = ShadowClassification.INSUFFICIENT

    weights = {
        "KICKOFF_COMPATIBLE": 10, "COMPETITION_COMPATIBLE": 10,
        "ORIENTATION_CONSISTENT": 10, "BOTH_SIDES_SUPPORTED": 25,
        "SOURCE_STRUCTURE_COMPATIBLE": 5,
        "NO_SEMANTIC_TEAM_CONFLICT": 10, "NO_DIFFERENT_FIXTURE_ASSIGNMENT": 10,
        "NO_NATIONAL_TEAM_AMBIGUITY": 5, "USABLE_STORED_MARKET": 5,
        "INDEPENDENT_SAME_PAIR_EVIDENCE": 10,
    }
    score = sum(weights[name] for name, passed in gates.items() if passed)
    score -= min(30, len(conflicts) * 10)
    score = max(0, min(100, score))

    rules = []
    for side in ("home", "away"):
        api_name = getattr(api_fixture, f"{side}_name")
        for source, evidence in side_evidence[side].items():
            for rule in evidence["rule_proposals"]:
                rules.append({
                    "rule": rule,
                    "side": side.upper(),
                    "api_name": api_name,
                    "source_name": evidence["source"],
                    "source": source,
                    "match_id": api_fixture.match_id,
                    "date": observation_date,
                    "conflict": bool(evidence["semantic_conflict"]),
                })

    return ShadowIdentityResult(
        match_id=api_fixture.match_id,
        classification=classification,
        evidence_score=score,
        source_agreement=source_agreement,
        kickoff=kickoff,
        competition=competition,
        orientation=orientation,
        home={
            "api": api_fixture.home_name,
            "sources": side_evidence["home"],
            "cross_source": cross_side_evidence.get("home"),
        },
        away={
            "api": api_fixture.away_name,
            "sources": side_evidence["away"],
            "cross_source": cross_side_evidence.get("away"),
        },
        structure={
            "api_home": _structure(api_fixture.home_name),
            "api_away": _structure(api_fixture.away_name),
            "sources": {
                source: {
                    side: _structure(candidate.get(side))
                    for side in ("home", "away")
                }
                for source, candidate in sources.items() if candidate is not None
            },
            "conflicts": tuple(structure_conflicts),
        },
        market_evidence={"sources": markets, "any_usable": market_available},
        passed_gates=tuple(name for name, passed in gates.items() if passed),
        failed_gates=tuple(name for name, passed in gates.items() if not passed),
        conflicts=tuple(dict.fromkeys(conflicts)),
        suggested_rules=tuple(rules),
        strong_path="A_TWO_SOURCE_SAME_PAIR" if path_a else "B_DETERMINISTIC_PLUS_CORROBORATION" if path_b else None,
    )


def cluster_rule_proposals(results: Iterable[ShadowIdentityResult]) -> list[dict[str, Any]]:
    grouped: dict[tuple[str, str, str], list[dict[str, Any]]] = defaultdict(list)
    for result in results:
        for proposal in result.suggested_rules:
            key = (
                proposal["rule"],
                _normalize(proposal["api_name"]),
                _normalize(proposal["source_name"]),
            )
            grouped[key].append(proposal)
    rows = []
    for (rule, api_name, source_name), observations in sorted(grouped.items()):
        fixtures = {row["match_id"] for row in observations}
        dates = {row["date"] for row in observations if row.get("date")}
        sources = {row["source"] for row in observations}
        conflicts = sum(bool(row["conflict"]) for row in observations)
        if conflicts:
            status = RuleProposalStatus.CONFLICTING
        elif len(fixtures) >= 3 and len(dates) >= 2 and len(sources) >= 2:
            status = RuleProposalStatus.CANDIDATE_FOR_VALIDATION
        elif len(fixtures) >= 2 or len(dates) >= 2:
            status = RuleProposalStatus.REPEATED_CONSISTENT
        else:
            status = RuleProposalStatus.SINGLE_OBSERVATION
        rows.append({
            "rule": rule,
            "transformation": f"{api_name} <-> {source_name}",
            "observations": len(observations),
            "distinct_dates": len(dates),
            "distinct_fixtures": len(fixtures),
            "sources_confirming": tuple(sorted(sources)),
            "conflicts": conflicts,
            "status": status.value,
        })
    return rows
