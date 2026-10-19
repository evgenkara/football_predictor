"""PRO 2.0: one test gate for web, Android API and coherent shadow math."""
from datetime import timedelta
from types import SimpleNamespace
from unittest.mock import patch

from django.test import TestCase, SimpleTestCase, override_settings
from django.urls import reverse
from django.utils import timezone

from football.models import Match, Season, Team, Tournament
from predictions.models import MagicscorePredictionSnapshot
from predictions.services.product_sync import MODEL_VERSION, SNAPSHOT_LABEL
from predictions.services.pro_analytics_goals import (
    UnavailableGoalProjection, coherent_goal_projection,
)


class CoherentGoalArithmeticTests(SimpleTestCase):
    def test_all_derived_markets_share_one_score_distribution(self):
        result = coherent_goal_projection(
            p_home=.58, p_draw=.24, p_away=.18,
            lambda_home=1.7, lambda_away=.95,
        )
        self.assertEqual(result["status"], "SHADOW_NOT_VALIDATED")
        self.assertAlmostEqual(result["outcome"]["home"], .58, places=9)
        self.assertAlmostEqual(result["outcome"]["draw"], .24, places=9)
        self.assertAlmostEqual(result["outcome"]["away"], .18, places=9)
        self.assertAlmostEqual(
            result["btts"]["yes"]
            + (1 - result["btts"]["yes"]), 1,
        )
        previous = 1
        for threshold in ("0.5", "1.5", "2.5", "3.5", "4.5"):
            values = result["totals"][threshold]
            self.assertLessEqual(values["over"], previous)
            self.assertAlmostEqual(values["over"] + values["under"], 1)
            previous = values["over"]
        for team in ("home", "away"):
            previous = 1
            for threshold in ("0.5", "1.5", "2.5"):
                values = result["team_totals"][team][threshold]
                self.assertLessEqual(values["over"], previous)
                self.assertAlmostEqual(values["over"] + values["under"], 1)
                previous = values["over"]
        self.assertAlmostEqual(
            sum(v["probability"] for v in result["exact_score"])
            + result["exact_score_other"], 1,
        )
        self.assertEqual(len(result["exact_score"]), 5)

    def test_invalid_inputs_fail_closed_without_fabricated_probabilities(self):
        for values in (
            (.58, .24, .25, 1.6, 1.0),
            (.58, .24, .18, -1, 1.0),
            (.58, .24, .18, 1.6, 500),
        ):
            with self.assertRaises(UnavailableGoalProjection):
                coherent_goal_projection(
                    p_home=values[0], p_draw=values[1],
                    p_away=values[2], lambda_home=values[3],
                    lambda_away=values[4],
                )


