"""Bounded, read-only validation of identity rules against the current corpus."""

from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass
from typing import Any, Iterable

from data_collector.identity.rule_validation import (
    RuleClassification,
    _CLUB_SUFFIXES,
    _COUNTRY_SUFFIXES,
    _LEADING_DESIGNATORS,
    _RESERVE_MARKERS,
    _WOMEN_MARKERS,
    _congo_identity,
    _has_marker,
    _normalize,
    _tokens,
    _transform,
    _youth_category,
)


RULE_FAMILIES = (
    "LEADING_DESIGNATOR_VARIANT",
    "COUNTRY_SUFFIX_VARIANT",
    "ABBREVIATION_EXPANSION",
    "INITIAL_EXPANSION",
    "CLUB_SUFFIX_VARIANT",
    "DIACRITIC_VARIANT",
    "YOUTH_LABEL_VARIANT",
    "RESERVE_LABEL_VARIANT",
)

_ENTITY_SPECIFIC_FAMILIES = frozenset({
    "ABBREVIATION_EXPANSION",
    "INITIAL_EXPANSION",
    "YOUTH_LABEL_VARIANT",
    "RESERVE_LABEL_VARIANT",
})


class CorpusLimitExceeded(RuntimeError):
    """Raised before an audit can continue beyond its canonical-entity cap."""


@dataclass(frozen=True)
class CorpusName:
    entity_id: str
    canonical_team_id: int
    source: str
    name: str
    country: str | None = None
    gender: str | None = None


@dataclass(frozen=True)
class CurrentIdentityCorpus:
    names: tuple[CorpusName, ...]
    teams: int
    external_identities: int
    unique_names: int
    canonical_entities: int


@dataclass(frozen=True)
class RuleFamilySafety:
    family: str
    names_evaluated: int
    distinct_entities: int
    transformed_keys: int
    baseline_collision_keys: int
    transformed_collision_keys: int
    new_collision_keys: int
    new_colliding_entities: int
    new_colliding_entity_pairs: int
    preexisting_collision_keys: int
    unchanged_collision_keys: int
    semantic_conflicts: int
    classification: RuleClassification
    collision_examples: tuple[dict[str, Any], ...]

    @property
    def collision_keys(self) -> int:
        """Backward-compatible name for rule-induced collision keys."""
        return self.new_collision_keys

    @property
    def colliding_entities(self) -> int:
        """Backward-compatible name for rule-induced colliding entities."""
        return self.new_colliding_entities


@dataclass(frozen=True)
class BaselineSafety:
    keys: int
    collision_keys: int
    colliding_entities: int
    collision_examples: tuple[dict[str, Any], ...]


def load_current_identity_corpus(
    *,
    chunk_size: int = 500,
    max_entities: int = 20_000,
    team_queryset=None,
    external_queryset=None,
) -> CurrentIdentityCorpus:
    """Stream only projected current Team and ExternalTeamId fields.

    QuerySets are injectable for focused tests.  No model instance is
    hydrated, and no raw JSON field is selected or inspected.
    """
    if chunk_size < 1:
        raise ValueError("chunk_size must be at least 1")
    if max_entities < 1:
        raise ValueError("max_entities must be at least 1")

    if team_queryset is None or external_queryset is None:
        from football.models import ExternalTeamId, Team

        team_queryset = team_queryset if team_queryset is not None else Team.objects
        external_queryset = (
            external_queryset if external_queryset is not None else ExternalTeamId.objects
        )

    team_rows = team_queryset.values_list(
        "pk", "name", "short_name", "country_code", "gender"
    ).order_by("pk")
    observations: list[CorpusName] = []
    seen_observations: set[tuple[Any, ...]] = set()
    team_count = 0
    for team_id, name, short_name, country, gender in team_rows.iterator(
        chunk_size=chunk_size
    ):
        team_count += 1
        if team_count > max_entities:
            raise CorpusLimitExceeded(
                f"canonical team corpus exceeds --max-entities={max_entities}; "
                "audit stopped before collision evaluation"
            )
        for source, value in (("CANONICAL", name), ("CANONICAL_SHORT", short_name)):
            cleaned = str(value or "").strip()
            if not cleaned:
                continue
            identity = (
                int(team_id), source, cleaned, str(country or ""), str(gender or "")
            )
            if identity in seen_observations:
                continue
            seen_observations.add(identity)
            observations.append(CorpusName(
                entity_id=f"team:{team_id}",
                canonical_team_id=int(team_id),
                source=source,
                name=cleaned,
                country=str(country or "") or None,
                gender=str(gender or "") or None,
            ))

    external_rows = external_queryset.values_list(
        "pk", "team_id", "provider"
    ).order_by("pk")
    external_count = sum(
        1 for _row in external_rows.iterator(chunk_size=chunk_size)
    )
    return CurrentIdentityCorpus(
        names=tuple(observations),
        teams=team_count,
        external_identities=external_count,
        unique_names=len({_normalize(row.name, strip_diacritics=False) for row in observations}),
        canonical_entities=team_count,
    )


