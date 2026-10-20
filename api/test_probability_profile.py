"""Contract checks for additive read-only probability-profile endpoint."""

from datetime import timedelta
from types import SimpleNamespace
from unittest.mock import patch

from django.test import TestCase
from django.urls import reverse
from django.utils import timezone

from football.models import Match, Season, Team, Tournament
from predictions.models import (
    ApiFootballOddsSnapshot, CanonicalOddsQuote, MagicscorePredictionSnapshot,
)
from predictions.services.product_sync import MODEL_VERSION, SNAPSHOT_LABEL


class ProbabilityProfileApiTests(TestCase):
    def setUp(self):
        # The original response shape is the authenticated PRO contract.
        grant = patch(
            'predictions.services.product_entitlements.ProductEntitlementService.for_user',
            return_value=SimpleNamespace(plan='pro'),
        )
        grant.start()
        self.addCleanup(grant.stop)

    @classmethod
    def setUpTestData(cls):
        tournament = Tournament.objects.create(
            name="Alpha League", country_code="ENG",
        )
        season = Season.objects.create(tournament=tournament, name="2026/27")
        home = Team.objects.create(name="Alpha Home")
        away = Team.objects.create(name="Alpha Away")
        cls.match = Match.objects.create(
            tournament=tournament,
            season=season,
            home_team=home,
            away_team=away,
            start_timestamp=timezone.now() + timedelta(days=2),
            status="scheduled",
        )

    def url(self, match_id=None):
        return reverse(
            "api_v1:probability-profile",
            args=[self.match.pk if match_id is None else match_id],
        )

    def add_prediction(self, generated_at=None):
        generated_at = generated_at or timezone.now() - timedelta(hours=1)
        return MagicscorePredictionSnapshot.objects.create(
            match=self.match,
            model_version=MODEL_VERSION,
            snapshot_label=SNAPSHOT_LABEL,
            kickoff=self.match.start_timestamp,
            generated_at=generated_at,
            data_cutoff=generated_at,
            artifact_fit_cutoff=generated_at - timedelta(days=100),
            p_home=0.62,
            p_draw=0.22,
            p_away=0.16,
            predicted_outcome="H",
            confidence=0.62,
            high_confidence=False,
            hc_threshold=0.745,
            ad_p_home=0.62, ad_p_draw=0.22, ad_p_away=0.16,
            ad_lambda_home=1.8, ad_lambda_away=0.9,
            sos_p_home=0.62, sos_p_draw=0.22, sos_p_away=0.16,
            sos_lambda_home=1.7, sos_lambda_away=0.8,
            direct_p_home=0.62, direct_p_draw=0.22, direct_p_away=0.16,
            metadata={},
        )

    def add_odds(self):
        now = timezone.now()
        return ApiFootballOddsSnapshot.objects.create(
            match=self.match,
            fixture_id="1234567",
            snapshot_label="T24",
            kickoff=self.match.start_timestamp,
            captured_at=now - timedelta(hours=1),
            hours_to_kickoff=49,
            available=True,
            source_updated_at=now - timedelta(hours=1),
            bookmaker_count=3,
            bet_count=3,
            raw_data={},
        )

    def test_missing_match_is_404(self):
        response = self.client.get(self.url(987654321))
        self.assertEqual(response.status_code, 404)

    def test_missing_sources_are_explicit_and_not_promoted(self):
        response = self.client.get(self.url())
        self.assertEqual(response.status_code, 200)
        payload = response.json()
        self.assertEqual(payload["schema_version"], 1)
        self.assertEqual(payload["v091"]["status"], "UNAVAILABLE")
        self.assertEqual(payload["market"]["reason"], "NO_PREMATCH_ODDS")
        self.assertEqual(payload["qualification_status"], "NOT_EVALUATED")

    def test_v091_model_has_distinct_identity_from_market(self):
        prediction = self.add_prediction()
        payload = self.client.get(self.url()).json()
        self.assertEqual(payload["v091"]["snapshot_id"], prediction.pk)
        self.assertEqual(payload["v091"]["source"], "MAGICSCORE_V091")
        self.assertEqual(payload["v091"]["probabilities"]["home"], 0.62)
        self.assertEqual(payload["market"]["source"], "MARKET_CONSENSUS")
        self.assertIsNone(payload["market"].get("probabilities"))

    def test_future_snapshot_is_not_exposed(self):
        self.add_prediction(generated_at=timezone.now() + timedelta(minutes=30))
        payload = self.client.get(self.url()).json()
        self.assertEqual(payload["v091"]["status"], "UNAVAILABLE")

    @patch("api.v1.probability_profile.predict_snapshot")
    def test_market_is_reported_separately_from_v091(self, predict):
        odds = self.add_odds()
        predict.return_value = {
            "status": "READY",
            "markets": {
                "1X2": {
                    "probabilities": {"HOME": 0.57, "DRAW": 0.25, "AWAY": 0.18},
                    "bookmaker_count": 3,
                    "source": "MARKET_CONSENSUS",
                }
            },
        }
        response = self.client.get(self.url())
        self.assertEqual(response.status_code, 200)
        payload = response.json()
        self.assertEqual(payload["market"]["status"], "READY")
        self.assertEqual(payload["market"]["snapshot_id"], odds.pk)
        self.assertEqual(payload["market"]["markets"]["1X2"]["probabilities"]["HOME"], 0.57)
        self.assertEqual(payload["qualification_status"], "NOT_EVALUATED")
        predict.assert_called_once()
        self.assertEqual(predict.call_args.args[0].pk, odds.pk)

    @patch("api.v1.probability_profile.predict_snapshot")
    def test_vnext_rejection_cannot_turn_into_ready(self, predict):
        self.add_odds()
        predict.return_value = {
            "status": "NO_DATA", "reason": "IDENTITY_GRAPH_MISMATCH",
            "markets": {},
        }
        payload = self.client.get(self.url()).json()
        self.assertEqual(payload["market"]["status"], "NO_DATA")
        self.assertEqual(payload["market"]["reason"], "IDENTITY_GRAPH_MISMATCH")
        self.assertEqual(payload["market"]["markets"], {})
        self.assertEqual(payload["qualification_status"], "NOT_EVALUATED")

    def test_market_ready_from_delivered_normalized_quotes_without_raw(self):
        now = timezone.now()
        for bookmaker, odds in (
            ("8", {"HOME": "1.80", "DRAW": "3.30", "AWAY": "4.10"}),
            ("11", {"HOME": "1.90", "DRAW": "3.40", "AWAY": "3.90"}),
        ):
            for selection, odd in odds.items():
                CanonicalOddsQuote.objects.create(
                    match=self.match,
                    provider="api_football", bookmaker=bookmaker,
                    snapshot_label="M20_T1", period="FULL_TIME",
                    market_family="RESULT_1X2", team_scope="NONE",
                    selection=selection, line=None, decimal_odds=odd,
                    source_market_id="1",
                    captured_at=now - timedelta(minutes=15),
                    source_snapshot_key=f"api_football:{bookmaker}",
                    source_event_id="confirmed-fixture",
                    normalizer_version="canonical_v2",
                )
        # This is the missing production case: no OfficialPick and no RAW.
        self.assertEqual(ApiFootballOddsSnapshot.objects.count(), 0)
        profile = self.client.get(self.url()).json()
        self.assertEqual(profile["market"]["status"], "READY")
        market = profile["market"]["markets"]["1X2"]
        self.assertEqual(market["bookmaker_count"], 2)
        self.assertEqual(set(market["probabilities"]), {"HOME", "DRAW", "AWAY"})
        self.assertAlmostEqual(sum(market["probabilities"].values()), 1)
        self.assertEqual(profile["v091"]["status"], "UNAVAILABLE")
        self.assertEqual(profile["qualification_status"], "NOT_EVALUATED")
