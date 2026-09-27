from __future__ import annotations

import json

from datetime import date, datetime, timezone
from decimal import Decimal
from io import StringIO
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import Mock, patch

import requests

from django.core.management import call_command
from django.test import SimpleTestCase

from data_collector.beton_altenar.client import (
    BetonAccessStopped,
    BetonAltenarClient,
    BetonRequestBudgetExceeded,
)
from data_collector.beton_altenar.matcher import (
    BetonFixtureMatcher,
    FixtureCandidate,
    MatchClassification,
)
from data_collector.beton_altenar.parser import BetonAltenarParser, deduplicate_events
from data_collector.beton_altenar.provider import BetonAltenarOddsProvider
from data_collector.beton_altenar.types import NormalizedEvent


FIXTURE = Path(__file__).parent / "fixtures" / "beton_altenar_sample.json"


class FakeResponse:
    def __init__(self, status_code=200, payload=None, headers=None):
        self.status_code = status_code
        self._payload = payload if payload is not None else {"events": []}
        self.headers = headers or {}

    def json(self):
        return self._payload


def event(**overrides):
    values = {
        "source_event_id": "e1",
        "source_ext_id": "x1",
        "kickoff": datetime(2026, 10, 4, 15, tzinfo=timezone.utc),
        "source_category_id": "1",
        "source_champ_id": "10",
        "home_source_competitor_id": "101",
        "away_source_competitor_id": "102",
        "home_name": "Dynamo Kyiv",
        "away_name": "Shakhtar Donetsk",
        "source_event_status": 0,
        "raw_market_ids": (),
        "markets": (),
        "raw_competitor_ids": ("101", "102"),
        "source_event_name": "Dynamo Kyiv vs. Shakhtar Donetsk",
        "team_order_verified": True,
    }
    values.update(overrides)
    return NormalizedEvent(**values)


def fixture(match_id=1, **overrides):
    values = {
        "match_id": match_id,
        "api_football_fixture_id": str(9000 + match_id),
        "kickoff": datetime(2026, 10, 4, 15, tzinfo=timezone.utc),
        "home_name": "Dynamo Kyiv",
        "away_name": "Shakhtar Donetsk",
        "league_name": "Premier League",
    }
    values.update(overrides)
    return FixtureCandidate(**values)


