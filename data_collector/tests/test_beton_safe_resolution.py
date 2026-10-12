from __future__ import annotations

from datetime import datetime, timedelta, timezone
from decimal import Decimal

from django.test import SimpleTestCase

from data_collector.beton_altenar.matcher import (
    FixtureCandidate,
    MatchClassification,
)
from data_collector.beton_altenar.safe_resolution import resolve_safe_fixtures
from data_collector.beton_altenar.types import (
    NormalizedEvent,
    NormalizedMarket,
    NormalizedSelection,
)


KICKOFF = datetime(2026, 9, 28, tzinfo=timezone.utc)


def complete_1x2(identifier: int) -> NormalizedMarket:
    return NormalizedMarket(
        source_market_id=f"market-{identifier}",
        source_type_id="1",
        market_type="1X2",
        line=None,
        selections=(
            NormalizedSelection(f"home-{identifier}", "HOME", Decimal("2.0"), 0),
            NormalizedSelection(f"draw-{identifier}", "DRAW", Decimal("3.0"), 0),
            NormalizedSelection(f"away-{identifier}", "AWAY", Decimal("4.0"), 0),
        ),
    )


def regression_universe():
    events = []
    fixtures = []
    for index in range(26):
        kickoff = KICKOFF + timedelta(hours=index)
        api_home = f"Home{index}"
        api_away = f"Away{index}"
        recovered = index >= 18
        source_home = f"{api_home} FC" if recovered else api_home
        source_away = f"{api_away} FC" if recovered else api_away
        events.append(NormalizedEvent(
            source_event_id=f"event-{index}",
            source_ext_id=None,
            kickoff=kickoff,
            source_category_id="ua",
            source_champ_id="league",
            home_source_competitor_id=f"beton-home-{index}",
            away_source_competitor_id=f"beton-away-{index}",
            home_name=source_home,
            away_name=source_away,
            source_event_status=0,
            raw_market_ids=(f"market-{index}",),
            markets=(complete_1x2(index),),
            raw_competitor_ids=(f"beton-home-{index}", f"beton-away-{index}"),
            source_category_name="Ukraine",
            source_category_iso="UA",
            source_champ_name="League",
            team_order_verified=True,
        ))
        fixtures.append(FixtureCandidate(
            match_id=1_502_600 + index,
            api_football_fixture_id=f"api-{index}",
            kickoff=kickoff,
            home_name=api_home,
            away_name=api_away,
            league_name="League",
            country_code="UA",
            country_name="Ukraine",
            api_league_id="1",
        ))
    return events, fixtures


class SafeFixtureResolverTests(SimpleTestCase):
    def test_2026_09_28_regression_has_26_canonical_safe_fixtures(self):
        events, fixtures = regression_universe()

        resolution = resolve_safe_fixtures(events, fixtures)

        baseline_ids = {
            row.fixture.match_id
            for row in resolution.baseline_results
            if row.classification == MatchClassification.MATCHED_HIGH_CONFIDENCE
            and row.fixture
        }
        longitudinal_ids = {
            row.fixture.match_id
            for row in resolution.team_report["mode_results"]["safe_resolution"]
            if row.classification == MatchClassification.MATCHED_HIGH_CONFIDENCE
            and row.fixture
        }
        cross_source_ids = set(resolution.safe_fixture_ids)

        self.assertEqual(len(baseline_ids), 18)
        self.assertEqual(len(longitudinal_ids), 26)
        self.assertEqual(cross_source_ids, longitudinal_ids)
        self.assertEqual(len(cross_source_ids), 26)

    def test_recovered_fixtures_retain_deterministic_provenance(self):
        events, fixtures = regression_universe()

        resolution = resolve_safe_fixtures(events, fixtures)
        recovered = [
            row for row in resolution.resolutions
            if row.resolution_stage == "SAFE_RULE"
        ]

        self.assertEqual(len(recovered), 8)
        self.assertTrue(all(
            row.classification == MatchClassification.MATCHED_HIGH_CONFIDENCE
            for row in recovered
        ))
        self.assertTrue(all(
            row.safe_rule == "CLUB_DESIGNATOR_VARIANT" for row in recovered
        ))
        self.assertTrue(all(
            row.provenance.startswith("SAFE_RULE:CLUB_DESIGNATOR_VARIANT")
            for row in recovered
        ))

    def test_alias_assisted_acceptance_is_forbidden(self):
        with self.assertRaisesRegex(ValueError, "shadow-only"):
            resolve_safe_fixtures([], [], include_aliases=True)
