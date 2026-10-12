from __future__ import annotations

import ast
import inspect
from unittest.mock import patch

import pytest

from data_collector.identity import rule_corpus
from data_collector.identity.rule_corpus import (
    CorpusLimitExceeded,
    CorpusName,
    evaluate_rule_family,
    load_current_identity_corpus,
)
from data_collector.identity.rule_validation import RuleClassification


class FakeProjectedQuerySet:
    def __init__(self, rows):
        self.rows = rows
        self.selected_fields = None
        self.ordering = None
        self.iterator_chunks = []

    def values_list(self, *fields):
        self.selected_fields = fields
        return self

    def order_by(self, *fields):
        self.ordering = fields
        return self

    def iterator(self, *, chunk_size):
        self.iterator_chunks.append(chunk_size)
        yield from self.rows


def corpus_name(name, team_id, *, source="CANONICAL", gender=None):
    return CorpusName(
        entity_id=f"team:{team_id}",
        canonical_team_id=team_id,
        source=source,
        name=name,
        gender=gender,
    )


def test_loader_projects_fields_and_uses_chunked_iterators():
    teams = FakeProjectedQuerySet([
        (1, "Ittifaq", "Ittifaq", "SAU", "M"),
        (2, "Al Urooba", "", "UAE", "M"),
    ])
    external = FakeProjectedQuerySet([
        (10, 1, "api_football"),
        (11, 2, "oddspapi"),
    ])

    corpus = load_current_identity_corpus(
        chunk_size=7,
        max_entities=10,
        team_queryset=teams,
        external_queryset=external,
    )

    assert teams.selected_fields == ("pk", "name", "short_name", "country_code", "gender")
    assert external.selected_fields == ("pk", "team_id", "provider")
    assert teams.iterator_chunks == [7]
    assert external.iterator_chunks == [7]
    assert corpus.teams == 2
    assert corpus.external_identities == 2
    assert corpus.canonical_entities == 2


def test_same_entity_provider_variants_are_not_a_collision():
    result = evaluate_rule_family([
        corpus_name("Ittifaq", 1),
        corpus_name("AL Ittifaq", 1, source="PROVIDER"),
    ], family="LEADING_DESIGNATOR_VARIANT")
    assert result.collision_keys == 0


def test_different_entities_collapsing_are_a_collision():
    result = evaluate_rule_family([
        corpus_name("Ittifaq", 1),
        corpus_name("AL Ittifaq", 2, source="PROVIDER"),
    ], family="LEADING_DESIGNATOR_VARIANT")
    assert result.collision_keys == 1
    assert result.colliding_entities == 2
    assert result.classification == RuleClassification.COLLISION_RISK


@pytest.mark.parametrize("family", (
    "DIACRITIC_VARIANT",
    "ABBREVIATION_EXPANSION",
    "COUNTRY_SUFFIX_VARIANT",
))
def test_duplicate_canonical_name_is_preexisting_not_rule_induced(family):
    result = evaluate_rule_family([
        corpus_name("AC Milan", 1),
        corpus_name("AC Milan", 2),
    ], family=family)

    assert result.baseline_collision_keys == 1
    assert result.transformed_collision_keys == 1
    assert result.new_collision_keys == 0
    assert result.new_colliding_entity_pairs == 0
    assert result.preexisting_collision_keys == 1
    assert result.unchanged_collision_keys == 1
    assert result.classification != RuleClassification.COLLISION_RISK
    assert result.collision_examples[0]["classification"] == (
        "PREEXISTING_CORPUS_COLLISION"
    )


def test_leading_designator_collapse_is_rule_induced():
    result = evaluate_rule_family([
        corpus_name("FC Aarau", 1),
        corpus_name("Aarau", 2),
    ], family="LEADING_DESIGNATOR_VARIANT")

    assert result.baseline_collision_keys == 0
    assert result.transformed_collision_keys == 1
    assert result.new_collision_keys == 1
    assert result.new_colliding_entities == 2
    assert result.new_colliding_entity_pairs == 1
    example = result.collision_examples[0]
    assert example["classification"] == "RULE_INDUCED_COLLISION"
    assert {example["baseline_key_a"], example["baseline_key_b"]} == {
        "fc aarau", "aarau",
    }