class BetonParserTests(SimpleTestCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.payload = json.loads(FIXTURE.read_text(encoding="utf-8"))
        cls.result = BetonAltenarParser().normalize_response(cls.payload)

    def test_response_linkage_and_team_order(self):
        first = self.result.events[0]
        self.assertEqual(first.source_event_id, "1001")
        self.assertEqual(first.raw_market_ids, ("201", "202", "203", "204", "205"))
        self.assertEqual([market.source_market_id for market in first.markets], list(first.raw_market_ids))
        self.assertEqual(first.home_source_competitor_id, "101")
        self.assertEqual(first.away_source_competitor_id, "102")
        self.assertTrue(first.team_order_verified)

    def test_unverified_order_preserves_raw_order_without_assigning_sides(self):
        payload = json.loads(FIXTURE.read_text(encoding="utf-8"))
        payload["events"][0]["name"] = "Dynamo Kyiv - Shakhtar Donetsk"
        parsed = BetonAltenarParser().normalize_response(payload).events[0]
        self.assertFalse(parsed.team_order_verified)
        self.assertIsNone(parsed.home_name)
        self.assertIsNone(parsed.away_name)
        self.assertEqual(parsed.raw_competitor_ids, ("101", "102"))
        self.assertEqual(parsed.raw_competitor_names, ("Dynamo Kyiv", "Shakhtar Donetsk"))

    def test_1x2_linkage_and_selections(self):
        market = self.result.events[0].markets[0]
        self.assertEqual(market.market_type, "1X2")
        self.assertEqual([selection.selection for selection in market.selections], ["HOME", "DRAW", "AWAY"])
        self.assertEqual([selection.source_odd_id for selection in market.selections], ["301", "302", "303"])

    def test_totals_preserve_lines_and_selections(self):
        markets = [
            market for parsed_event in self.result.events for market in parsed_event.markets
            if market.market_type == "TOTAL"
        ]
        self.assertEqual([market.line for market in markets], [Decimal("2.5"), Decimal("3.5")])
        self.assertEqual([selection.selection for selection in markets[0].selections], ["OVER", "UNDER"])

    def test_btts_double_chance_and_dnb(self):
        by_type = {market.market_type: market for market in self.result.events[0].markets}
        self.assertEqual([row.selection for row in by_type["BTTS"].selections], ["YES", "NO"])
        self.assertEqual(
            [row.selection for row in by_type["DOUBLE_CHANCE"].selections], ["1X", "12", "X2"]
        )
        self.assertEqual([row.selection for row in by_type["DNB"].selections], ["HOME", "AWAY"])

    def test_status_invalid_price_and_unknown_ids_are_audited(self):
        inactive = self.result.events[2].markets[0].selections
        self.assertFalse(inactive[0].usable)
        self.assertEqual(inactive[0].odd_status, 7)
        self.assertIsNone(inactive[1].decimal_price)
        self.assertIsNone(inactive[2].decimal_price)
        self.assertEqual(self.result.diagnostics.invalid_prices, 2)
        self.assertEqual(self.result.diagnostics.odd_status_values, {"0": 16, "7": 2})
        self.assertEqual(self.result.diagnostics.unknown_market_type_ids, {"999": 1})
        self.assertEqual(self.result.diagnostics.unknown_odd_type_ids, {"888": 1})

    def test_deduplication_keeps_latest_event(self):
        newer = event(home_name="Dynamo Kyiv New")
        unique, duplicates = deduplicate_events([(event(),), (newer,)])
        self.assertEqual(duplicates, 1)
        self.assertEqual(len(unique), 1)
        self.assertEqual(unique[0].home_name, "Dynamo Kyiv New")


class BetonProviderTests(SimpleTestCase):
    def setUp(self):
        client = BetonAltenarClient(
            request_budget=1,
            session=Mock(),
            sleep=lambda _seconds: None,
            random_uniform=lambda _low, _high: 2,
        )
        self.provider = BetonAltenarOddsProvider(client, timezone_name="Europe/Kyiv")

    def test_future_date_uses_timezone_rules_in_summer(self):
        params = self.provider.date_params(date(2026, 10, 4))
        self.assertEqual(params["timezoneOffset"], -180)
        self.assertEqual(params["startDate"], "2026-10-03T21:00:00.000Z")

    def test_future_date_uses_timezone_rules_in_winter(self):
        params = self.provider.date_params(date(2026, 1, 15))
        self.assertEqual(params["timezoneOffset"], -120)
        self.assertEqual(params["startDate"], "2026-01-14T22:00:00.000Z")

    def test_default_culture_remains_ukrainian(self):
        params = self.provider.date_params(date(2026, 10, 4))
        self.assertEqual(params["culture"], "uk-UA")

    def test_english_culture_changes_only_culture(self):
        english = BetonAltenarOddsProvider(
            self.provider.client,
            timezone_name="Europe/Kyiv",
            culture="en-GB",
        )
        target = date(2026, 10, 4)
        ukrainian_params = self.provider.date_params(target)
        english_params = english.date_params(target)
        self.assertEqual(english_params["culture"], "en-GB")
        self.assertEqual(
            {key: value for key, value in english_params.items() if key != "culture"},
            {key: value for key, value in ukrainian_params.items() if key != "culture"},
        )


class BetonMatcherTests(SimpleTestCase):
    def test_exact_unique_match_is_high_confidence(self):
        result = BetonFixtureMatcher().match(event(), [fixture()])
        self.assertEqual(result.classification, MatchClassification.MATCHED_HIGH_CONFIDENCE)
        self.assertEqual(result.fixture.match_id, 1)
        self.assertEqual(result.candidates[0].kickoff_delta_seconds, 0)

    def test_two_plausible_fixtures_are_ambiguous(self):
        result = BetonFixtureMatcher().match(event(), [fixture(1), fixture(2)])
        self.assertEqual(result.classification, MatchClassification.AMBIGUOUS)
        self.assertIsNone(result.fixture)

    def test_no_credible_fixture_is_unmatched(self):
        result = BetonFixtureMatcher().match(
            event(), [fixture(home_name="Barcelona", away_name="Real Madrid")]
        )
        self.assertEqual(result.classification, MatchClassification.UNMATCHED)

    def test_gender_youth_and_reserve_markers_cannot_cross_match(self):
        matcher = BetonFixtureMatcher()
        incompatible = [
            fixture(home_name="Dynamo Kyiv Women"),
            fixture(home_name="Dynamo Kyiv U21"),
            fixture(home_name="Dynamo Kyiv B"),
        ]
        for candidate in incompatible:
            with self.subTest(candidate=candidate.home_name):
                self.assertEqual(
                    matcher.match(event(), [candidate]).classification,
                    MatchClassification.UNMATCHED,
                )

    def test_unverified_competitor_order_is_never_matched(self):
        result = BetonFixtureMatcher().match(event(team_order_verified=False), [fixture()])
        self.assertEqual(result.classification, MatchClassification.UNMATCHED)
        self.assertEqual(result.reason, "UNVERIFIED_TEAM_ORDER")


class BetonClientSafetyTests(SimpleTestCase):
    def make_client(self, responses, budget=2, max_retries=0, sleep=None):
        session = Mock()
        session.headers = {}
        session.get.side_effect = responses
        return BetonAltenarClient(
            request_budget=budget,
            session=session,
            max_retries=max_retries,
            sleep=sleep or (lambda _seconds: None),
            random_uniform=lambda _low, _high: 2,
        ), session

    def test_request_budget_blocks_locally(self):
        client, session = self.make_client([FakeResponse()], budget=1)
        client.get_json("/one", {}, endpoint_type="one", use_cache=False)
        with self.assertRaises(BetonRequestBudgetExceeded):
            client.get_json("/two", {}, endpoint_type="two", use_cache=False)
        self.assertEqual(session.get.call_count, 1)

    def test_short_lived_cache_prevents_a_repeat_request(self):
        with TemporaryDirectory() as cache_dir:
            client, session = self.make_client([FakeResponse(payload={"events": []})], budget=2)
            client.cache_dir = Path(cache_dir)
            first = client.get_json("/one", {"couponType": 1}, endpoint_type="today")
            second = client.get_json("/one", {"couponType": 1}, endpoint_type="today")
        self.assertFalse(first.cache_hit)
        self.assertTrue(second.cache_hit)
        self.assertEqual(session.get.call_count, 1)
        self.assertEqual(client.request_count, 1)
        self.assertNotIn("Authorization", client.session.headers)

    def test_403_stops_all_further_requests_without_retry(self):
        client, session = self.make_client(
            [FakeResponse(403, headers={"Retry-After": "60"}), FakeResponse()], budget=2
        )
        with self.assertRaisesRegex(BetonAccessStopped, "Stopping all further requests"):
            client.get_json("/one", {}, endpoint_type="one", use_cache=False)
        with self.assertRaises(BetonAccessStopped):
            client.get_json("/two", {}, endpoint_type="two", use_cache=False)
        self.assertEqual(session.get.call_count, 1)
        self.assertEqual(client.records[0].retry_after, "60")

    def test_429_stops_without_retry(self):
        client, session = self.make_client([FakeResponse(429)], budget=2)
        with self.assertRaises(BetonAccessStopped):
            client.get_json("/one", {}, endpoint_type="one", use_cache=False)
        self.assertEqual(session.get.call_count, 1)

    def test_timeout_gets_at_most_one_paced_retry(self):
        sleeps = []
        client, session = self.make_client(
            [requests.Timeout(), FakeResponse()], budget=2, max_retries=1, sleep=sleeps.append
        )
        result = client.get_json("/one", {}, endpoint_type="one", use_cache=False)
        self.assertEqual(result.http_status, 200)
        self.assertEqual(session.get.call_count, 2)
        self.assertEqual(sleeps, [2])

    def test_dns_style_connection_error_is_not_retried(self):
        client, session = self.make_client(
            [requests.ConnectionError("name resolution failed"), FakeResponse()],
            budget=2,
            max_retries=1,
        )
        with self.assertRaisesRegex(Exception, "BETON network error"):
            client.get_json("/one", {}, endpoint_type="one", use_cache=False)
        self.assertEqual(session.get.call_count, 1)

    def test_5xx_gets_at_most_one_paced_retry(self):
        sleeps = []
        client, session = self.make_client(
            [FakeResponse(503), FakeResponse()], budget=2, max_retries=1, sleep=sleeps.append
        )
        result = client.get_json("/one", {}, endpoint_type="one", use_cache=False)
        self.assertEqual(result.http_status, 200)
        self.assertEqual(session.get.call_count, 2)
        self.assertEqual(sleeps, [2])

    @patch("data_collector.management.commands.audit_beton_altenar.Command._load_api_fixtures", return_value=[])
    @patch("requests.sessions.Session.get")
    def test_default_command_makes_zero_network_requests(self, get, _fixtures):
        output = StringIO()
        call_command("audit_beton_altenar", stdout=output)
        get.assert_not_called()
        self.assertIn("live_http: no", output.getvalue())
        self.assertIn("external requests: 0", output.getvalue())
