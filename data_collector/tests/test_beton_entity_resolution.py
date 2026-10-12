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
from data_collector.beton_altenar.entity_resolution import (
    EntityResolutionAuditor,
    compare_names,
)
from data_collector.beton_altenar.matcher import BetonFixtureMatcher, FixtureCandidate
from data_collector.beton_altenar.parser import BetonAltenarParser
from data_collector.beton_altenar.provider import BetonAltenarOddsProvider
from data_collector.beton_altenar.types import NormalizedEvent


SAMPLE = Path(__file__).parent / "fixtures" / "beton_altenar_sample.json"
KICKOFF = datetime(2026, 10, 4, 15, tzinfo=timezone.utc)


def event(**overrides):
    values = {
        "source_event_id": "e1",
        "source_ext_id": "x1",
        "kickoff": KICKOFF,
        "source_category_id": "c1",
        "source_champ_id": "l1",
        "home_source_competitor_id": "b-home",
        "away_source_competitor_id": "b-away",
        "home_name": "PFK Beroe Stara Zagora",
        "away_name": "Yantra Gabrovo",
        "source_event_status": 0,
        "raw_market_ids": (),
        "markets": (),
        "raw_competitor_ids": ("b-home", "b-away"),
        "source_category_name": "Bulgaria",
        "source_champ_name": "Second League",
        "source_event_name": "PFK Beroe Stara Zagora vs. Yantra Gabrovo",
        "team_order_verified": True,
    }
    values.update(overrides)
    return NormalizedEvent(**values)


def fixture(**overrides):
    values = {
        "match_id": 1,
        "api_football_fixture_id": "fixture-1",
        "kickoff": KICKOFF,
        "home_name": "Beroe",
        "away_name": "Yantra Gabrovo",
        "league_name": "Second League",
        "country_name": "Bulgaria",
        "home_api_team_id": "api-home",
        "away_api_team_id": "api-away",
        "api_league_id": "api-league",
    }
    values.update(overrides)
    return FixtureCandidate(**values)


class NameEvidenceTests(SimpleTestCase):
    def test_prefix_suffix_stage_is_diagnostic_only(self):
        evidence = compare_names("FC Example", "Example")
        self.assertFalse(evidence.punctuation_equal)
        self.assertTrue(evidence.football_equal)
        self.assertTrue(evidence.structure_compatible)

    def test_gender_youth_and_reserve_are_preserved(self):
        self.assertFalse(compare_names("Example Women", "Example").gender_compatible)
        self.assertFalse(compare_names("Example U21", "Example U19").youth_compatible)
        self.assertFalse(compare_names("Example B", "Example").reserve_compatible)


class EntityResolutionAuditorTests(SimpleTestCase):
    def test_safe_alias_requires_exact_opponent_and_context(self):
        events = [event()]
        fixtures = [fixture()]
        baseline = BetonFixtureMatcher().match_all(events, fixtures)
        report = EntityResolutionAuditor(fixtures).audit(events, baseline)
        high = [
            row for row in report["team_aliases"]
            if row["confidence_class"] == "HIGH_CONFIDENCE_ALIAS_CANDIDATE"
        ]
        self.assertEqual(len(high), 1)
        self.assertEqual(high[0]["beton_competitor_id"], "b-home")
        self.assertEqual(high[0]["api_football_team_id"], "api-home")
        self.assertEqual(report["simulation"]["additional_matched"], 1)
        self.assertEqual(report["simulation"]["aliases_required"], 1)

    def test_gender_mismatch_rejects_alias(self):
        events = [event(home_name="Beroe Women")]
        fixtures = [fixture()]
        report = EntityResolutionAuditor(fixtures).audit(events)
        self.assertEqual(report["team_aliases"], [])
        self.assertEqual(report["simulation"]["additional_matched"], 0)
        self.assertEqual(report["reason_buckets"], {"WOMEN_LABEL_VARIANT": 1})

    def test_no_time_candidate_is_bucketed_without_alias(self):
        events = [event()]
        fixtures = [fixture(kickoff=datetime(2026, 10, 4, 16, tzinfo=timezone.utc))]
        report = EntityResolutionAuditor(fixtures).audit(events)
        self.assertEqual(report["reason_buckets"], {"NO_TIME_CANDIDATE": 1})
        self.assertEqual(report["team_aliases"], [])


class OfflineCommandTests(SimpleTestCase):
    @patch("requests.sessions.Session.get")
    @patch(
        "data_collector.management.commands.audit_beton_altenar.Command._load_api_fixtures",
        return_value=[],
    )
    def test_command_reads_cache_without_network(self, _fixtures, get):
        payload = json.loads(SAMPLE.read_text(encoding="utf-8"))
        with TemporaryDirectory() as cache_dir:
            client = BetonAltenarClient(request_budget=1, cache_dir=cache_dir)
            provider = BetonAltenarOddsProvider(
                client,
                timezone_name=settings.TIME_ZONE,
                culture="en-GB",
            )
            today = datetime.now(provider.zone).date()
            path = client._cache_path(provider.ENDPOINT, provider._params(1, today))
            path.write_text(json.dumps({"cached_at": 0, "payload": payload}), encoding="utf-8")
            output = StringIO()
            call_command(
                "audit_beton_entity_resolution",
                culture="en-GB",
                cache_dir=cache_dir,
                examples=0,
                stdout=output,
            )
        get.assert_not_called()
        self.assertIn("external HTTP requests: 0", output.getvalue())
