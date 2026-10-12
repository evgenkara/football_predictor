from __future__ import annotations

import json

from collections import Counter
from datetime import date, datetime, timezone
from decimal import Decimal
from io import StringIO
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from django.conf import settings
from django.core.management import call_command
from django.test import SimpleTestCase

from data_collector.beton_altenar.client import BetonAltenarClient
from data_collector.beton_altenar.matcher import (
    CandidateEvidence,
    FixtureCandidate,
    FixtureMatchResult,
    MatchClassification,
)
from data_collector.beton_altenar.provider import BetonAltenarOddsProvider
from data_collector.beton_altenar.target_coverage import (
    TargetUniverse,
    TargetUniverseCoverageAuditor,
    local_day_bounds,
    market_usability,
    reverse_statuses,
)
from data_collector.beton_altenar.types import (
    NormalizedEvent,
    NormalizedMarket,
    NormalizedSelection,
)


KICKOFF = datetime(2026, 9, 27, 15, tzinfo=timezone.utc)
SAMPLE = Path(__file__).parent / "fixtures" / "beton_altenar_sample.json"


def selection(identifier, name, *, active=True, price="2.0"):
    return NormalizedSelection(
        source_odd_id=identifier,
        selection=name,
        decimal_price=Decimal(price) if price is not None else None,
        odd_status=0 if active else 7,
    )


def market(identifier, market_type, selections, *, line=None):
    return NormalizedMarket(
        source_market_id=identifier,
        source_type_id="1",
        market_type=market_type,
        line=Decimal(line) if line else None,
        selections=tuple(selections),
    )


def event(identifier="e1", markets=()):
    return NormalizedEvent(
        source_event_id=identifier,
        source_ext_id=None,
        kickoff=KICKOFF,
        source_category_id="c",
        source_champ_id="l",
        home_source_competitor_id="h",
        away_source_competitor_id="a",
        home_name="Home",
        away_name="Away",
        source_event_status=0,
        raw_market_ids=tuple(row.source_market_id for row in markets),
        markets=tuple(markets),
        raw_competitor_ids=("h", "a"),
        source_category_name="England",
        source_champ_name="Premier League",
        source_event_name="Home vs. Away",
        team_order_verified=True,
    )


def fixture(identifier=1):
    return FixtureCandidate(
        match_id=identifier,
        api_football_fixture_id=str(identifier),
        kickoff=KICKOFF,
        home_name="Home",
        away_name="Away",
        league_name="Premier League",
        country_name="England",
        api_league_id="39",
    )


def result(source, target, classification=MatchClassification.MATCHED_HIGH_CONFIDENCE):
    candidates = ()
    if classification == MatchClassification.AMBIGUOUS:
        candidates = (CandidateEvidence(target, 0, 100, 100, True),)
        target_value = None
    else:
        target_value = target
    return FixtureMatchResult(source, classification, target_value, candidates, "TEST")


class ReverseCoverageTests(SimpleTestCase):
    def test_reverse_denominator_is_target_fixture_count(self):
        statuses = reverse_statuses({1, 2, 3}, [result(event(), fixture(1))])
        self.assertEqual(len(statuses), 3)
        self.assertEqual(Counter(statuses.values())["MATCHED_TO_BETON"], 1)

    def test_same_api_fixture_is_not_counted_twice(self):
        statuses = reverse_statuses(
            {1}, [result(event("e1"), fixture(1)), result(event("e2"), fixture(1))]
        )
        self.assertEqual(statuses[1], "AMBIGUOUS")

    def test_ambiguous_fixture_is_not_matched(self):
        statuses = reverse_statuses(
            {1}, [result(event(), fixture(1), MatchClassification.AMBIGUOUS)]
        )
        self.assertEqual(statuses[1], "AMBIGUOUS")

    def test_universe_filtering_does_not_expand_denominator(self):
        universe = TargetUniverse("CORE", frozenset({2}), "test")
        statuses = reverse_statuses(universe.fixture_ids, [result(event(), fixture(1))])
        self.assertEqual(statuses, {2: "NOT_FOUND"})


class MarketUsabilityTests(SimpleTestCase):
    def test_complete_1x2_is_usable(self):
        audit = market_usability(event(markets=(market("m", "1X2", (
            selection("1", "HOME"), selection("2", "DRAW"), selection("3", "AWAY"),
        )),)))
        self.assertTrue(audit.usable_1x2)
        self.assertTrue(audit.usable_core_markets)

    def test_incomplete_1x2_is_rejected(self):
        audit = market_usability(event(markets=(market("m", "1X2", (
            selection("1", "HOME"), selection("3", "AWAY"),
        )),)))
        self.assertFalse(audit.usable_1x2)

    def test_complete_ou25_and_btts_are_detected(self):
        audit = market_usability(event(markets=(
            market("t", "TOTAL", (selection("o", "OVER"), selection("u", "UNDER")), line="2.5"),
            market("b", "BTTS", (selection("y", "YES"), selection("n", "NO"))),
        )))
        self.assertTrue(audit.usable_ou25)
        self.assertTrue(audit.usable_btts)

    def test_inactive_or_invalid_selection_breaks_completeness(self):
        audit = market_usability(event(markets=(market("m", "1X2", (
            selection("1", "HOME"), selection("2", "DRAW", active=False),
            selection("3", "AWAY", price=None),
        )),)))
        self.assertFalse(audit.usable_1x2)
        self.assertEqual(audit.inactive_odds, 1)
        self.assertEqual(audit.invalid_prices, 1)


