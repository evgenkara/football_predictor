"""Account-based forecast visibility; no billing or provider calls."""
from datetime import timedelta
from types import SimpleNamespace

from django.contrib.auth.models import AnonymousUser
from django.test import SimpleTestCase
from django.utils import timezone

from predictions.services.pro_analytics_access import access_state, can_view


class RegisteredAnalyticsAccessTests(SimpleTestCase):
    def setUp(self):
        self.match = SimpleNamespace(
            status="scheduled",
            start_timestamp=timezone.now() + timedelta(hours=2),
            home_score=None,
            away_score=None,
        )

    def test_authenticated_free_can_see_prematch_analysis(self):
        free_user = SimpleNamespace(is_authenticated=True, is_active=True)
        self.assertEqual(
            access_state(self.match, free_user, effective_plan="free"), "PRO"
        )
        self.assertTrue(can_view(self.match, free_user, effective_plan="free"))

    def test_anonymous_free_stays_locked(self):
        self.assertEqual(
            access_state(self.match, AnonymousUser(), effective_plan="free"), "LOCKED"
        )
        self.assertFalse(
            can_view(self.match, AnonymousUser(), effective_plan="free")
        )

    def test_existing_explicit_pro_grant_still_works(self):
        self.assertTrue(
            can_view(self.match, AnonymousUser(), effective_plan="pro")
        )

    def test_verified_final_is_public(self):
        self.match.status = "finished"
        self.match.start_timestamp = timezone.now() - timedelta(hours=3)
        self.match.home_score = 1
        self.match.away_score = 0
        self.assertEqual(
            access_state(self.match, AnonymousUser(), effective_plan="free"),
            "PUBLIC",
        )
