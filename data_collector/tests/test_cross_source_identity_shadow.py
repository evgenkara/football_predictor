from __future__ import annotations

from datetime import datetime, timezone

from django.test import SimpleTestCase

from data_collector.beton_altenar.matcher import FixtureCandidate
from data_collector.beton_altenar.safe_resolution import resolve_safe_fixtures
from data_collector.beton_altenar.types import NormalizedEvent
from data_collector.identity.cross_source_shadow import (
    ShadowClassification,
    cluster_rule_proposals,
    evaluate_cross_source_identity,
)


UTC = timezone.utc


def fixture(match_id=1, home="Ittifaq", away="Al Urooba", league="Presidents Cup"):
    return FixtureCandidate(
        match_id=match_id,
        api_football_fixture_id=f"api-{match_id}",
        kickoff=datetime(2030, 1, 2, 12, tzinfo=UTC),
        home_name=home,
        away_name=away,
        league_name=league,
        home_team_id=10,
        away_team_id=20,
        home_api_team_id="101",
        away_api_team_id="202",
    )


def candidate(source, home, away, *, market=False, competition="Presidents Cup", delta=0):
    common = {
        "home": home,
        "away": away,
        "kickoff_delta_seconds": delta,
        "competition_compatible": competition == "Presidents Cup",
        "structural_compatible": True,
        "assigned_to_different_fixture": False,
        "competing_mapped_api_fixture_ids": [],
    }
    if source == "BETON":
        return {
            **common,
            "event_id": "beton-1",
            "competition": competition,
            "home_rule": "NO_SAFE_RULE",
            "away_rule": "NO_SAFE_RULE",
            "candidate_has_complete_1x2": market,
            "candidate_has_complete_total_2_5": market,
            "candidate_has_complete_btts": market,
        }
    return {
        **common,
        "fixture_id": "odds-1",
        "tournament": competition,
        "exact_or_safe_home": False,
        "exact_or_safe_away": False,
        "candidate_has_1x2": market,
        "candidate_has_total_2_5": market,
        "candidate_has_btts": market,
    }


