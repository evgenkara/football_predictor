from __future__ import annotations

import json

from datetime import datetime, timedelta, timezone
from io import StringIO
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from django.conf import settings
from django.core.management import call_command
from django.test import SimpleTestCase

from data_collector.beton_altenar.client import BetonAltenarClient
from data_collector.beton_altenar.competition_resolution import (
    CompetitionResolutionAuditor,
    competition_structure_compatible,
    match_with_fixture_sets,
)
from data_collector.beton_altenar.entity_resolution import EntityResolutionAuditor
from data_collector.beton_altenar.matcher import (
    BetonFixtureMatcher,
    FixtureCandidate,
    FixtureMatchResult,
    MatchClassification,
)
from data_collector.beton_altenar.provider import BetonAltenarOddsProvider
from data_collector.beton_altenar.types import NormalizedEvent


KICKOFF = datetime(2026, 10, 4, 15, tzinfo=timezone.utc)
SAMPLE = Path(__file__).parent / "fixtures" / "beton_altenar_sample.json"


def event(identifier="e1", **overrides):
    values = {
        "source_event_id": identifier,
        "source_ext_id": f"x-{identifier}",
        "kickoff": KICKOFF,
        "source_category_id": "cat-eng",
        "source_champ_id": "champ-1",
        "home_source_competitor_id": f"b-home-{identifier}",
        "away_source_competitor_id": f"b-away-{identifier}",
        "home_name": f"Home {identifier}",
        "away_name": f"Away {identifier}",
        "source_event_status": 0,
        "raw_market_ids": (),
        "markets": (),
        "raw_competitor_ids": (f"b-home-{identifier}", f"b-away-{identifier}"),
        "source_category_name": "England",
        "source_category_iso": "GB",
        "source_champ_name": "Premier League",
        "source_event_name": f"Home {identifier} vs. Away {identifier}",
        "team_order_verified": True,
    }
    values.update(overrides)
    return NormalizedEvent(**values)


def fixture(identifier=1, **overrides):
    values = {
        "match_id": identifier,
        "api_football_fixture_id": f"fixture-{identifier}",
        "kickoff": KICKOFF,
        "home_name": f"Home e{identifier}",
        "away_name": f"Away e{identifier}",
        "league_name": "Premier League",
        "country_code": "GB",
        "country_name": "England",
        "home_api_team_id": f"api-home-{identifier}",
        "away_api_team_id": f"api-away-{identifier}",
        "api_league_id": "39",
        "api_season": 2026,
        "league_type": "League",
    }
    values.update(overrides)
    return FixtureCandidate(**values)


def matched(source_event, target_fixture):
    return FixtureMatchResult(
        source_event,
        MatchClassification.MATCHED_HIGH_CONFIDENCE,
        target_fixture,
        (),
        "TEST_MATCH",
    )


class CompetitionMappingTests(SimpleTestCase):
    def audit_with_baseline(self, events, fixtures, baseline):
        entity = EntityResolutionAuditor(fixtures).audit(events, baseline)
        return CompetitionResolutionAuditor(fixtures).audit(events, baseline, entity)

    def test_repeated_consistent_mapping_is_high_confidence(self):
        events = [event("e1"), event("e2", kickoff=KICKOFF + timedelta(hours=1))]
        fixtures = [fixture(1), fixture(2, kickoff=KICKOFF + timedelta(hours=1))]
        report = self.audit_with_baseline(events, fixtures, [
            matched(events[0], fixtures[0]), matched(events[1], fixtures[1]),
        ])
        high = [row for row in report["competition_maps"] if row["classification"] == "HIGH_CONFIDENCE_COMPETITION_MAP"]
        self.assertEqual(len(high), 1)
        self.assertEqual(high[0]["support_count"], 2)
        self.assertEqual(high[0]["contradiction_count"], 0)

    def test_support_one_remains_review(self):
        source, target = event("e1"), fixture(1)
        report = self.audit_with_baseline([source], [target], [matched(source, target)])
        self.assertEqual(report["competition_maps"][0]["classification"], "REVIEW_COMPETITION_MAP")

    def test_conflicting_league_targets_are_rejected(self):
        events = [event("e1"), event("e2", kickoff=KICKOFF + timedelta(hours=1))]
        fixtures = [
            fixture(1),
            fixture(2, kickoff=KICKOFF + timedelta(hours=1), api_league_id="40", league_name="Championship"),
        ]
        report = self.audit_with_baseline(events, fixtures, [
            matched(events[0], fixtures[0]), matched(events[1], fixtures[1]),
        ])
        self.assertFalse(report["high_maps"])
        self.assertEqual(report["competition_map_counts"]["CONFLICTING_COMPETITION_MAP"], 2)

    def test_same_league_name_in_different_countries_does_not_collide(self):
        events = [event("e1"), event("e2", kickoff=KICKOFF + timedelta(hours=1))]
        fixtures = [
            fixture(1),
            fixture(
                2,
                kickoff=KICKOFF + timedelta(hours=1),
                api_league_id="322",
                country_name="Jamaica",
                country_code="JM",
            ),
        ]
        report = self.audit_with_baseline(events, fixtures, [
            matched(events[0], fixtures[0]), matched(events[1], fixtures[1]),
        ])
        self.assertFalse(report["high_maps"])
        self.assertTrue(any("COUNTRY_CONFLICT" in row["safety_issues"] for row in report["competition_maps"]))

    def test_women_and_youth_competitions_must_align(self):
        women = event("e1", source_champ_name="Premier League Women")
        youth = event("e2", source_champ_name="Premier League U21")
        senior = fixture(1)
        self.assertFalse(competition_structure_compatible(women, senior))
        self.assertFalse(competition_structure_compatible(youth, senior))

    def test_competition_group_letter_is_not_a_gender_marker(self):
        source = event("e1", source_champ_name="Italy Serie D")
        target = fixture(1, league_name="Serie D - Girone F")
        self.assertTrue(competition_structure_compatible(source, target))


