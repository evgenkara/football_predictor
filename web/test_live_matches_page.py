"""Dedicated LIVE page: existing match data, one route, both navigations."""
from datetime import timedelta
from pathlib import Path
from unittest.mock import patch

from django.test import TestCase
from django.urls import reverse
from django.utils import timezone

from football.models import Match, Season, Team, Tournament


class LiveMatchesPageTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        league = Tournament.objects.create(
            name="LIVE Contract League", country_code="ENG",
        )
        season = Season.objects.create(tournament=league, name="2026/27")
        home = Team.objects.create(name="LIVE Red Home")
        away = Team.objects.create(name="LIVE Red Away")
        now = timezone.now()
        cls.live = Match.objects.create(
            home_team=home, away_team=away, tournament=league, season=season,
            start_timestamp=now - timedelta(minutes=68),
            status="2H", home_score=2, away_score=1,
            raw_data={"api_football": {"fixture": {
                "status": {"short": "2H", "elapsed": 67},
            }}},
        )
        cls.break_match = Match.objects.create(
            home_team=away, away_team=home, tournament=league, season=season,
            start_timestamp=now - timedelta(hours=2), status="HT",
        )
        cls.scheduled = Match.objects.create(
            home_team=home, away_team=away, tournament=league, season=season,
            start_timestamp=now + timedelta(hours=2), status="scheduled",
        )
        cls.finished = Match.objects.create(
            home_team=away, away_team=home, tournament=league, season=season,
            start_timestamp=now - timedelta(hours=3), status="FT",
        )
        cls.stale = Match.objects.create(
            home_team=away, away_team=home, tournament=league, season=season,
            start_timestamp=now - timedelta(days=3), status="live",
        )

    def setUp(self):
        self.client.cookies["magicscore.favorite_leagues.v1"] = (
            '["' + str(self.live.tournament_id) + '"]'
        )

    def test_live_page_uses_only_current_live_statuses_not_requested_date(self):
        with patch("requests.sessions.Session.request",
                   side_effect=AssertionError("No provider HTTP in view")):
            response = self.client.get(
                reverse("web:live-matches"),
                {"date": "2001-01-01"},
            )
        self.assertEqual(response.status_code, 200)
        html = response.content.decode()
        self.assertEqual(
            html.count(f'data-match-id="{self.live.id}"'), 1,
        )
        self.assertEqual(
            html.count(f'data-match-id="{self.break_match.id}"'), 1,
        )
        for match in (self.scheduled, self.finished, self.stale):
            self.assertNotIn(f'data-match-id="{match.id}"', html)
        self.assertIn("LIVE матчи", html)
        self.assertIn("67′", html)
        self.assertIn('p2-status--live', html)
        self.assertNotIn('data-p2-calendar', html)
        self.assertIn('data-live-only="true"', html)
        self.assertIn('aria-expanded="true"', html)
        self.assertIn('id="league-matches-', html)
        self.assertNotIn('id="league-matches-' + str(self.live.tournament_id) + '" hidden', html)

    def test_desktop_counter_mobile_nav_and_home_are_linked(self):
        home = self.client.get(reverse("web:home"))
        live_url = reverse("web:live-matches")
        self.assertEqual(home.status_code, 200)
        self.assertContains(home, f'href="{live_url}"')
        self.assertContains(home, 'data-nav-item="live"', count=2)
        self.assertContains(home, 'data-live-only="false"')
        self.assertContains(home, 'class="p2-league is-collapsed"')
        live = self.client.get(live_url)
        self.assertContains(live, 'aria-current="page"')
        self.assertContains(live, 'class="mobile-nav-item active"')
        self.assertContains(live, 'data-nav-item="live"', count=2)

    def test_live_page_has_zero_matches_message(self):
        Match.objects.filter(
            pk__in=(self.live.pk, self.break_match.pk),
        ).update(status="FT")
        html = self.client.get(reverse("web:live-matches")).content.decode()
        self.assertIn("Сейчас нет матчей в прямом эфире", html)
        self.assertIn(reverse("web:home"), html)

    def test_live_minute_css_and_js_respect_home_favorites(self):
        css = Path("web/static/web/home-product2.css").read_text(
            encoding="utf-8",
        )
        js = Path("web/static/web/home-leagues.js").read_text(
            encoding="utf-8",
        )
        self.assertIn(
            ".p2-match-card.state-live .p2-match-time .p2-status--live", css,
        )
        self.assertIn("color: #ff405a", css)
        self.assertIn('home?.dataset.liveOnly === "true"', js)
        self.assertIn(": defaultExpanded(favorites)", js)