class CrossSourceIdentityShadowTests(SimpleTestCase):
    def test_1502630_is_strong_two_source_independent_agreement(self):
        result = evaluate_cross_source_identity(
            fixture(match_id=1502630),
            candidate("BETON", "AL Ittifaq", "Al Urooba UAE", market=True),
            candidate("ODDSPAPI", "AL Ittifaq", "Al Urooba (UAE)"),
            observation_date="2030-01-02",
        )
        self.assertEqual(result.classification, ShadowClassification.STRONG)
        self.assertEqual(result.strong_path, "A_TWO_SOURCE_SAME_PAIR")
        self.assertTrue(result.market_evidence["sources"]["BETON"]["usable"])
        self.assertIn("CLUB_PREFIX_VARIANT", {
            row["rule"] for row in result.suggested_rules
        })
        self.assertIn("COUNTRY_SUFFIX_VARIANT", {
            row["rule"] for row in result.suggested_rules
        })

    def test_1502481_expansions_are_observational_but_strong(self):
        target = fixture(
            match_id=1502481,
            home="JJ Urquiza",
            away="Leandro N. Alem",
            league="Primera C",
        )
        beton = candidate(
            "BETON", "Justo Jose de Urquiza", "Leandro Nicéforo Alem",
            market=True, competition="Primera C",
        )
        odds = candidate(
            "ODDSPAPI", "ASD Justo Jose de Urquiza", "CDM Leandro N. Alem",
            competition="Primera C",
        )
        beton["competition_compatible"] = odds["competition_compatible"] = True
        result = evaluate_cross_source_identity(target, beton, odds)
        self.assertEqual(result.classification, ShadowClassification.STRONG)
        rules = {row["rule"] for row in result.suggested_rules}
        self.assertIn("ABBREVIATION_EXPANSION", rules)
        self.assertIn("INITIAL_EXPANSION", rules)

    def test_1502672_is_not_strong_without_proof_of_home_equivalence(self):
        target = fixture(
            match_id=1502672,
            home="Ind. Yumbo",
            away="Orsomarso",
            league="Primera B",
        )
        beton = candidate(
            "BETON", "Independiente Yumbo", "Orsomarso",
            market=True, competition="Primera B",
        )
        odds = candidate(
            "ODDSPAPI", "Independiente Valle Del Cauca", "Orsomarso SC",
            competition="Torneo DIMAYOR",
        )
        beton["competition_compatible"] = True
        result = evaluate_cross_source_identity(target, beton, odds)
        self.assertIn(result.classification, {
            ShadowClassification.SUPPORTING,
            ShadowClassification.INSUFFICIENT,
        })
        self.assertIn("BOTH_SIDES_SUPPORTED", result.failed_gates)
        self.assertNotEqual(result.classification, ShadowClassification.STRONG)

    def test_congo_dr_and_congo_republic_are_unsafe(self):
        target = fixture(
            home="Mauritania U23", away="Congo DR U23", league="U23 Cup",
        )
        beton = candidate(
            "BETON", "Mauritania U23", "Congo Republic U23",
            market=True, competition="U23 Cup",
        )
        beton["competition_compatible"] = True
        result = evaluate_cross_source_identity(target, beton)
        self.assertEqual(result.classification, ShadowClassification.UNSAFE)
        self.assertIn("NO_SEMANTIC_TEAM_CONFLICT", result.failed_gates)

    def test_structural_hard_negatives_are_unsafe(self):
        cases = [
            ("Alpha U21", "Alpha U19"),
            ("Alpha Women", "Alpha"),
            ("Alpha Reserve", "Alpha"),
        ]
        for api_home, source_home in cases:
            with self.subTest(api_home=api_home):
                target = fixture(home=api_home, away="Beta")
                beton = candidate("BETON", source_home, "Beta", market=True)
                result = evaluate_cross_source_identity(target, beton)
                self.assertEqual(result.classification, ShadowClassification.UNSAFE)

    def test_same_kickoff_and_two_different_identities_are_never_strong(self):
        result = evaluate_cross_source_identity(
            fixture(),
            candidate("BETON", "Alpha", "Beta", market=True),
            candidate("ODDSPAPI", "Gamma", "Delta", market=True),
        )
        self.assertNotEqual(result.classification, ShadowClassification.STRONG)
        self.assertIn("BOTH_SIDES_SUPPORTED", result.failed_gates)

    def test_reversed_orientation_is_unsafe(self):
        result = evaluate_cross_source_identity(
            fixture(),
            candidate("BETON", "Al Urooba", "Ittifaq", market=True),
        )
        self.assertEqual(result.classification, ShadowClassification.UNSAFE)
        self.assertEqual(result.orientation["BETON"], "REVERSED")

    def test_market_evidence_is_separate_from_identity_strength(self):
        target = fixture()
        with_market = evaluate_cross_source_identity(
            target,
            candidate("BETON", "AL Ittifaq", "Al Urooba UAE", market=True),
            candidate("ODDSPAPI", "AL Ittifaq", "Al Urooba (UAE)"),
        )
        without_market = evaluate_cross_source_identity(
            target,
            candidate("BETON", "AL Ittifaq", "Al Urooba UAE"),
            candidate("ODDSPAPI", "AL Ittifaq", "Al Urooba (UAE)"),
        )
        self.assertEqual(with_market.classification, ShadowClassification.STRONG)
        self.assertEqual(without_market.classification, ShadowClassification.SUPPORTING)
        self.assertEqual(with_market.source_agreement, without_market.source_agreement)
        self.assertIn("USABLE_STORED_MARKET", without_market.failed_gates)

    def test_deterministic_mapping_plus_independent_corroboration_uses_path_b(self):
        target = fixture(home="Canonical Home", away="Canonical Away")
        beton = candidate("BETON", "Legacy Home", "Legacy Away", market=True)
        beton["home_verified_entity_mapping"] = True
        beton["away_verified_entity_mapping"] = True
        odds = candidate("ODDSPAPI", "Legacy Home", "Legacy Away")
        result = evaluate_cross_source_identity(target, beton, odds)
        self.assertEqual(result.classification, ShadowClassification.STRONG)
        self.assertEqual(result.strong_path, "B_DETERMINISTIC_PLUS_CORROBORATION")
        self.assertEqual(result.orientation["ODDSPAPI"], "SAME_CORROBORATED")

    def test_shadow_evaluation_does_not_change_safe_resolution_or_coverage(self):
        target = fixture()
        source = NormalizedEvent(
            source_event_id="event-1", source_ext_id=None,
            kickoff=target.kickoff,
            source_category_id="cat", source_champ_id="champ",
            home_source_competitor_id="h", away_source_competitor_id="a",
            home_name="AL Ittifaq", away_name="Al Urooba UAE",
            source_event_status=0, raw_market_ids=(), markets=(),
            raw_competitor_ids=("h", "a"), source_category_name="UAE",
            source_champ_name="Presidents Cup", team_order_verified=True,
        )
        resolution = resolve_safe_fixtures([source], [target])
        before = (resolution.safe_fixture_ids, len(resolution.safe_results))
        evaluate_cross_source_identity(
            target,
            candidate("BETON", source.home_name, source.away_name, market=True),
            candidate("ODDSPAPI", source.home_name, "Al Urooba (UAE)"),
        )
        after = (resolution.safe_fixture_ids, len(resolution.safe_results))
        self.assertEqual(before, after)

    def test_rule_clustering_never_marks_one_observation_ready(self):
        result = evaluate_cross_source_identity(
            fixture(),
            candidate("BETON", "AL Ittifaq", "Al Urooba UAE", market=True),
            candidate("ODDSPAPI", "AL Ittifaq", "Al Urooba (UAE)"),
            observation_date="2030-01-02",
        )
        rows = cluster_rule_proposals([result])
        self.assertTrue(rows)
        self.assertTrue(all(row["status"] == "SINGLE_OBSERVATION" for row in rows))

    def test_rule_clustering_requires_repeated_dates_fixtures_and_sources(self):
        results = []
        for match_id, observed_date in ((1, "2030-01-01"), (2, "2030-01-02"), (3, "2030-01-02")):
            results.append(evaluate_cross_source_identity(
                fixture(match_id=match_id),
                candidate("BETON", "AL Ittifaq", "Al Urooba UAE", market=True),
                candidate("ODDSPAPI", "AL Ittifaq", "Al Urooba (UAE)"),
                observation_date=observed_date,
            ))
        rows = cluster_rule_proposals(results)
        prefix = next(row for row in rows if row["rule"] == "CLUB_PREFIX_VARIANT")
        self.assertEqual(prefix["status"], "CANDIDATE_FOR_VALIDATION")
        self.assertEqual(prefix["distinct_dates"], 2)
        self.assertEqual(prefix["distinct_fixtures"], 3)
        self.assertEqual(prefix["sources_confirming"], ("BETON", "ODDSPAPI"))
