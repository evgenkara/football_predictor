from __future__ import annotations

import json

from datetime import datetime, timezone
from io import StringIO
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from django.conf import settings
from django.core.management import call_command
from django.test import SimpleTestCase

from data_collector.beton_altenar.client import BetonAltenarClient
from data_collector.beton_altenar.matcher import (
    FixtureCandidate,
    FixtureMatchResult,
    MatchClassification,
)
from data_collector.beton_altenar.provider import BetonAltenarOddsProvider
from data_collector.beton_altenar.team_resolution import (
    StructuralTag,
    TeamEntityResolutionAuditor,
    compare_team_names,
    represent_team_name,
)
from data_collector.beton_altenar.types import NormalizedEvent


KICKOFF = datetime(2026, 10, 4, 15, tzinfo=timezone.utc)
SAMPLE = Path(__file__).parent / "fixtures" / "beton_altenar_sample.json"


def event(identifier="e1", **overrides):
    values = {
        "source_event_id": identifier,
        "source_ext_id": f"x-{identifier}",
        "kickoff": KICKOFF,
        "source_category_id": "eng",
        "source_champ_id": "champ",
        "home_source_competitor_id": "beton-home",
        "away_source_competitor_id": "beton-away",
        "home_name": "FC Brattvag",
        "away_name": "Exact Opponent",
        "source_event_status": 0,
        "raw_market_ids": (),
        "markets": (),
        "raw_competitor_ids": ("beton-home", "beton-away"),
        "source_category_name": "England",
        "source_category_iso": "GB",
        "source_champ_name": "Premier League",
        "source_event_name": "FC Brattvag vs. Exact Opponent",
        "team_order_verified": True,
    }
    values.update(overrides)
    return NormalizedEvent(**values)


def fixture(identifier=1, **overrides):
    values = {
        "match_id": identifier,
        "api_football_fixture_id": f"api-fixture-{identifier}",
        "kickoff": KICKOFF,
        "home_name": "Brattvåg",
        "away_name": "Exact Opponent",
        "league_name": "Premier League",
        "country_code": "GB",
        "country_name": "England",
        "home_api_team_id": "api-home",
        "away_api_team_id": "api-away",
        "api_league_id": "39",
    }
    values.update(overrides)
    return FixtureCandidate(**values)


def unmatched(source):
    return FixtureMatchResult(source, MatchClassification.UNMATCHED, None, (), "TEST")


class TeamRepresentationTests(SimpleTestCase):
    def test_diacritic_normalization_is_explainable(self):
        comparison = compare_team_names("Brattvag", "Brattvåg")
        self.assertTrue(comparison.diacritic_insensitive_exact)
        self.assertEqual(comparison.safe_rule, "DIACRITIC_ONLY")

    def test_club_designator_is_low_information_only_at_edge(self):
        self.assertEqual(
            compare_team_names("APS Zakynthos", "Zakynthos").safe_rule,
            "CLUB_DESIGNATOR_VARIANT",
        )
        self.assertEqual(represent_team_name("Racing Club Avellaneda").designator_normalized, "racing club avellaneda")

    def test_women_youth_and_reserve_tags_are_preserved(self):
        self.assertIn(StructuralTag.WOMEN, represent_team_name("Roma (W)").structural_tags)
        self.assertIn("YOUTH_U21", represent_team_name("Club Leon U-21").structural_tags)
        self.assertIn(StructuralTag.B_TEAM, represent_team_name("Barcelona B").structural_tags)
        self.assertIn(StructuralTag.SECOND_TEAM, represent_team_name("Bayern Munich II").structural_tags)

    def test_structural_mismatch_overrides_lexical_identity(self):
        pairs = (
            ("Manchester United", "Manchester United U21"),
            ("Roma", "Roma W"),
            ("Barcelona", "Barcelona B"),
            ("Bayern Munich", "Bayern Munich II"),
            ("Arsenal", "Arsenal Women"),
        )
        for left, right in pairs:
            with self.subTest(left=left, right=right):
                self.assertFalse(compare_team_names(left, right).structural_compatible)

    def test_equivalent_explicit_structural_labels_are_safe(self):
        self.assertEqual(
            compare_team_names("UJ Krakow (W)", "FC UJ Krakow Women").safe_rule,
            "WOMEN_LABEL_EQUIVALENCE",
        )
        self.assertEqual(
            compare_team_names("Paksi II", "Paksi SE II").safe_rule,
            "RESERVE_LABEL_EQUIVALENCE",
        )
        self.assertTrue(compare_team_names("Albacete B", "Albacete II").structural_compatible)
        self.assertEqual(
            compare_team_names("Albacete B", "Albacete II").safe_rule,
            "RESERVE_LABEL_EQUIVALENCE",
        )


