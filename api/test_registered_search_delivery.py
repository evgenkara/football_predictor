"""Search and registered FREE analytics contract; no external providers."""
from datetime import timedelta
from types import SimpleNamespace

from django.test import SimpleTestCase
from django.utils import timezone

from predictions.services.pro_analytics_access import access_state, can_view


class MobileBearerForecastCoverageTests(SimpleTestCase):
    def test_public_forecast_endpoints_accept_signed_in_android_bearer(self):
        from api.v1.authentication import MobileBearerAuthentication
        from api.v1.probability_profile import probability_profile
        from api.v1.views import (
            home, match_detail, match_analysis, match_list, picks,
        )

        for view in (home, match_detail, match_analysis, match_list, picks, probability_profile):
            with self.subTest(endpoint=view.__name__):
                self.assertIn(
                    MobileBearerAuthentication,
                    view.cls.authentication_classes,
                )


class RegisteredFreeAnalyticsPolicyTests(SimpleTestCase):
    def setUp(self):
        self.match = SimpleNamespace(
            status="scheduled",
            start_timestamp=timezone.now() + timedelta(hours=5),
            home_score=None,
            away_score=None,
        )
        self.registered = SimpleNamespace(is_authenticated=True, is_active=True)
        self.anonymous = SimpleNamespace(is_authenticated=False, is_active=False)

    def test_registered_free_sees_prematch_analysis(self):
        self.assertEqual(
            access_state(self.match, self.registered, effective_plan="free"), "PRO"
        )
        self.assertTrue(can_view(self.match, self.registered, effective_plan="free"))

    def test_guest_remains_locked(self):
        self.assertEqual(
            access_state(self.match, self.anonymous, effective_plan="free"), "LOCKED"
        )

    def test_verified_final_remains_public(self):
        self.match.status = "finished"
        self.match.start_timestamp = timezone.now() - timedelta(hours=4)
        self.match.home_score = 2
        self.match.away_score = 1
        self.assertEqual(
            access_state(self.match, self.anonymous, effective_plan="free"), "PUBLIC"
        )

    def test_unverified_finished_is_not_public(self):
        self.match.status = "finished"
        self.match.start_timestamp = timezone.now() - timedelta(hours=4)
        self.assertEqual(
            access_state(self.match, self.anonymous, effective_plan="free"), "LOCKED"
        )