def _family_key(name: str, family: str) -> str:
    tokens = _tokens(name)
    if family == "LEADING_DESIGNATOR_VARIANT":
        variant = (
            tokens[0]
            if tokens and (tokens[0] == "al" or tokens[0] in _LEADING_DESIGNATORS)
            else "unknown"
        )
        return _transform(name, family, variant)
    if family == "COUNTRY_SUFFIX_VARIANT":
        variant = tokens[-1] if tokens and tokens[-1] in _COUNTRY_SUFFIXES else "unknown"
        return _transform(name, family, variant)
    if family == "CLUB_SUFFIX_VARIANT":
        variant = tokens[-1] if tokens and tokens[-1] in _CLUB_SUFFIXES else "standard"
        return _transform(name, family, variant)
    return _transform(name, family, "standard")


def _baseline_key(name: str) -> str:
    """Ordinary normalization shared by every family (diacritics retained)."""
    return _normalize(name, strip_diacritics=False)


def evaluate_baseline(
    names: Iterable[CorpusName], *, example_limit: int = 10
) -> BaselineSafety:
    entity_ids: dict[str, set[int]] = defaultdict(set)
    observations: dict[str, list[tuple[str, int, str]]] = defaultdict(list)
    limit = max(0, example_limit)
    for row in names:
        key = _baseline_key(row.name)
        entity_ids[key].add(row.canonical_team_id)
        sample = (row.name, row.canonical_team_id, row.source)
        if len(observations[key]) < limit and sample not in observations[key]:
            observations[key].append(sample)
    collision_keys = sorted(key for key, ids in entity_ids.items() if len(ids) > 1)
    colliding_entities = {
        entity_id for key in collision_keys for entity_id in entity_ids[key]
    }
    return BaselineSafety(
        keys=len(entity_ids),
        collision_keys=len(collision_keys),
        colliding_entities=len(colliding_entities),
        collision_examples=tuple({
            "normalized": key,
            "canonical_team_ids": tuple(sorted(entity_ids[key])),
            "observations": tuple(observations[key]),
        } for key in collision_keys[:limit]),
    )


def _semantic_signature(row: CorpusName) -> tuple[Any, ...]:
    gender = (row.gender or "").casefold()
    women = _has_marker(row.name, _WOMEN_MARKERS) or gender in {
        "f", "female", "woman", "women",
    }
    return (
        _congo_identity(row.name),
        _youth_category(row.name) or "SENIOR_OR_UNSPECIFIED",
        women,
        _has_marker(row.name, _RESERVE_MARKERS),
    )