class TeamSimulationTests(SimpleTestCase):
    def test_opponent_assists_abbreviation_only_inside_competition_gate(self):
        source = event(home_name="ABC", away_name="Exact Opponent")
        target = fixture(home_name="Alpha Beta Club")
        auditor = TeamEntityResolutionAuditor([target])
        baseline = [unmatched(source)]
        ungated, _details, _safety = auditor._match_safe_rules(
            [source], {source.source_event_id: [target]}, baseline, set()
        )
        gated, details, _safety = auditor._match_safe_rules(
            [source], {source.source_event_id: [target]}, baseline, {"champ"}
        )
        self.assertEqual(ungated[0].classification, MatchClassification.UNMATCHED)
        self.assertEqual(gated[0].classification, MatchClassification.MATCHED_HIGH_CONFIDENCE)
        self.assertEqual(details[source.source_event_id]["primary_rule"], "ABBREVIATION_WITH_CONTEXT")

    def test_competition_gate_reduces_candidates_without_bypassing_team_identity(self):
        source = event()
        right = fixture(1)
        duplicate = fixture(2, api_league_id="322", country_name="Jamaica", country_code="JM")
        auditor = TeamEntityResolutionAuditor([right, duplicate])
        baseline = [unmatched(source)]
        ungated, _details, _safety = auditor._match_safe_rules(
            [source], {source.source_event_id: [right, duplicate]}, baseline, set()
        )
        gated, _details, _safety = auditor._match_safe_rules(
            [source], {source.source_event_id: [right]}, baseline, {"champ"}
        )
        self.assertEqual(ungated[0].classification, MatchClassification.AMBIGUOUS)
        self.assertEqual(gated[0].classification, MatchClassification.MATCHED_HIGH_CONFIDENCE)

        wrong = fixture(3, home_name="Unrelated Team")
        rejected, _details, _safety = auditor._match_safe_rules(
            [source], {source.source_event_id: [wrong]}, baseline, {"champ"}
        )
        self.assertEqual(rejected[0].classification, MatchClassification.UNMATCHED)

    def test_b_team_to_second_team_equivalence_requires_competition_context(self):
        source = event(home_name="Albacete B")
        target = fixture(home_name="Albacete II")
        auditor = TeamEntityResolutionAuditor([target])
        baseline = [unmatched(source)]
        ungated, _details, _safety = auditor._match_safe_rules(
            [source], {source.source_event_id: [target]}, baseline, set()
        )
        gated, details, _safety = auditor._match_safe_rules(
            [source], {source.source_event_id: [target]}, baseline, {"champ"}
        )
        self.assertEqual(ungated[0].classification, MatchClassification.UNMATCHED)
        self.assertEqual(gated[0].classification, MatchClassification.MATCHED_HIGH_CONFIDENCE)
        self.assertEqual(details[source.source_event_id]["side_rules"][0], "RESERVE_LABEL_EQUIVALENCE")

    def test_competition_family_only_reduces_candidate_set(self):
        source = event(source_champ_id="serie-d")
        in_family = fixture(1, api_league_id="430")
        outside = fixture(2, api_league_id="999")
        family = {
            "serie-d": {
                "classification": "ONE_TO_MANY_COMPETITION_FAMILY",
                "api_league_ids": frozenset({"430", "431"}),
                "family_keys": frozenset({"serie d"}),
            }
        }
        sets = TeamEntityResolutionAuditor._family_fixture_sets(
            [source], {source.source_event_id: [in_family, outside]}, family
        )
        self.assertEqual(sets[source.source_event_id], [in_family])

    def test_same_league_name_across_countries_is_not_a_family(self):
        rows = [
            {
                "classification": "CONFLICTING_COMPETITION_MAP",
                "beton_champ_id": "x",
                "beton_champ_name": "Premier League",
                "api_league_id": "39",
                "api_country": "England",
                "support_count": 2,
                "safety_issues": ["MULTIPLE_API_LEAGUE_TARGETS"],
            },
            {
                "classification": "CONFLICTING_COMPETITION_MAP",
                "beton_champ_id": "x",
                "beton_champ_name": "Premier League",
                "api_league_id": "322",
                "api_country": "Jamaica",
                "support_count": 2,
                "safety_issues": ["MULTIPLE_API_LEAGUE_TARGETS"],
            },
        ]
        self.assertEqual(TeamEntityResolutionAuditor._competition_families(rows), {})

    def test_generic_rule_and_source_alias_are_classified_separately(self):
        rows = [
            {
                "confidence_class": "HIGH_CONFIDENCE_ALIAS_CANDIDATE",
                "beton_name": "Brattvag",
                "api_football_name": "Brattvåg",
                "beton_competitor_id": "b1",
            },
            {
                "confidence_class": "HIGH_CONFIDENCE_ALIAS_CANDIDATE",
                "beton_name": "Aduana FC",
                "api_football_name": "Aduana Stars",
                "beton_competitor_id": "b2",
            },
        ]
        report = TeamEntityResolutionAuditor._classify_existing_aliases(rows)
        self.assertEqual(report["counts"]["GENERIC_RULE_RESOLVABLE"], 1)
        self.assertEqual(report["counts"]["PROPOSED_SOURCE_TEAM_ALIAS"], 1)


class TeamAuditOfflineCommandTests(SimpleTestCase):
    @patch("requests.sessions.Session.get", side_effect=AssertionError("network forbidden"))
    @patch(
        "data_collector.management.commands.audit_beton_altenar.Command._load_api_fixtures",
        return_value=[],
    )
    def test_command_performs_zero_http_and_no_database_writes(self, _fixtures, get):
        payload = json.loads(SAMPLE.read_text(encoding="utf-8"))
        with TemporaryDirectory() as cache_dir:
            client = BetonAltenarClient(request_budget=1, cache_dir=cache_dir)
            provider = BetonAltenarOddsProvider(
                client, timezone_name=settings.TIME_ZONE, culture="en-GB"
            )
            today = datetime.now(provider.zone).date()
            path = client._cache_path(provider.ENDPOINT, provider._params(1, today))
            path.write_text(json.dumps({"cached_at": 0, "payload": payload}), encoding="utf-8")
            output = StringIO()
            call_command(
                "audit_beton_team_resolution",
                culture="en-GB",
                cache_dir=cache_dir,
                examples=0,
                stdout=output,
            )
        get.assert_not_called()
        self.assertIn("external HTTP requests: 0", output.getvalue())
        self.assertIn("database writes: 0", output.getvalue())
        self.assertIn("production matcher modifications: 0", output.getvalue())