class CompetitionGateTests(SimpleTestCase):
    def test_competition_gate_reduces_candidates_but_not_team_thresholds(self):
        support_events = [event("e1"), event("e2", kickoff=KICKOFF + timedelta(hours=1))]
        unresolved = event(
            "e3",
            kickoff=KICKOFF + timedelta(hours=2),
            home_name="Completely Different",
            away_name="Still Different",
        )
        target = fixture(
            3,
            kickoff=unresolved.kickoff,
            home_name="Target Home",
            away_name="Target Away",
        )
        distractor = fixture(
            4,
            kickoff=unresolved.kickoff,
            api_league_id="999",
            league_name="Other League",
            country_name="England",
        )
        fixtures = [
            fixture(1), fixture(2, kickoff=KICKOFF + timedelta(hours=1)), target, distractor,
        ]
        events = [*support_events, unresolved]
        baseline = [
            matched(support_events[0], fixtures[0]),
            matched(support_events[1], fixtures[1]),
            FixtureMatchResult(unresolved, MatchClassification.UNMATCHED, None, (), "TEST"),
        ]
        report = CompetitionResolutionAuditor(fixtures).audit(
            events, baseline, EntityResolutionAuditor(fixtures).audit(events, baseline)
        )
        self.assertEqual(report["simulations"]["competition_gate"]["matched"], 2)
        self.assertEqual(report["simulations"]["competition_gate"]["additional_matched"], 0)
        # The unresolved event's gate reduces two candidates to the mapped league's one,
        # but wrong team identity still cannot become a match.
        self.assertGreater(report["simulations"]["competition_gate"]["candidates_removed"], 0)

    def test_wrong_league_mapping_cannot_create_a_match(self):
        source = event("e1", home_name="Right Home", away_name="Right Away")
        wrong = fixture(1, home_name="Wrong Home", away_name="Wrong Away", api_league_id="bad")
        results = match_with_fixture_sets([source], {source.source_event_id: [wrong]})
        self.assertEqual(results[0].classification, MatchClassification.UNMATCHED)

    def test_country_gate_is_separate_and_filters_by_country(self):
        source = event("e1")
        england = fixture(1)
        jamaica = fixture(2, country_name="Jamaica", country_code="JM", api_league_id="322")
        sets, stats = CompetitionResolutionAuditor._country_fixture_sets(
            [source], {source.source_event_id: [england, jamaica]}, high_maps={}
        )
        self.assertEqual(sets[source.source_event_id], [england])
        self.assertEqual(stats["candidates_removed"], 1)


class CompetitionCommandOfflineTests(SimpleTestCase):
    @patch("requests.sessions.Session.get")
    @patch(
        "data_collector.management.commands.audit_beton_altenar.Command._load_api_fixtures",
        return_value=[],
    )
    def test_simulation_performs_zero_http_and_no_database_writes(self, _fixtures, get):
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
                "audit_beton_competition_resolution",
                culture="en-GB",
                cache_dir=cache_dir,
                examples=0,
                stdout=output,
            )
        get.assert_not_called()
        self.assertIn("external HTTP requests: 0", output.getvalue())
        self.assertIn("database writes: 0", output.getvalue())
