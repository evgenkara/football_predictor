from datetime import timedelta

from django.test import TestCase
from django.urls import reverse
from django.utils import timezone

from football.models import (
    Match,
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
)


class MatchAnalysisApiTests(TestCase):
    def setUp(self):
        self.now = timezone.now()

        self.tournament = Tournament.objects.create(
            name="Premier League",
            country_code="ENG",
            raw_data={
                "api_football": {
                    "country": "England",
                }
            },
        )

        self.season = Season.objects.create(
            tournament=self.tournament,
            name="2026/27",
        )

        self.home = Team.objects.create(
            name="Analysis Home"
        )

        self.away = Team.objects.create(
            name="Analysis Away"
        )

        self.match = Match.objects.create(
            home_team=self.home,
            away_team=self.away,
            tournament=self.tournament,
            season=self.season,
            start_timestamp=(
                self.now + timedelta(hours=6)
            ),
            status="scheduled",
        )

        self.prediction = self.make_prediction(
            self.match
        )

    def make_prediction(self, match):
        # Snapshot must already exist at request-time for future
        # matches, while remaining strictly pre-kickoff for past ones.
        generated_at = min(
            self.now - timedelta(hours=1),
            match.start_timestamp - timedelta(hours=3),
        )

        return (
            MagicscorePredictionSnapshot.objects.create(
                match=match,
                model_version=MODEL_VERSION,
                snapshot_label=SNAPSHOT_LABEL,
                kickoff=match.start_timestamp,
                generated_at=generated_at,
                data_cutoff=generated_at,
                artifact_fit_cutoff=(
                    generated_at
                    - timedelta(days=100)
                ),

                p_home=.10,
                p_draw=.18,
                p_away=.72,

                predicted_outcome="A",
                confidence=.72,
                high_confidence=False,
                hc_threshold=.745,

                ad_p_home=.10,
                ad_p_draw=.18,
                ad_p_away=.72,
                ad_lambda_home=.8,
                ad_lambda_away=1.8,

                sos_p_home=.10,
                sos_p_draw=.18,
                sos_p_away=.72,
                sos_lambda_home=.9,
                sos_lambda_away=1.7,

                direct_p_home=.10,
                direct_p_draw=.18,
                direct_p_away=.72,

                metadata={},
            )
        )

    def url(self, match=None):
        return reverse(
            "api_v1:match-analysis",
            args=((match or self.match).pk,),
        )

    def test_analysis_returns_structured_payload(self):
        response = self.client.get(
            self.url()
        )

        self.assertEqual(
            response.status_code,
            200,
        )

        payload = response.json()

        self.assertEqual(
            payload["schema_version"],
            1,
        )

        self.assertIn(
            "generated_at",
            payload,
        )

        self.assertIn(
            "analysis_as_of",
            payload,
        )

        self.assertEqual(
            payload["match"]["id"],
            self.match.pk,
        )

        self.assertEqual(
            payload["prediction"]["model_version"],
            MODEL_VERSION,
        )

        self.assertEqual(
            payload["prediction"]["outcome"],
            "A",
        )

        self.assertIsNone(
            payload["match"]["status"],
        )

        self.assertNotIn(
            "score",
            payload["match"],
        )

        for forbidden in (
            "events",
            "statistics",
            "lineups",
            "injuries",
            "arena",
        ):
            self.assertNotIn(
                forbidden,
                payload,
            )

    def test_analysis_localizes_ru_en_uk(self):
        expected = {
            "ru": "Победа гостей",
            "en": "Away win",
            "uk": "Перемога гостей",
        }

        canonical = []

        for language, label in expected.items():
            with self.subTest(
                language=language
            ):
                response = self.client.get(
                    self.url(),
                    {"lang": language},
                )

                self.assertEqual(
                    response.status_code,
                    200,
                )

                payload = response.json()

                self.assertEqual(
                    payload["prediction"][
                        "prediction_label"
                    ],
                    label,
                )

                canonical.append(
                    (
                        payload["match"]["id"],
                        payload["prediction"][
                            "outcome"
                        ],
                        payload["prediction"][
                            "probabilities"
                        ],
                        payload["league"][
                            "canonical_name"
                        ],
                        payload["league"][
                            "canonical_country"
                        ],
                    )
                )

        self.assertEqual(
            canonical,
            [canonical[0]] * 3,
        )

    def test_accept_language_is_supported(self):
        response = self.client.get(
            self.url(),
            HTTP_ACCEPT_LANGUAGE=(
                "fr-FR, uk-UA;q=0.9, en;q=0.8"
            ),
        )

        self.assertEqual(
            response.status_code,
            200,
        )

        self.assertEqual(
            response.json()["prediction"][
                "prediction_label"
            ],
            "Перемога гостей",
        )

    def test_unknown_match_returns_json_404(self):
        response = self.client.get(
            reverse(
                "api_v1:match-analysis",
                args=(999999,),
            )
        )

        self.assertEqual(
            response.status_code,
            404,
        )

        self.assertEqual(
            response.json()["error"]["code"],
            "not_found",
        )

    def test_analysis_is_get_only(self):
        response = self.client.post(
            self.url()
        )

        self.assertEqual(
            response.status_code,
            405,
        )

    def test_post_kickoff_request_freezes_before_kickoff(self):
        past = Match.objects.create(
            home_team=self.home,
            away_team=self.away,
            tournament=self.tournament,
            season=self.season,
            start_timestamp=(
                self.now
                - timedelta(hours=2)
            ),
            status="finished",
            home_score=4,
            away_score=1,
        )

        self.make_prediction(past)

        response = self.client.get(
            self.url(past)
        )

        self.assertEqual(
            response.status_code,
            200,
        )

        payload = response.json()

        expected_cutoff = (
            past.start_timestamp
            - timedelta(seconds=1)
        )

        self.assertEqual(
            payload["analysis_as_of"],
            expected_cutoff.isoformat(),
        )

        self.assertIsNone(
            payload["match"]["status"],
        )

        self.assertNotIn(
            "score",
            payload["match"],
        )

    def test_raw_data_and_settlement_do_not_leak(self):
        MagicscorePredictionSnapshot.objects.filter(
            pk=self.prediction.pk
        ).update(
            settled=True,
            settlement_status="SETTLED",
            actual_outcome="A",
            correct=True,
            home_score=0,
            away_score=9,
            settled_at=self.now,
        )

        response = self.client.get(
            self.url()
        )

        body = response.content.decode(
            "utf-8"
        )

        self.assertEqual(
            response.status_code,
            200,
        )

        for forbidden in (
            '"raw_data"',
            '"actual_outcome"',
            '"correct"',
            '"settlement_status"',
            '"home_score"',
            '"away_score"',
            '"result"',
            "must-not-leak",
            "api_key",
        ):
            self.assertNotIn(
                forbidden,
                body,
            )
