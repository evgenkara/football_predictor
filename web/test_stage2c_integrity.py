import re
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

from django.db import IntegrityError, transaction
from django.test import TestCase
from django.urls import reverse
from django.utils import timezone

from api.v1.views import _day_bounds_in_timezone
from data_collector.api_football.global_collector import GlobalApiFootballCollector
from football.models import ExternalTeamId, Match, Season, Team, Tournament
from web.services.team_center import build_team_center, team_slug
from web.services.media import resolve_team_logo


class Stage2CFixtureContractTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.now = timezone.now()
        cls.league = Tournament.objects.create(name="Integrity League")
        cls.cup = Tournament.objects.create(name="Integrity Cup")
        cls.season = Season.objects.create(tournament=cls.league, name="2026")
        cls.cup_season = Season.objects.create(tournament=cls.cup, name="2026")
        cls.zero = Team.objects.create(name="Zero FC")
        cls.targets = {
            count: Team.objects.create(name=f"Target {count}")
            for count in (1, 15, 16, 23)
        }
        cls.matches = {count: [] for count in cls.targets}
        for count, target in cls.targets.items():
            for index in range(count):
                opponent = Team.objects.create(name=f"Opponent {count}-{index}")
                tournament = cls.cup if count == 23 and index % 5 == 0 else cls.league
                season = cls.cup_season if tournament == cls.cup else cls.season
                kwargs = {
                    "home_team": target if index % 2 == 0 else opponent,
                    "away_team": opponent if index % 2 == 0 else target,
                    "tournament": tournament,
                    "season": season,
                    "start_timestamp": cls.now + timedelta(hours=index + 1),
                    "status": "scheduled",
                }
                cls.matches[count].append(Match.objects.create(**kwargs))

    def _url(self, team):
        return reverse(
            "web:team-detail",
            kwargs={"team_id": team.pk, "slug": team_slug(team)},
        )

    def test_zero_one_fifteen_sixteen_and_many_are_uncapped(self):
        expected = {0: self.zero, **self.targets}
        for count, team in expected.items():
            with self.subTest(count=count):
                rows = build_team_center(team)["upcoming_matches"]
                self.assertEqual(len(rows), count)

    def test_canonical_service_api_and_html_fixture_id_sets_match(self):
        team = self.targets[23]
        expected = [match.pk for match in self.matches[23]]
        page = self.client.get(self._url(team), {"tab": "upcoming"})
        api = self.client.get(reverse("api_v1:team-detail", args=(team.pk,)))
        service_ids = [row["match"].pk for row in page.context["upcoming_matches"]]
        html_ids = [
            int(item)
            for item in re.findall(rb'data-match-id="(\d+)"', page.content)
        ]
        api_ids = [item["id"] for item in api.json()["upcoming_matches"]]
        self.assertEqual(service_ids, expected)
        self.assertEqual(html_ids, expected)
        self.assertEqual(api_ids, expected)
        self.assertEqual(len(set(api_ids)), len(expected))

    def test_cross_competition_and_home_away_ownership_are_preserved(self):
        rows = build_team_center(self.targets[23])["upcoming_matches"]
        self.assertEqual(
            {row["match"].tournament_id for row in rows},
            {self.league.pk, self.cup.pk},
        )
        for index, row in enumerate(rows):
            self.assertEqual(row["home_is_current"], index % 2 == 0)
            self.assertEqual(row["away_is_current"], index % 2 == 1)

    def test_non_confirmed_statuses_are_included_but_explicit(self):
        team = self.zero
        opponent = Team.objects.create(name="Status Opponent")
        statuses = ("scheduled", "tbd", "postponed", "cancelled")
        matches = []
        for index, status in enumerate(statuses, start=1):
            matches.append(
                Match.objects.create(
                    home_team=team,
                    away_team=opponent,
                    tournament=self.league,
                    season=self.season,
                    start_timestamp=self.now + timedelta(days=2, hours=index),
                    status=status,
                )
            )
        page = self.client.get(self._url(team), {"tab": "upcoming"})
        api = self.client.get(reverse("api_v1:team-detail", args=(team.pk,)))
        rows = page.context["upcoming_matches"]
        self.assertEqual([row["match"].pk for row in rows], [m.pk for m in matches])
        self.assertEqual([row["fixture_state"] for row in rows], list(statuses))
        self.assertContains(page, "Postponed")
        self.assertContains(page, "Cancelled")
        self.assertEqual(
            [row["status"] for row in api.json()["upcoming_matches"]],
            list(statuses),
        )

    def test_tbd_provider_status_is_not_converted_to_scheduled(self):
        self.assertEqual(
            GlobalApiFootballCollector._canonical_status(
                {"status": {"short": "TBD"}}
            ),
            "tbd",
        )

    def test_provider_identity_cannot_point_to_two_canonical_teams(self):
        first = Team.objects.create(name="Identity One")
        second = Team.objects.create(name="Identity Two")
        ExternalTeamId.objects.create(
            team=first, provider="api_football", external_id="999001"
        )
        with self.assertRaises(IntegrityError), transaction.atomic():
            ExternalTeamId.objects.create(
                team=second, provider="api_football", external_id="999001"
            )

    def test_timezone_day_boundaries_cover_dst_transition(self):
        tz = ZoneInfo("Europe/Kyiv")
        start, end = _day_bounds_in_timezone(datetime(2026, 10, 25).date(), tz)
        self.assertEqual(start.astimezone(ZoneInfo("UTC")).hour, 21)
        self.assertEqual(end.astimezone(ZoneInfo("UTC")).hour, 22)
        self.assertEqual(
            (
                end.astimezone(ZoneInfo("UTC"))
                - start.astimezone(ZoneInfo("UTC"))
            ).total_seconds(),
            25 * 3600,
        )