def evaluate_rule_family(
    names: Iterable[CorpusName],
    *,
    family: str,
    example_limit: int = 10,
) -> RuleFamilySafety:
    """Build a linear normalized-key index; never compare name pairs."""
    if family not in RULE_FAMILIES:
        raise ValueError(f"unsupported rule family: {family}")
    baseline_entity_ids: dict[str, set[int]] = defaultdict(set)
    entity_baseline_keys: dict[int, set[str]] = defaultdict(set)
    transformed_entity_ids: dict[str, set[int]] = defaultdict(set)
    transformed_rows: dict[str, dict[int, CorpusName]] = defaultdict(dict)
    transformed_baseline_keys: dict[str, set[str]] = defaultdict(set)
    baseline_rows: dict[str, dict[int, CorpusName]] = defaultdict(dict)
    signatures: dict[str, set[tuple[Any, ...]]] = defaultdict(set)
    distinct_entities: set[int] = set()
    names_evaluated = 0
    limit = max(0, example_limit)

    for row in names:
        names_evaluated += 1
        distinct_entities.add(row.canonical_team_id)
        baseline_key = _baseline_key(row.name)
        transformed_key = _family_key(row.name, family)
        baseline_entity_ids[baseline_key].add(row.canonical_team_id)
        entity_baseline_keys[row.canonical_team_id].add(baseline_key)
        baseline_rows[baseline_key].setdefault(row.canonical_team_id, row)
        transformed_entity_ids[transformed_key].add(row.canonical_team_id)
        transformed_rows[transformed_key].setdefault(row.canonical_team_id, row)
        transformed_baseline_keys[transformed_key].add(baseline_key)
        signatures[transformed_key].add(_semantic_signature(row))

    baseline_collision_set = {
        key for key, ids in baseline_entity_ids.items() if len(ids) > 1
    }
    transformed_collision_set = {
        key for key, ids in transformed_entity_ids.items() if len(ids) > 1
    }
    preexisting_collision_set = {
        key for key in transformed_collision_set
        if transformed_baseline_keys[key] & baseline_collision_set
    }
    unchanged_collision_set = {
        key for key in transformed_collision_set
        if key in baseline_collision_set
        and transformed_entity_ids[key] == baseline_entity_ids[key]
        and transformed_baseline_keys[key] == {key}
    }

    new_collision_set: set[str] = set()
    new_colliding_entities: set[int] = set()
    new_colliding_entity_pairs = 0
    rule_examples: list[dict[str, Any]] = []
    preexisting_examples: list[dict[str, Any]] = []

    # Canonical Team contributes at most name + short_name, so each entity has
    # at most two baseline keys.  Frequency arithmetic finds disjoint entity
    # pairs without materializing an O(N^2) pair list.
    for transformed_key in sorted(transformed_collision_set):
        ids = transformed_entity_ids[transformed_key]
        key_frequency: dict[str, int] = defaultdict(int)
        key_pair_frequency: dict[tuple[str, str], int] = defaultdict(int)
        for entity_id in ids:
            keys = sorted(entity_baseline_keys[entity_id])
            for key in keys:
                key_frequency[key] += 1
            if len(keys) == 2:
                key_pair_frequency[(keys[0], keys[1])] += 1
        all_pairs = len(ids) * (len(ids) - 1) // 2
        preexisting_pairs = sum(
            count * (count - 1) // 2 for count in key_frequency.values()
        ) - sum(
            count * (count - 1) // 2 for count in key_pair_frequency.values()
        )
        induced_pairs = all_pairs - preexisting_pairs
        if induced_pairs > 0:
            new_collision_set.add(transformed_key)
            new_colliding_entity_pairs += induced_pairs
            for entity_id in ids:
                keys = sorted(entity_baseline_keys[entity_id])
                sharing_count = sum(key_frequency[key] for key in keys)
                if len(keys) == 2:
                    sharing_count -= key_pair_frequency[(keys[0], keys[1])]
                if sharing_count < len(ids):
                    new_colliding_entities.add(entity_id)
            if len(rule_examples) < limit:
                found = None
                for entity_a in sorted(ids):
                    sharing = set().union(*(
                        baseline_entity_ids[key]
                        for key in entity_baseline_keys[entity_a]
                    )) & ids
                    other_ids = ids - sharing
                    if other_ids:
                        found = (entity_a, min(other_ids))
                        break
                if found:
                    entity_a, entity_b = found
                    row_a = transformed_rows[transformed_key][entity_a]
                    row_b = transformed_rows[transformed_key][entity_b]
                    rule_examples.append({
                        "classification": "RULE_INDUCED_COLLISION",
                        "entity_a": entity_a,
                        "original_name_a": row_a.name,
                        "baseline_key_a": _baseline_key(row_a.name),
                        "entity_b": entity_b,
                        "original_name_b": row_b.name,
                        "baseline_key_b": _baseline_key(row_b.name),
                        "transformed_key": transformed_key,
                        "rule_family": family,
                        "semantic_conflict": transformed_key in signatures
                        and len(signatures[transformed_key]) > 1,
                    })
        if transformed_key in preexisting_collision_set and len(preexisting_examples) < limit:
            baseline_key = sorted(
                transformed_baseline_keys[transformed_key] & baseline_collision_set
            )[0]
            preexisting_examples.append({
                "classification": "PREEXISTING_CORPUS_COLLISION",
                "baseline_key": baseline_key,
                "transformed_key": transformed_key,
                "canonical_team_ids": tuple(sorted(baseline_entity_ids[baseline_key])),
                "observations": tuple(
                    (row.name, entity_id, row.source)
                    for entity_id, row in sorted(baseline_rows[baseline_key].items())
                ),
                "rule_family": family,
            })

    semantic_conflict_keys = {
        key for key in new_collision_set if len(signatures[key]) > 1
    }
    bounded_examples = tuple((rule_examples + preexisting_examples)[:limit])

    if semantic_conflict_keys:
        classification = RuleClassification.SEMANTICALLY_UNSAFE
    elif new_collision_set:
        classification = RuleClassification.COLLISION_RISK
    elif family in _ENTITY_SPECIFIC_FAMILIES:
        classification = RuleClassification.ENTITY_MAPPING_CANDIDATE
    else:
        # A current-corpus non-collision is evidence, not proof that a global
        # rewrite is deterministic across future identities.
        classification = RuleClassification.NEEDS_MORE_EVIDENCE
    return RuleFamilySafety(
        family=family,
        names_evaluated=names_evaluated,
        distinct_entities=len(distinct_entities),
        transformed_keys=len(transformed_entity_ids),
        baseline_collision_keys=len(baseline_collision_set),
        transformed_collision_keys=len(transformed_collision_set),
        new_collision_keys=len(new_collision_set),
        new_colliding_entities=len(new_colliding_entities),
        new_colliding_entity_pairs=new_colliding_entity_pairs,
        preexisting_collision_keys=len(preexisting_collision_set),
        unchanged_collision_keys=len(unchanged_collision_set),
        semantic_conflicts=len(semantic_conflict_keys),
        classification=classification,
        collision_examples=bounded_examples,
    )