class AlignmentAndMarginalTests(SimpleTestCase):
    def test_kyiv_calendar_day_uses_timezone_aware_bounds(self):
        start, end = local_day_bounds(date(2026, 9, 27), "Europe/Kiev")
        self.assertEqual(start.isoformat(), "2026-09-26T21:00:00+00:00")
        self.assertEqual(end.isoformat(), "2026-09-27T21:00:00+00:00")
        winter_start, _ = local_day_bounds(date(2026, 12, 27), "Europe/Kiev")
        self.assertEqual(winter_start.isoformat(), "2026-12-26T22:00:00+00:00")

    def test_alias_marginal_counts_only_new_target_match(self):
        target = fixture(1)
        auditor = TargetUniverseCoverageAuditor([target])
        universes = [
            TargetUniverse("API_FOOTBALL_TODAY_ALL", frozenset({1}), "all"),
            TargetUniverse("CORE_PRODUCT_UNIVERSE", frozenset({1}), "core"),
        ]
        team_report = {
            "true_alias_candidates": [{"beton_competitor_id": "b"}],
            "mode_details": {
                "safe_resolution_plus_aliases": {
                    "e1": {"fixture": target, "aliases_used": ("b",)},
                },
            },
            "alias_review": {"rows": [{
                "beton_competitor_id": "b", "beton_name": "Source",
                "api_football_team_id": "9", "api_football_name": "Target",
                "support_count": 1, "conflict_count": 0, "event_evidence": [],
            }]},
        }
        value = auditor._alias_value(
            universes,
            team_report,
            {
                "safe_resolution": {1: "NOT_FOUND"},
                "safe_resolution_plus_aliases": {1: "MATCHED_TO_BETON"},
            },
        )
        self.assertEqual(value["target_fixtures_recovered"], 1)
        self.assertEqual(value["aliases_affecting_product_universes"], 1)
        self.assertEqual(value["prioritized"][0]["recommendation"], "REVIEW_FIRST")

    def test_friendlies_and_top_league_segments_are_explicit(self):
        friendly = fixture(1)
        friendly = FixtureCandidate(**{
            **friendly.__dict__, "league_name": "Friendlies", "country_name": "World",
        })
        premier = fixture(2)
        self.assertIn("friendlies", TargetUniverseCoverageAuditor._fixture_segments(friendly))
        self.assertIn("international", TargetUniverseCoverageAuditor._fixture_segments(friendly))
        self.assertIn("top_domestic_leagues", TargetUniverseCoverageAuditor._fixture_segments(premier))


class TargetCoverageOfflineCommandTests(SimpleTestCase):
    @patch("requests.sessions.Session.get", side_effect=AssertionError("network forbidden"))
    @patch(
        "data_collector.management.commands.audit_beton_target_coverage.Command._load_universes",
        return_value=([TargetUniverse("API_FOOTBALL_TODAY_ALL", frozenset(), "test")], {}),
    )
    @patch(
        "data_collector.management.commands.audit_beton_altenar.Command._load_api_fixtures",
        return_value=[],
    )
    def test_command_is_offline_and_read_only(self, _fixtures, _universes, get):
        payload = json.loads(SAMPLE.read_text(encoding="utf-8"))
        with TemporaryDirectory() as cache_dir:
            client = BetonAltenarClient(request_budget=1, cache_dir=cache_dir)
            provider = BetonAltenarOddsProvider(
                client, timezone_name=settings.TIME_ZONE, culture="en-GB"
            )
            today = datetime.now(provider.zone).date()
            path = client._cache_path(provider.ENDPOINT, provider._params(1, today))
            path.write_text(json.dumps({
                "cached_at": datetime.now(timezone.utc).timestamp(), "payload": payload,
            }), encoding="utf-8")
            output = StringIO()
            call_command(
                "audit_beton_target_coverage", culture="en-GB", cache_dir=cache_dir,
                examples=0, league_limit=0, stdout=output,
            )
        get.assert_not_called()
        self.assertIn("external requests: 0", output.getvalue())
        self.assertIn("database writes: 0", output.getvalue())