class Stage2CLogoContractTests(TestCase):
    def test_observed_generic_shield_ids_are_suppressed(self):
        for provider_id in (
            "28426",
            "28463",
            "28464",
            "28465",
            "28466",
            "28467",
            "28468",
            "28469",
            "28470",
        ):
            with self.subTest(provider_id=provider_id):
                resolution = resolve_team_logo(provider_id)
                self.assertIsNone(resolution.url)
                self.assertEqual(resolution.status, "known_unavailable")

    def test_explicit_national_team_uses_country_flag_when_logo_is_known_broken(self):
        team = Team.objects.create(
            name="Ukraine",
            country_code="UA",
            raw_data={"api_football": {"id": 4815, "national": True}},
        )
        ExternalTeamId.objects.create(
            team=team,
            provider="api_football",
            external_id="4815",
        )
        opponent = Team.objects.create(name="Opponent")
        tournament = Tournament.objects.create(name="Nations League")
        season = Season.objects.create(tournament=tournament, name="2026")
        Match.objects.create(
            home_team=team,
            away_team=opponent,
            tournament=tournament,
            season=season,
            start_timestamp=timezone.now() + timedelta(days=1),
            status="scheduled",
        )
        url = reverse(
            "web:team-detail",
            kwargs={"team_id": team.pk, "slug": team_slug(team)},
        )
        page = self.client.get(url, {"tab": "upcoming"})
        api = self.client.get(reverse("api_v1:team-detail", args=(team.pk,)))
        expected = "https://media.api-sports.io/flags/ua.svg"
        self.assertEqual(page.context["team_logo"], expected)
        self.assertEqual(api.json()["team"]["logo"], expected)

    def test_team_center_images_have_runtime_broken_media_fallback(self):
        team = Team.objects.create(name="Fallback FC")
        opponent = Team.objects.create(name="Image Opponent")
        ExternalTeamId.objects.create(
            team=opponent,
            provider="api_football",
            external_id="888001",
        )
        tournament = Tournament.objects.create(name="Fallback League")
        season = Season.objects.create(tournament=tournament, name="2026")
        Match.objects.create(
            home_team=team,
            away_team=opponent,
            tournament=tournament,
            season=season,
            start_timestamp=timezone.now() + timedelta(days=1),
            status="scheduled",
        )
        url = reverse(
            "web:team-detail",
            kwargs={"team_id": team.pk, "slug": team_slug(team)},
        )
        response = self.client.get(url, {"tab": "upcoming"})
        self.assertContains(response, "onerror=")
        self.assertContains(response, "Image Opponent"[0])
