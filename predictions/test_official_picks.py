from datetime import timedelta

from django.test import TestCase
from django.utils import timezone

from football.models import Match, Season, Team, Tournament
from predictions.models import (
    ApiFootballOddsSnapshot,
    MagicscorePredictionSnapshot,
    OfficialPick,
)
from predictions.services.magicscore_v091.constants import MODEL_VERSION
from predictions.services.official_picks import (
    evaluate_snapshot,
    select_official_picks,
)


class OfficialPickTests(TestCase):

    def setUp(self):
        self.now = timezone.now()

        self.tournament = Tournament.objects.create(
            name="Official Pick Test League"
        )

        self.season = Season.objects.create(
            tournament=self.tournament,
            name="2026/27",
        )

        self.home = Team.objects.create(
            name="Official Home"
        )

        self.away = Team.objects.create(
            name="Official Away"
        )

    def make_match(self, *, kickoff=None):
        return Match.objects.create(
            home_team=self.home,
            away_team=self.away,
            tournament=self.tournament,
            season=self.season,
            start_timestamp=(
                kickoff
                or self.now + timedelta(days=1)
            ),
            status="scheduled",
        )

    def make_snapshot(
        self,
        *,
        match=None,
        generated_at=None,
        high_confidence=True,
        p_home=0.80,
        p_draw=0.12,
        p_away=0.08,
    ):
        match = match or self.make_match()

        generated_at = (
            generated_at
            or self.now - timedelta(hours=1)
        )

        return MagicscorePredictionSnapshot.objects.create(
            match=match,
            model_version=MODEL_VERSION,
            snapshot_label="PROSPECTIVE",
            kickoff=match.start_timestamp,
            generated_at=generated_at,
            data_cutoff=generated_at,
            artifact_fit_cutoff=(
                generated_at - timedelta(days=100)
            ),

            p_home=p_home,
            p_draw=p_draw,
            p_away=p_away,
            predicted_outcome="H",
            confidence=p_home,
            high_confidence=high_confidence,
            hc_threshold=0.745,

            ad_p_home=0.70,
            ad_p_draw=0.20,
            ad_p_away=0.10,
            ad_lambda_home=1.8,
            ad_lambda_away=0.8,

            sos_p_home=0.65,
            sos_p_draw=0.20,
            sos_p_away=0.15,
            sos_lambda_home=1.7,
            sos_lambda_away=0.9,

            direct_p_home=0.75,
            direct_p_draw=0.15,
            direct_p_away=0.10,

            metadata={},
        )

    def make_odds(
        self,
        snapshot,
        *,
        home_odd=1.40,
        draw_odd=4.50,
        away_odd=8.00,
        captured_at=None,
    ):
        captured_at = (
            captured_at
            or snapshot.generated_at
            - timedelta(hours=1)
        )

        return ApiFootballOddsSnapshot.objects.create(
            match=snapshot.match,
            fixture_id=str(snapshot.match_id),
            snapshot_label="TEST_PREMATCH",
            kickoff=snapshot.kickoff,
            captured_at=captured_at,
            hours_to_kickoff=(
                (
                    snapshot.kickoff
                    - captured_at
                ).total_seconds()
                / 3600.0
            ),
            available=True,
            source_updated_at=captured_at,
            bookmaker_count=1,
            bet_count=1,
            raw_data={
                "response": [
                    {
                        "bookmakers": [
                            {
                                "id": 1,
                                "name": "TestBook",
                                "bets": [
                                    {
                                        "id": 1,
                                        "name": "Match Winner",
                                        "values": [
                                            {
                                                "value": "Home",
                                                "odd": str(home_odd),
                                            },
                                            {
                                                "value": "Draw",
                                                "odd": str(draw_odd),
                                            },
                                            {
                                                "value": "Away",
                                                "odd": str(away_odd),
                                            },
                                        ],
                                    }
                                ],
                            }
                        ]
                    }
                ]
            },
        )

    def test_odds_exactly_140_qualifies(self):
        snapshot = self.make_snapshot()
        self.make_odds(
            snapshot,
            home_odd=1.40,
        )

        result = evaluate_snapshot(
            snapshot,
            now=self.now,
        )

        self.assertTrue(result["eligible"])
        self.assertEqual(
            result["reason"],
            "eligible",
        )
        self.assertAlmostEqual(
            result["bookmaker_odds"],
            1.40,
        )
        self.assertGreater(
            result["edge"],
            0,
        )

    def test_odds_below_140_rejected(self):
        snapshot = self.make_snapshot()

        self.make_odds(
            snapshot,
            home_odd=1.39,
        )

        result = evaluate_snapshot(
            snapshot,
            now=self.now,
        )

        self.assertFalse(result["eligible"])
        self.assertEqual(
            result["reason"],
            "odds_below_min",
        )

    def test_non_high_confidence_rejected(self):
        snapshot = self.make_snapshot(
            high_confidence=False,
        )

        self.make_odds(
            snapshot,
            home_odd=1.60,
        )

        result = evaluate_snapshot(
            snapshot,
            now=self.now,
        )

        self.assertFalse(result["eligible"])
        self.assertEqual(
            result["reason"],
            "not_high_confidence",
        )

    def test_non_positive_edge_rejected(self):
        snapshot = self.make_snapshot(
            p_home=0.75,
            p_draw=0.15,
            p_away=0.10,
        )

        self.make_odds(
            snapshot,
            home_odd=1.40,
            draw_odd=20.0,
            away_odd=20.0,
        )

        result = evaluate_snapshot(
            snapshot,
            now=self.now,
        )

        self.assertFalse(result["eligible"])
        self.assertEqual(
            result["reason"],
            "non_positive_edge",
        )

    def test_stale_odds_rejected(self):
        snapshot = self.make_snapshot()

        self.make_odds(
            snapshot,
            home_odd=1.50,
            captured_at=(
                snapshot.generated_at
                - timedelta(hours=25)
            ),
        )

        result = evaluate_snapshot(
            snapshot,
            now=self.now,
        )

        self.assertFalse(result["eligible"])
        self.assertEqual(
            result["reason"],
            "stale_odds",
        )

    def test_odds_after_prediction_are_not_used(self):
        snapshot = self.make_snapshot()

        self.make_odds(
            snapshot,
            home_odd=1.60,
            captured_at=(
                snapshot.generated_at
                + timedelta(minutes=5)
            ),
        )

        result = evaluate_snapshot(
            snapshot,
            now=self.now,
        )

        self.assertFalse(result["eligible"])
        self.assertEqual(
            result["reason"],
            "no_pre_prediction_odds",
        )

    def test_started_match_is_not_publishable(self):
        kickoff = self.now - timedelta(minutes=1)

        match = self.make_match(
            kickoff=kickoff,
        )

        snapshot = self.make_snapshot(
            match=match,
            generated_at=(
                kickoff - timedelta(hours=2)
            ),
        )

        self.make_odds(
            snapshot,
            home_odd=1.50,
        )

        result = evaluate_snapshot(
            snapshot,
            now=self.now,
        )

        self.assertFalse(result["eligible"])
        self.assertEqual(
            result["reason"],
            "already_started",
        )

    def test_commit_is_idempotent(self):
        snapshot = self.make_snapshot()

        self.make_odds(
            snapshot,
            home_odd=1.50,
        )

        first = select_official_picks(
            commit=True,
            now=self.now,
        )

        second = select_official_picks(
            commit=True,
            now=self.now,
        )

        self.assertEqual(
            len(first["created"]),
            1,
        )

        self.assertEqual(
            len(second["created"]),
            0,
        )

        self.assertEqual(
            OfficialPick.objects.count(),
            1,
        )

        pick = OfficialPick.objects.get()

        self.assertEqual(
            pick.prediction_snapshot_id,
            snapshot.pk,
        )

        self.assertEqual(
            pick.match_id,
            snapshot.match_id,
        )

        self.assertEqual(
            pick.selected_outcome,
            "H",
        )

        self.assertGreaterEqual(
            pick.bookmaker_odds,
            1.40,
        )

        self.assertGreater(
            pick.edge,
            0,
        )