@override_settings(MAGICSCORE_PRO_ANALYTICS_V2_ENABLED=True)
class ProAnalyticsV2AccessTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        league = Tournament.objects.create(name="PRO Test League")
        season = Season.objects.create(tournament=league, name="2026")
        home = Team.objects.create(name="Magicscore Prototype Home")
        away = Team.objects.create(name="Prototype Visitor")
        now = timezone.now()
        cls.upcoming = Match.objects.create(
            tournament=league, season=season, home_team=home, away_team=away,
            start_timestamp=now + timedelta(hours=2), status="scheduled",
        )
        cls.finished = Match.objects.create(
            tournament=league, season=season, home_team=home, away_team=away,
            start_timestamp=now - timedelta(days=1), status="FT",
            home_score=2, away_score=1,
        )
        cls.live = Match.objects.create(
            tournament=league, season=season, home_team=home, away_team=away,
            start_timestamp=now - timedelta(minutes=50), status="2H",
            home_score=1, away_score=0,
        )
        cls.suspended = Match.objects.create(
            tournament=league, season=season, home_team=home, away_team=away,
            start_timestamp=now - timedelta(days=1), status="PST",
            home_score=2, away_score=1,
        )
        for match in (cls.upcoming, cls.finished):
            generated_at = match.start_timestamp - timedelta(hours=3)
            MagicscorePredictionSnapshot.objects.create(
                match=match, model_version=MODEL_VERSION,
                snapshot_label=SNAPSHOT_LABEL,
                kickoff=match.start_timestamp, generated_at=generated_at,
                data_cutoff=generated_at,
                artifact_fit_cutoff=generated_at - timedelta(days=90),
                p_home=.57, p_draw=.24, p_away=.19,
                predicted_outcome="H", confidence=.57,
                high_confidence=False, hc_threshold=.74,
                ad_p_home=.55, ad_p_draw=.24, ad_p_away=.21,
                ad_lambda_home=1.6, ad_lambda_away=1.0,
                sos_p_home=.57, sos_p_draw=.22, sos_p_away=.21,
                sos_lambda_home=1.55, sos_lambda_away=.95,
                direct_p_home=.57, direct_p_draw=.24, direct_p_away=.19,
            )

    def test_free_and_plus_locked_in_all_public_interfaces(self):
        for plan in ("free", "plus"):
            with patch(
                "predictions.services.product_entitlements."
                "ProductEntitlementService.for_user",
                return_value=SimpleNamespace(
                    plan=plan, as_dict=lambda: {"plan": plan.upper()},
                ),
            ):
                url = reverse("api_v1:pro-analytics", args=(self.upcoming.pk,))
                response = self.client.get(url)
                self.assertEqual(response.status_code, 200)
                self.assertEqual(response.json()["access"]["state"], "LOCKED")
                self.assertNotIn("markets", response.json())
                self.assertNotIn("probabilities", response.content.decode())
                self.assertIn("no-store", response["Cache-Control"])

                detail = self.client.get(
                    reverse("web:match-detail", args=(self.upcoming.pk,))
                )
                self.assertEqual(detail.status_code, 200)
                self.assertContains(detail, "data-pro-analytics-locked")
                self.assertNotContains(detail, "57%")
                self.assertNotContains(detail, 'data-probability-profile')
                self.assertNotContains(detail, "MAGICSCORE ANALYSIS")

                api = self.client.get(
                    reverse("api_v1:match-detail", args=(self.upcoming.pk,))
                )
                self.assertIsNone(api.json()["prediction"])
                self.assertIsNone(api.json()["official_pick"])

                for suffix in ("analysis", "probability-profile"):
                    response = self.client.get(
                        f"/api/v1/matches/{self.upcoming.pk}/{suffix}"
                    )
                    self.assertEqual(response.status_code, 403)
                    self.assertNotIn("57", response.content.decode())

                home = self.client.get(reverse("web:home"))
                self.assertEqual(home.status_code, 200)
                self.assertNotContains(home, "57%")

    def test_pro_receives_only_qualified_existing_outcome(self):
        with patch(
            "predictions.services.product_entitlements."
            "ProductEntitlementService.for_user",
            return_value=SimpleNamespace(plan="pro"),
        ):
            response = self.client.get(reverse(
                "api_v1:pro-analytics", args=(self.upcoming.pk,),
            ))
            self.assertEqual(response.status_code, 200)
            data = response.json()
            self.assertEqual(data["access"]["state"], "PRO_ONLY")
            self.assertEqual(
                data["markets"]["outcome"]["probabilities"]["home"], .57,
            )
            self.assertEqual(data["markets"]["corners"]["status"], "UNAVAILABLE")
            self.assertEqual(data["markets"]["exact_score"]["status"], "UNAVAILABLE")
            self.assertEqual(data["phase"], "PREMATCH")

    def test_final_public_live_and_postponed_locked_reschedule_invalid(self):
        final = self.client.get(reverse(
            "api_v1:pro-analytics", args=(self.finished.pk,),
        )).json()
        self.assertEqual(final["access"]["state"], "PUBLIC")
        self.assertEqual(
            final["markets"]["outcome"]["probabilities"]["home"], .57,
        )
        for match in (self.live, self.suspended):
            result = self.client.get(reverse(
                "api_v1:pro-analytics", args=(match.pk,),
            )).json()
            self.assertEqual(result["access"]["state"], "LOCKED")
            self.assertNotIn("markets", result)

        self.upcoming.start_timestamp += timedelta(hours=2)
        self.upcoming.save(update_fields=["start_timestamp"])
        with patch(
            "predictions.services.product_entitlements."
            "ProductEntitlementService.for_user",
            return_value=SimpleNamespace(plan="pro"),
        ):
            result = self.client.get(reverse(
                "api_v1:pro-analytics", args=(self.upcoming.pk,),
            )).json()
            self.assertEqual(result["status"], "UNAVAILABLE")
            self.assertEqual(result["reason"], "NO_VALID_PREMATCH_SNAPSHOT")
