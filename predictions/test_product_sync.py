from datetime import timedelta

from django.test import TestCase
from django.utils import timezone

from football.models import (
    Match,
    RawMatchData,
    Season,
    Team,
    Tournament,
)
from predictions.models import (
    MagicscorePredictionSnapshot,
)
from predictions.services.product_sync import (
    MODEL_VERSION,
    SNAPSHOT_LABEL,
    build_product_payload,
)


class ProductSyncHistoryContextTests(TestCase):
    def setUp(self):
        self.now = timezone.now()

        self.tournament = Tournament.objects.create(
            name="Sync Test League",
        )
        self.season = Season.objects.create(
            tournament=self.tournament,
            name="2026",
        )

        self.home = Team.objects.create(
            name="Current Home",
        )
        self.away = Team.objects.create(
            name="Current Away",
        )
        self.history_opponent = Team.objects.create(
            name="History Opponent",
        )
        self.unrelated_home = Team.objects.create(
            name="Unrelated Home",
        )
        self.unrelated_away = Team.objects.create(
            name="Unrelated Away",
        )

        self.product_match = Match.objects.create(
            tournament=self.tournament,
            season=self.season,
            home_team=self.home,
            away_team=self.away,
            start_timestamp=(
                self.now + timedelta(hours=2)
            ),
            status="scheduled",
        )

        self.history_match = Match.objects.create(
            tournament=self.tournament,
            season=self.season,
            home_team=self.history_opponent,
            away_team=self.home,
            start_timestamp=(
                self.now - timedelta(days=100)
            ),
            status="finished",
            home_score=1,
            away_score=2,
        )

        self.too_old_match = Match.objects.create(
            tournament=self.tournament,
            season=self.season,
            home_team=self.home,
            away_team=self.history_opponent,
            start_timestamp=(
                self.now - timedelta(days=400)
            ),
            status="finished",
            home_score=1,
            away_score=1,
        )

        self.unrelated_match = Match.objects.create(
            tournament=self.tournament,
            season=self.season,
            home_team=self.unrelated_home,
            away_team=self.unrelated_away,
            start_timestamp=(
                self.now - timedelta(days=50)
            ),
            status="finished",
            home_score=2,
            away_score=0,
        )

        RawMatchData.objects.create(
            match=self.product_match,
            provider="api_football",
            data_type=RawMatchData.DataType.EVENT,
            data={"response": []},
        )

        RawMatchData.objects.create(
            match=self.history_match,
            provider="api_football",
            data_type=RawMatchData.DataType.EVENT,
            data={"response": []},
        )

        self.current_prediction = self.make_prediction(
            self.product_match
        )
        self.history_prediction = self.make_prediction(
            self.history_match
        )

    def make_prediction(self, match):
        generated_at = (
            match.start_timestamp
            - timedelta(hours=3)
        )

        return MagicscorePredictionSnapshot.objects.create(
            match=match,
            model_version=MODEL_VERSION,
            snapshot_label=SNAPSHOT_LABEL,
            kickoff=match.start_timestamp,
            generated_at=generated_at,
            data_cutoff=generated_at,
            artifact_fit_cutoff=(
                generated_at - timedelta(days=100)
            ),
            p_home=.60,
            p_draw=.22,
            p_away=.18,
            predicted_outcome="H",
            confidence=.60,
            high_confidence=False,
            hc_threshold=.745,
            ad_p_home=.60,
            ad_p_draw=.22,
            ad_p_away=.18,
            ad_lambda_home=1.5,
            ad_lambda_away=.9,
            sos_p_home=.59,
            sos_p_draw=.23,
            sos_p_away=.18,
            sos_lambda_home=1.4,
            sos_lambda_away=.9,
            direct_p_home=.60,
            direct_p_draw=.22,
            direct_p_away=.18,
        )

    def section_rows(self, payload, label):
        return payload["sections"][label]["rows"]

    def test_history_context_is_team_scoped_and_bounded(self):
        payload = build_product_payload(
            now=self.now,
            past_days=3,
            future_days=14,
            history_days=365,
        )

        match_ids = {
            row["id"]
            for row in self.section_rows(
                payload,
                "football.Match",
            )
        }

        self.assertEqual(
            match_ids,
            {
                self.product_match.pk,
                self.history_match.pk,
            },
        )

        team_ids = {
            row["id"]
            for row in self.section_rows(
                payload,
                "football.Team",
            )
        }

        self.assertEqual(
            team_ids,
            {
                self.home.pk,
                self.away.pk,
                self.history_opponent.pk,
            },
        )

        self.assertNotIn(
            self.too_old_match.pk,
            match_ids,
        )
        self.assertNotIn(
            self.unrelated_match.pk,
            match_ids,
        )

        self.assertEqual(
            payload["window"]["start"],
            self.now - timedelta(days=3),
        )
        self.assertEqual(
            payload["window"]["end"],
            self.now + timedelta(days=14),
        )

    def test_raw_and_predictions_do_not_expand_with_history(self):
        payload = build_product_payload(
            now=self.now,
            history_days=365,
        )

        raw_match_ids = {
            row["match_id"]
            for row in self.section_rows(
                payload,
                "football.RawMatchData",
            )
        }

        self.assertEqual(
            raw_match_ids,
            {self.product_match.pk},
        )

        prediction_match_ids = {
            row["match_id"]
            for row in self.section_rows(
                payload,
                "predictions.MagicscorePredictionSnapshot",
            )
        }

        self.assertEqual(
            prediction_match_ids,
            {self.product_match.pk},
        )