def canonical_name_ambiguities(
    corpus: CurrentIdentityCorpus, *, example_limit: int = 10
) -> tuple[dict[str, Any], ...]:
    """Return bounded base-normalized names owned by multiple Team IDs."""
    by_key: dict[str, dict[int, list[CorpusName]]] = defaultdict(
        lambda: defaultdict(list)
    )
    for row in corpus.names:
        by_key[_baseline_key(row.name)][row.canonical_team_id].append(row)
    diagnostic_keys = tuple(_baseline_key(name) for name in (
        "Al Urooba", "Ittifaq", "JJ Urquiza", "Leandro N. Alem", "Ind. Yumbo",
    ))
    selected_keys = list(dict.fromkeys(
        key for key in diagnostic_keys if key in by_key
    ))
    selected_keys.extend(
        key for key in sorted(by_key)
        if len(by_key[key]) > 1 and key not in selected_keys
    )
    ambiguous = []
    for key in selected_keys:
        entities = by_key[key]
        ambiguous.append({
            "normalized_name": key,
            "is_ambiguous": len(entities) > 1,
            "team_ids": tuple(sorted(entities)),
            "teams": tuple({
                "team_id": team_id,
                "names": tuple(sorted({
                    row.name for row in rows if row.source == "CANONICAL"
                })),
                "short_names": tuple(sorted({
                    row.name for row in rows if row.source == "CANONICAL_SHORT"
                })),
                "country_code": tuple(sorted({row.country or "" for row in rows})),
                "gender": tuple(sorted({row.gender or "" for row in rows})),
            } for team_id, rows in sorted(entities.items())),
        })
        if len(ambiguous) >= max(len(diagnostic_keys), max(0, example_limit)):
            break
    return tuple(ambiguous)


def evaluate_current_corpus(
    corpus: CurrentIdentityCorpus,
    *,
    example_limit: int = 10,
) -> tuple[RuleFamilySafety, ...]:
    return tuple(
        evaluate_rule_family(corpus.names, family=family, example_limit=example_limit)
        for family in RULE_FAMILIES
    )


_GOLDEN_CANDIDATES = (
    ("Ittifaq", ("AL Ittifaq",), "LEADING_DESIGNATOR_VARIANT"),
    ("Al Urooba", ("Al Urooba UAE", "Al Urooba (UAE)"), "COUNTRY_SUFFIX_VARIANT"),
    ("JJ Urquiza", ("Justo Jose de Urquiza",), "ABBREVIATION_EXPANSION"),
    ("Leandro N. Alem", ("Leandro Nicéforo Alem",), "INITIAL_EXPANSION"),
    ("Ind. Yumbo", ("Independiente Yumbo",), "ABBREVIATION_EXPANSION"),
)


def evaluate_golden_candidates(
    corpus: CurrentIdentityCorpus,
    family_results: Iterable[RuleFamilySafety],
) -> tuple[dict[str, Any], ...]:
    """Report corpus support for fixed proposals without persisting aliases."""
    exact_entities: dict[str, set[int]] = defaultdict(set)
    for row in corpus.names:
        exact_entities[_normalize(row.name, strip_diacritics=False)].add(
            row.canonical_team_id
        )
    by_family = {result.family: result for result in family_results}
    rows = []
    for left, right_names, family in _GOLDEN_CANDIDATES:
        left_ids = exact_entities[_normalize(left, strip_diacritics=False)]
        right_ids = set().union(*(
            exact_entities[_normalize(name, strip_diacritics=False)]
            for name in right_names
        ))
        family_classification = by_family[family].classification
        if family_classification in {
            RuleClassification.COLLISION_RISK,
            RuleClassification.SEMANTICALLY_UNSAFE,
        }:
            classification = family_classification
        elif family in _ENTITY_SPECIFIC_FAMILIES or (
            family == "LEADING_DESIGNATOR_VARIANT"
            and any(_tokens(name)[:1] == ("al",) for name in right_names)
        ):
            classification = RuleClassification.ENTITY_MAPPING_CANDIDATE
        else:
            classification = RuleClassification.NEEDS_MORE_EVIDENCE
        rows.append({
            "left": left,
            "right": " / ".join(right_names),
            "family": family,
            "left_entities": tuple(sorted(left_ids)),
            "right_entities": tuple(sorted(right_ids)),
            "shared_entities": tuple(sorted(left_ids & right_ids)),
            "classification": classification,
        })
    return tuple(rows)
