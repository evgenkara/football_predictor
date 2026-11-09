"""New tournament hub: favorite-only homepage and lazy country directory."""
import json
from datetime import datetime, time, timedelta
from unittest.mock import patch

from django.core.cache import cache
from django.test import TestCase
from django.urls import reverse
from django.utils import timezone

from football.models import ExternalTournamentId, Match, Season, Team, Tournament
from web.services.competition_catalog import (
    CATALOG_CACHE_KEY, normalized_country, region_of,
)


class TournamentHubTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.day = timezone.localdate()
        cls.england = Tournament.objects.create(
            name="Premier League", country_code="ENG",
            raw_data={"api_football": {"country": "England"}},
        )
        cls.england_cup = Tournament.objects.create(
            name="FA Cup", country_code="ENG",
            raw_data={"api_football": {"country": "England"}},
        )
        cls.japan = Tournament.objects.create(
            name="J1 League", country_code="JPN",
            raw_data={"api_football": {"country": "Japan"}},
        )
        cls.europe = Tournament.objects.create(
            name="UEFA Champions League", country_code="",
            raw_data={"api_football": {"country": "World"}},
        )
        ExternalTournamentId.objects.create(
            tournament=cls.england, provider="api_football", external_id="39",
        )
        home = Team.objects.create(name="Home Test")
        away = Team.objects.create(name="Away Test")
        cls.matches = {}
        for t, day in (
            (cls.england, cls.day),
            (cls.japan, cls.day),
            (cls.europe, cls.day),
            (cls.england_cup, cls.day + timedelta(days=1)),
        ):
            season = Season.objects.create(tournament=t, name="2026/27")
            cls.matches[t.pk] = Match.objects.create(
                tournament=t, season=season,
                home_team=home, away_team=away,
                start_timestamp=timezone.make_aware(
                    datetime.combine(day, time(hour=16)),
                    timezone.get_current_timezone(),
                ),
                status="scheduled",
            )

    def setUp(self):
        cache.delete(CATALOG_CACHE_KEY)

    def tearDown(self):
        cache.delete(CATALOG_CACHE_KEY)

    def test_home_default_favorite_only_with_full_day_counters(self):
        with patch("requests.sessions.Session.request",
                   side_effect=AssertionError("No provider HTTP")):
            response = self.client.get(reverse("web:home"))
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.context["default_favorite_league_ids"], [self.england.pk])
        self.assertEqual(response.context["selected_favorite_league_ids"], [self.england.pk])
        self.assertEqual(response.context["counts"]["all"], 3)
        self.assertEqual(len(response.context["match_groups"]), 1)
        self.assertContains(response, f'data-match-id="{self.matches[self.england.pk].pk}"')
        self.assertNotContains(response, f'data-match-id="{self.matches[self.japan.pk].pk}"')
        self.assertNotContains(response, 'class="p2-page-nav"')
        self.assertContains(response, 'data-competition-catalog', count=2)

    def test_user_can_choose_other_tournaments_via_cookie(self):
        self.client.cookies["magicscore.favorite_leagues.v1"] = json.dumps([
            self.japan.pk, self.europe.pk,
        ])
        response = self.client.get(reverse("web:home"))
        self.assertEqual(response.context["counts"]["all"], 3)
        visible = [
            match.pk for group in response.context["match_groups"]
            for match in group["matches"]
        ]
        self.assertEqual(set(visible), {
            self.matches[self.japan.pk].pk, self.matches[self.europe.pk].pk,
        })
        self.assertNotContains(response, f'data-match-id="{self.matches[self.england.pk].pk}"')

    def test_catalog_can_browse_country_even_if_no_match_today(self):
        home = self.client.get(reverse("web:home"))
        self.assertContains(home, 'data-catalog-country="England"', count=2)
        self.assertContains(home, 'data-catalog-country="Japan"', count=2)
        with patch("requests.sessions.Session.request",
                   side_effect=AssertionError("No provider HTTP")):
            country = self.client.get(
                reverse("web:competition-catalog-country"),
                {"country": "England"},
            )
        self.assertEqual(country.status_code, 200)
        entries = country.json()["tournaments"]
        self.assertEqual({x["id"] for x in entries},
                         {self.england.pk, self.england_cup.pk})
        self.assertTrue(all(x["url"].startswith("/tournaments/") for x in entries))
        self.assertEqual(
            self.client.get(reverse("web:competition-catalog-country"),
                            {"country": "Neverland"}).status_code, 404
        )

    def test_tournament_has_dedicated_canonical_and_empty_day(self):
        url = reverse("web:tournament-detail", args=[self.england_cup.pk])
        response = self.client.get(url)
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.context["selected_tournament_obj"], self.england_cup)
        self.assertEqual(response.context["counts"]["all"], 0)
        self.assertContains(response, f'https://magicscore.pro{url}')
        self.assertNotContains(response, "p2-page-nav")
        future = self.client.get(url, {
            "date": (self.day + timedelta(days=1)).isoformat(),
        })
        self.assertEqual(future.context["counts"]["all"], 1)
        self.assertContains(future, f'data-match-id="{self.matches[self.england_cup.pk].pk}"')

    def test_old_tournament_links_move_to_permanent_page(self):
        response = self.client.get(reverse("web:home"), {
            "tournament": str(self.japan.pk),
            "date": self.day.isoformat(),
        })
        self.assertEqual(response.status_code, 301)
        self.assertEqual(
            response.url,
            reverse("web:tournament-detail", args=[self.japan.pk]) +
            "?date=" + self.day.isoformat(),
        )

    def test_country_classification_respects_confederations(self):
        self.assertEqual(normalized_country(
            "World", "", "UEFA Champions League"), "Europe")
        self.assertEqual(region_of("Europe"), "Europe")
        self.assertEqual(region_of("Japan"), "Asia")
        self.assertEqual(normalized_country(
            "World", "", "CONMEBOL Libertadores"), "Americas")
        self.assertEqual(region_of("Americas"), "Americas")
