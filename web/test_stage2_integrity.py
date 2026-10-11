import re
from datetime import timedelta

from django.db.models import Q
from django.test import TestCase
from django.urls import reverse
from django.utils import timezone

from football.models import Match, Season, Team, Tournament
from web.services.team_center import team_slug


class TeamFixtureIntegrityRegressionTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.team = Team.objects.create(name="Integrity City")
        cls.opponents = [
            Team.objects.create(name=f"Opponent {index}")
            for index in range(18)
        ]
        cls.tournament = Tournament.objects.create(
            name="Integrity League",
            country_code="ENG",
        )
        cls.season = Season.objects.create(
            tournament=cls.tournament,
            name="2026/27",
        )
        cls.now = timezone.now()
        cls.matches = []

        # More than the former presentation cap, with alternating home/away
        # ownership and no provider IDs, proves canonical FKs drive inclusion.
        for index, opponent in enumerate(cls.opponents[:17], start=1):
            cls.matches.append(
                Match.objects.create(
                    home_team=cls.team if index % 2 else opponent,
                    away_team=opponent if index % 2 else cls.team,
                    tournament=cls.tournament,
                    season=cls.season,
                    start_timestamp=cls.now + timedelta(days=index),
                    status="scheduled",
                )
            )

    def _page_url(self):
        return reverse(
            "web:team-detail",
            kwargs={"team_id": self.team.pk, "slug": team_slug(self.team)},
        )

    def _canonical_upcoming_ids(self):
        return list(
            Match.objects.filter(
                Q(home_team=self.team) | Q(away_team=self.team),
                start_timestamp__gt=timezone.now(),
            )
            .order_by("start_timestamp")
            .values_list("pk", flat=True)
        )

    def test_canonical_page_and_product_api_upcoming_ids_match(self):
        canonical_ids = self._canonical_upcoming_ids()
        self.assertEqual(len(canonical_ids), 17)

        page = self.client.get(self._page_url(), {"tab": "upcoming"})
        api = self.client.get(
            reverse("api_v1:team-detail", args=(self.team.pk,))
        )

        self.assertEqual(page.status_code, 200)
        self.assertEqual(api.status_code, 200)
        page_ids = [row["match"].pk for row in page.context["upcoming_matches"]]
        rendered_ids = [
            int(value)
            for value in re.findall(
                rb'data-match-id="(\d+)"',
                page.content,
            )
        ]
        api_ids = [row["id"] for row in api.json()["upcoming_matches"]]
        self.assertEqual(page_ids, canonical_ids)
        self.assertEqual(rendered_ids, canonical_ids)
        self.assertEqual(api_ids, canonical_ids)

    def test_team_surfaces_are_not_stale_after_canonical_insert(self):
        first = self.client.get(self._page_url(), {"tab": "upcoming"})
        self.assertEqual(len(first.context["upcoming_matches"]), 17)

        added = Match.objects.create(
            home_team=self.team,
            away_team=self.opponents[-1],
            tournament=self.tournament,
            season=self.season,
            start_timestamp=self.now + timedelta(hours=12),
            status="scheduled",
        )

        page = self.client.get(self._page_url(), {"tab": "upcoming"})
        api = self.client.get(
            reverse("api_v1:team-detail", args=(self.team.pk,))
        )

        self.assertIn(
            added.pk,
            [row["match"].pk for row in page.context["upcoming_matches"]],
        )
        first_row = page.context["upcoming_matches"][0]
        self.assertEqual(first_row["match"].pk, added.pk)
        self.assertTrue(first_row["home_is_current"])
        self.assertFalse(first_row["away_is_current"])
        self.assertEqual(
            first_row["match_url"],
            reverse("web:match-detail", args=(added.pk,)),
        )
        self.assertIn(
            added.pk,
            [row["id"] for row in api.json()["upcoming_matches"]],
        )

    def test_raw_provider_identity_restores_logo_without_mapping_row(self):
        self.team.raw_data = {
            "api_football": {
                "id": 424242,
                "logo": "https://media.api-sports.io/football/teams/424242.png",
            }
        }
        self.team.save(update_fields=["raw_data"])

        page = self.client.get(self._page_url())
        api = self.client.get(
            reverse("api_v1:team-detail", args=(self.team.pk,))
        )

        expected = "https://media.api-sports.io/football/teams/424242.png"
        self.assertEqual(page.context["team_logo"], expected)
        self.assertEqual(api.json()["team"]["logo"], expected)
