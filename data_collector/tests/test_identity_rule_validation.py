from __future__ import annotations

from unittest import TestCase

from data_collector.identity.rule_validation import (
    NameRecord,
    PromotionReadiness,
    RuleClassification,
    scan_global_collisions,
    validate_rule_proposals,
)


def observation(rule, api, source_name, **extra):
    return {
        "rule": rule,
        "api_name": api,
        "source_name": source_name,
        "source": "BETON",
        "match_id": 1,
        "date": "2030-01-01",
        "canonical_entity": "team:1",
        "exact_kickoff": True,
        "competition_confirmed": True,
        "orientation_confirmed": True,
        "context_kind": "PROSPECTIVE",
        "conflicts": (),
        **extra,
    }


class IdentityRuleValidationTests(TestCase):
    def test_collision_scan_catches_distinct_entities_collapsing(self):
        scan = scan_global_collisions([
            NameRecord("Ittifaq", "team:1", "CANONICAL"),
            NameRecord("AL Ittifaq", "team:2", "BETON"),
        ], family="LEADING_DESIGNATOR_VARIANT", variant="al")
        self.assertEqual(scan["collision_count"], 1)
        self.assertEqual(scan["collision_examples"][0]["normalized"], "ittifaq")

    def test_same_entity_variations_are_not_a_collision(self):
        scan = scan_global_collisions([
            NameRecord("Ittifaq", "team:1", "CANONICAL"),
            NameRecord("AL Ittifaq", "team:1", "BETON"),
        ], family="LEADING_DESIGNATOR_VARIANT", variant="al")
        self.assertEqual(scan["collision_count"], 0)

    def test_al_stripping_is_never_automatically_generic(self):
        result = validate_rule_proposals([
            observation("CLUB_PREFIX_VARIANT", "Ittifaq", "AL Ittifaq"),
        ], [NameRecord("Ittifaq", "team:1", "CANONICAL")])[0]
        self.assertEqual(result.classification, RuleClassification.ENTITY_MAPPING_CANDIDATE)

    def test_known_country_suffix_only_is_removed(self):
        scan = scan_global_collisions([
            NameRecord("Al Urooba", "team:1", "CANONICAL"),
            NameRecord("Al Urooba UAE", "team:2", "BETON"),
            NameRecord("Al Urooba Qatar", "team:3", "BETON"),
        ], family="COUNTRY_SUFFIX_VARIANT", variant="uae")
        self.assertEqual(scan["collision_count"], 1)
        names = scan["collision_examples"][0]["names"]
        self.assertIn("Al Urooba UAE", names)
        self.assertNotIn("Al Urooba Qatar", names)

    def test_initials_and_abbreviations_are_entity_mapping_candidates(self):
        rows = validate_rule_proposals([
            observation("ABBREVIATION_EXPANSION", "JJ Urquiza", "Justo Jose de Urquiza"),
            observation("INITIAL_EXPANSION", "Leandro N. Alem", "Leandro Nicéforo Alem"),
        ], [])
        self.assertEqual(
            {row.classification for row in rows},
            {RuleClassification.ENTITY_MAPPING_CANDIDATE},
        )

    def test_structural_boundaries_are_semantically_unsafe(self):
        for rule, api, source, conflict in (
            ("YOUTH_LABEL_VARIANT", "Alpha U21", "Alpha U19", "AGE_CATEGORY_MISMATCH"),
            ("RESERVE_LABEL_VARIANT", "Alpha", "Alpha Reserve", "RESERVE_SENIOR_MISMATCH"),
            ("CLUB_SUFFIX_VARIANT", "Alpha Women", "Alpha", "WOMEN_MEN_MISMATCH"),
            ("COUNTRY_SUFFIX_VARIANT", "Congo DR", "Congo Republic", "NATIONAL_TEAM_SEMANTIC_CONFLICT"),
        ):
            with self.subTest(rule=rule):
                result = validate_rule_proposals([
                    observation(rule, api, source, conflicts=(conflict,), semantic_conflict=True),
                ], [])[0]
                self.assertEqual(result.classification, RuleClassification.SEMANTICALLY_UNSAFE)

    def test_hard_boundaries_are_detected_without_caller_conflict_flags(self):
        cases = (
            ("COUNTRY_SUFFIX_VARIANT", "Congo DR", "Congo Republic", {}),
            ("YOUTH_LABEL_VARIANT", "Alpha U17", "Alpha U18", {}),
            ("YOUTH_LABEL_VARIANT", "Alpha U19", "Alpha U21", {}),
            ("YOUTH_LABEL_VARIANT", "Alpha U21", "Alpha U23", {}),
            ("CLUB_SUFFIX_VARIANT", "Alpha Women", "Alpha Men", {}),
            ("RESERVE_LABEL_VARIANT", "Alpha Reserves", "Alpha", {}),
            (
                "CLUB_SUFFIX_VARIANT",
                "Alpha",
                "Alpha",
                {"api_team_kind": "CLUB", "source_team_kind": "NATIONAL_TEAM"},
            ),
        )
        for rule, api, source, extra in cases:
            with self.subTest(api=api, source=source):
                result = validate_rule_proposals([
                    observation(rule, api, source, **extra),
                ], [])[0]
                self.assertEqual(
                    result.classification,
                    RuleClassification.SEMANTICALLY_UNSAFE,
                )

    def test_country_suffix_requires_collision_evidence_before_generic_status(self):
        rows = [
            observation(
                "COUNTRY_SUFFIX_VARIANT",
                "Al Urooba",
                "Al Urooba (UAE)",
                source="BETON" if index % 2 else "ODDSPAPI",
                match_id=index,
                date=f"2030-01-0{index}",
            )
            for index in range(1, 4)
        ]
        result = validate_rule_proposals(rows, [])[0]
        self.assertEqual(result.family, "COUNTRY_SUFFIX_VARIANT")
        self.assertEqual(result.transformation, "COUNTRY_SUFFIX_VARIANT:uae")
        self.assertEqual(result.classification, RuleClassification.NEEDS_MORE_EVIDENCE)

    def test_country_suffix_can_reach_generic_candidate_after_safe_collision_scan(self):
        rows = [
            observation(
                "COUNTRY_SUFFIX_VARIANT",
                "Al Urooba",
                "Al Urooba UAE",
                source="BETON" if index % 2 else "ODDSPAPI",
                match_id=index,
                date=f"2030-01-0{index}",
            )
            for index in range(1, 4)
        ]
        result = validate_rule_proposals(rows, [
            NameRecord("Al Urooba", "team:1", "CANONICAL"),
            NameRecord("Al Urooba UAE", "team:1", "BETON"),
            NameRecord("Al Urooba (UAE)", "team:1", "ODDSPAPI"),
        ])[0]
        self.assertEqual(result.collision_scan["collision_count"], 0)
        self.assertEqual(result.collision_scan["safe_collapse_count"], 1)
        self.assertEqual(
            result.classification,
            RuleClassification.RULE_GENERIC_CANDIDATE,
        )

    def test_legacy_observations_never_satisfy_prospective_readiness(self):
        rows = []
        for index, date in enumerate(("2030-01-01", "2030-01-02", "2030-01-03"), start=1):
            rows.append(observation(
                "COUNTRY_SUFFIX_VARIANT", "Al Urooba", "Al Urooba UAE",
                source="BETON" if index % 2 else "ODDSPAPI",
                match_id=index,
                date=date,
                context_kind="LEGACY",
            ))
        result = validate_rule_proposals(rows, [
            NameRecord("Al Urooba", "team:1", "CANONICAL"),
            NameRecord("Al Urooba UAE", "team:1", "BETON"),
        ])[0]
        self.assertEqual(result.prospective_observations, 0)
        self.assertEqual(result.legacy_observations, 3)
        self.assertEqual(
            result.promotion_readiness,
            PromotionReadiness.NEEDS_PROSPECTIVE_REPETITION,
        )
        self.assertNotEqual(result.classification, RuleClassification.GENERIC_CANDIDATE)

    def test_conflicting_ind_yumbo_observation_does_not_collapse_entities(self):
        result = validate_rule_proposals([
            observation(
                "ABBREVIATION_EXPANSION", "Ind. Yumbo", "Independiente Yumbo",
                conflicts=("SOURCE_TEAM_IDENTITIES_NOT_PROVEN_EQUIVALENT",),
            ),
        ], [
            NameRecord("Independiente Yumbo", "team:1", "CANONICAL"),
            NameRecord("Independiente Valle Del Cauca", "team:2", "ODDSPAPI"),
        ])[0]
        self.assertEqual(result.classification, RuleClassification.CONFLICTING)
        self.assertEqual(result.promotion_readiness, PromotionReadiness.NOT_READY)

    def test_ind_yumbo_collision_universe_keeps_valle_del_cauca_distinct(self):
        scan = scan_global_collisions([
            NameRecord("Ind. Yumbo", "team:1", "BETON"),
            NameRecord("Independiente Yumbo", "team:1", "CANONICAL"),
            NameRecord("Independiente Valle Del Cauca", "team:2", "CANONICAL"),
        ], family="ABBREVIATION_EXPANSION")
        self.assertEqual(scan["collision_count"], 0)
        self.assertEqual(scan["normalized_values"], 3)
