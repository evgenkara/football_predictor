"""Regression: real provider odds, never modeled odds, and safe cutoffs."""
from datetime import timedelta
from decimal import Decimal

from django.test import TestCase
from django.utils import timezone

from football.models import Match, Season, Team, Tournament
from predictions.models import CanonicalOddsQuote
from predictions.services.public_market_consensus import public_market_consensus


class PublicMarketConsensusTests(TestCase):
    def setUp(self):
        self.now = timezone.now().replace(microsecond=0)
        league = Tournament.objects.create(name="Public odds tests")
        season = Season.objects.create(tournament=league, name="2026")
        home = Team.objects.create(name="Odds Test Home")
        away = Team.objects.create(name="Odds Test Away")
        self.match = Match.objects.create(
            tournament=league, season=season, home_team=home,
            away_team=away, start_timestamp=self.now + timedelta(hours=7),
            status="scheduled",
        )

    def book(self, provider, bookmaker, market="RESULT_1X2", selections=None,
             captured_at=None, key=None, line=None):
        if selections is None:
            selections = {"HOME": "1.80", "DRAW": "3.40", "AWAY": "4.20"}
        captured_at = captured_at or self.now - timedelta(hours=1)
        key = key or f"{provider}:{bookmaker}:{market}:{captured_at.isoformat()}"
        for selection, odd in selections.items():
            CanonicalOddsQuote.objects.create(
                match=self.match, provider=provider, bookmaker=bookmaker,
                snapshot_label="M20_T6", period="FULL_TIME",
                market_family=market, team_scope="NONE",
                line=line, selection=selection,
                decimal_odds=Decimal(odd), source_market_id="FT",
                captured_at=captured_at, source_snapshot_key=key,
                source_event_id="fixture-1", source_provenance={"secret": "DO_NOT_EXPORT"},
                normalizer_version="canonical_v2",
            )

    def test_two_independent_bookmakers_build_margin_removed_1x2(self):
        self.book("api_football", "8")
        self.book("api_football", "11", selections={
            "HOME": "1.90", "DRAW": "3.30", "AWAY": "4.00",
        })
        report = public_market_consensus(self.match, as_of=self.now)
        outcome = report["1X2"]
        self.assertEqual(set(outcome["probabilities"]), {"HOME", "DRAW", "AWAY"})
        self.assertAlmostEqual(sum(outcome["probabilities"].values()), 1)
        self.assertEqual(outcome["bookmaker_count"], 2)
        self.assertEqual(outcome["providers"], ["api_football"])
        self.assertNotIn("BTTS", report)
        self.assertNotIn("OU25", report)

    def test_btts_and_total_2_5_can_come_from_different_providers(self):
        for provider, bookmaker in (("propline", "P1"), ("the_odds_api", "P2")):
            self.book(provider, bookmaker, market="BTTS",
                      selections={"YES": "1.95", "NO": "1.85"})
            self.book(provider, bookmaker, market="TOTALS",
                      line=Decimal("2.5"), selections={"OVER": "1.96", "UNDER": "1.87"})
        outcome = public_market_consensus(self.match, as_of=self.now)
        self.assertEqual(set(outcome), {"BTTS", "OU25"})
        self.assertAlmostEqual(sum(outcome["BTTS"]["probabilities"].values()), 1)
        self.assertAlmostEqual(sum(outcome["OU25"]["probabilities"].values()), 1)

    def test_never_publish_one_bookmaker_or_bad_partial_newer_snapshot(self):
        self.book("api_football", "8")
        self.assertEqual(public_market_consensus(self.match, as_of=self.now), {})
        self.book("api_football", "11")
        self.book("api_football", "11", key="newer-incomplete",
                  captured_at=self.now - timedelta(minutes=5),
                  selections={"HOME": "1.50"})
        self.assertEqual(public_market_consensus(self.match, as_of=self.now), {})

    def test_future_and_stale_and_after_kickoff_are_excluded(self):
        self.book("api_football", "8")
        self.book("api_football", "11",
                  captured_at=self.now - timedelta(days=5))
        self.assertEqual(public_market_consensus(self.match, as_of=self.now), {})
        self.book("api_football", "14",
                  captured_at=self.now + timedelta(minutes=2))
        self.assertEqual(public_market_consensus(self.match, as_of=self.now), {})
        self.book("api_football", "16")
        self.assertIn("1X2", public_market_consensus(self.match, as_of=self.now))
        self.assertEqual(public_market_consensus(
            self.match, as_of=self.match.start_timestamp + timedelta(seconds=1)), {})

    def test_discontinued_odds_papi_never_counts(self):
        self.book("api_football", "8")
        self.book("oddspapi", "discarded")
        self.assertEqual(public_market_consensus(self.match, as_of=self.now), {})

    def test_canonical_quotes_from_another_fixture_never_join(self):
        self.book("api_football", "8")
        other = Match.objects.create(
            tournament=self.match.tournament, season=self.match.season,
            home_team=self.match.away_team, away_team=self.match.home_team,
            start_timestamp=self.match.start_timestamp, status="scheduled",
        )
        self.match = other
        self.book("api_football", "11")
        self.assertEqual(public_market_consensus(other, as_of=self.now), {})