def test_same_entity_designator_variants_are_not_a_collision():
    result = evaluate_rule_family([
        corpus_name("FC Aarau", 1),
        corpus_name("Aarau", 1, source="CANONICAL_SHORT"),
    ], family="LEADING_DESIGNATOR_VARIANT")

    assert result.transformed_collision_keys == 0
    assert result.new_collision_keys == 0


def test_diacritic_collapse_between_entities_is_rule_induced():
    result = evaluate_rule_family([
        corpus_name("Académico Viseu", 1),
        corpus_name("Academico Viseu", 2),
    ], family="DIACRITIC_VARIANT")

    assert result.baseline_collision_keys == 0
    assert result.transformed_collision_keys == 1
    assert result.new_collision_keys == 1
    assert result.new_colliding_entity_pairs == 1
    assert result.collision_examples[0]["classification"] == (
        "RULE_INDUCED_COLLISION"
    )


def test_max_entities_fails_closed_before_external_scan():
    teams = FakeProjectedQuerySet([
        (1, "One", "", "", ""),
        (2, "Two", "", "", ""),
        (3, "Three", "", "", ""),
    ])
    external = FakeProjectedQuerySet([])

    with pytest.raises(CorpusLimitExceeded, match="exceeds --max-entities=2"):
        load_current_identity_corpus(
            max_entities=2,
            team_queryset=teams,
            external_queryset=external,
        )
    assert external.iterator_chunks == []


def test_family_evaluation_is_one_transform_per_name_not_pairwise():
    names = [corpus_name(f"Team {index}", index) for index in range(100)]
    original = rule_corpus._family_key
    calls = 0

    def counted(name, family):
        nonlocal calls
        calls += 1
        return original(name, family)

    with patch.object(rule_corpus, "_family_key", side_effect=counted):
        evaluate_rule_family(names, family="DIACRITIC_VARIANT")
    assert calls == len(names)


def test_hard_semantic_tokens_survive_family_transforms():
    boundaries = (
        ("Congo DR", "Congo Republic"),
        ("Alpha U17", "Alpha U18"),
        ("Alpha U19", "Alpha U21"),
        ("Alpha U21", "Alpha U23"),
        ("Alpha Women", "Alpha Men"),
        ("Alpha Reserve", "Alpha"),
    )
    for family in rule_corpus.RULE_FAMILIES:
        for index, (left, right) in enumerate(boundaries, start=1):
            result = evaluate_rule_family([
                corpus_name(left, index * 2),
                corpus_name(right, index * 2 + 1),
            ], family=family)
            assert result.transformed_keys == 2, (family, left, right)
            assert result.collision_keys == 0, (family, left, right)


def test_stage_b_modules_have_no_write_http_or_matcher_dependencies():
    modules = (
        rule_corpus,
        __import__(
            "data_collector.management.commands.audit_identity_rule_corpus",
            fromlist=["Command"],
        ),
    )
    forbidden_calls = {"bulk_create", "bulk_update", "create", "delete", "save", "update"}
    forbidden_import_roots = {"http", "requests", "urllib", "urllib3"}
    for module in modules:
        source = inspect.getsource(module)
        tree = ast.parse(source)
        imported_modules = {
            alias.name
            for node in ast.walk(tree)
            if isinstance(node, (ast.Import, ast.ImportFrom))
            for alias in node.names
        }
        import_roots = {name.split(".", 1)[0] for name in imported_modules}
        calls = {
            node.func.attr
            for node in ast.walk(tree)
            if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute)
        }
        assert import_roots.isdisjoint(forbidden_import_roots)
        assert calls.isdisjoint(forbidden_calls)
        assert all("matcher" not in name for name in imported_modules)
        assert "combinations(" not in source
        assert "product(" not in source
