"""Read-only homepage / tournament hub regressions.

No provider requests or production writes. All fixtures are synthetic.
"""
import json
from datetime import datetime, time, timedelta
from urllib.parse import quote

from django.test import TestCase
from django.urls import reverse
from django.utils import timezone

from football.models import ExternalTournamentId, Match, Season, Team, Tournament
from web.services.tournament_catalog import _region_for


class TournamentHubTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.today = timezone.localdate()
        cls.premier = Tournament.objects.create(
            name="Premier League", country_code="ENG",
            raw_data={"api_football": {"country": "England"}},
        )
        cls.spain = Tournament.objects.create(
            name="Segunda Division", country_code="ESP",
            raw_data={"api_football": {"country": "Spain"}},
        )
        cls.future_league = Tournament.objects.create(
            name="Cup of Brazil", country_code="BRA",
            raw_data={"api_football": {"country": "Brazil"}},
        )
        ExternalTournamentId.objects.create(
            tournament=cls.premier, provider="api_football", external_id="39",
        )
        team_a = Team.objects.create(name="Home Reds")
        team_b = Team.objects.create(name="Away Blues")
        cls.fixtures = {}
        for league, day_offset in ((cls.premier, 0),
                                   (cls.spain, 0),
                                   (cls.future_league, 2)):
            season = Season.objects.create(tournament=league, name="2026")
            date_value = cls.today + timedelta(days=day_offset)
            kickoff = timezone.make_aware(
                datetime.combine(date_value, time(16, 0)),
                timezone.get_current_timezone(),
            )
            cls.fixtures[league.pk] = Match.objects.create(
                tournament=league, season=season,
                home_team=team_a, away_team=team_b,
                start_timestamp=kickoff, status="scheduled",
            )

    def test_home_shows_only_default_favorites_but_counts_every_match(self):
        response = self.client.get(reverse("web:home"))
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.context["counts"]["all"], 2)
        self.assertEqual([m.pk for m in response.context["matches"]],
                         [self.fixtures[self.premier.pk].pk])
        self.assertNotContains(response, 'class="p2-page-nav"')
        self.assertContains(response, 'class="p2-catalog-shell"')
        self.assertEqual(response.content.count(
            b'web/includes/tournament_catalog.html'), 0)
        self.assertContains(response, reverse(
            "web:tournament-detail", args=[self.spain.pk],
        ))

    def test_cookie_can_add_tournament_without_changing_default_six(self):
        values = [self.premier.pk, self.spain.pk]
        self.client.cookies["magicscore.favorite_leagues.v1"] = quote(
            json.dumps(values)
        )
        response = self.client.get(reverse("web:home"))
        self.assertEqual(
            {m.tournament_id for m in response.context["matches"]},
            set(values),
        )
        self.assertEqual(response.context["favorite_league_ids"], values)
        self.assertContains(response, 'data-server-favorite-league-ids=')

    def test_empty_cookie_does_not_implicitly_show_every_league(self):
        self.client.cookies["magicscore.favorite_leagues.v1"] = "[]"
        response = self.client.get(reverse("web:home"))
        self.assertEqual(response.context["counts"]["all"], 2)
        self.assertFalse(response.context["matches"])

    def test_tournament_page_has_own_date_scoped_matches_and_canonical(self):
        url = reverse("web:tournament-detail", args=[self.spain.pk])
        response = self.client.get(url)
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, 'data-tournament-page="true"')
        self.assertEqual(response.context["selected_tournament_obj"], self.spain)
        self.assertEqual([m.pk for m in response.context["matches"]],
                         [self.fixtures[self.spain.pk].pk])
        self.assertContains(response,
                            'href="https://magicscore.pro' + url + '"')
        self.assertNotContains(response, 'class="p2-page-nav"')
        self.assertEqual(response.content.count(b'<h1'), 1)

    def test_tournament_without_today_fixtures_offers_next_date(self):
        response = self.client.get(reverse(
            "web:tournament-detail", args=[self.future_league.pk],
        ))
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.context["counts"]["all"], 0)
        self.assertEqual(
            response.context["next_tournament_fixture_day"],
            self.today + timedelta(days=2),
        )
        self.assertContains(response, 'Следующие матчи')

    def test_legacy_tournament_query_redirects_to_new_canonical(self):
        response = self.client.get(reverse("web:home"), {
            "tournament": str(self.spain.pk),
            "date": self.today.isoformat(),
        })
        self.assertEqual(response.status_code, 302)
        self.assertTrue(response.url.startswith(reverse(
            "web:tournament-detail", args=[self.spain.pk]
        )))

    def test_missing_tournament_is_404(self):
        self.assertEqual(self.client.get(reverse(
            "web:tournament-detail", args=[2147483000],
        )).status_code, 404)

    def test_continent_classification_uses_saved_country_identity(self):
        self.assertEqual(_region_for(self.premier, "England"), "europe")
        self.assertEqual(_region_for(self.future_league, "Brazil"), "americas")
        international = Tournament(name="UEFA Champions League", country_code="")
        self.assertEqual(_region_for(international, "World"), "europe")
