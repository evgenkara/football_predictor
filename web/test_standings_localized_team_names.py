"""League standings localization in HTML and JSON, using only verified identity.

The source name remains available under team_name and club/native IDs are not
modified. This test covers provider tables and canonical-results fallback.
"""
from datetime import timedelta

from django.test import TestCase
from django.urls import reverse
from django.utils import timezone
from django.utils.translation import override

from football.models import ExternalTeamId, Match, Season, Team, Tournament, TournamentStandings
from web.services.match_center import _build_standings


class MatchStandingsLocalizedNamesTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.league = Tournament.objects.create(
            name="Premier League",
            raw_data={"api_football": {"standings": True}},
        )
        cls.season = Season.objects.create(tournament=cls.league, name="2026/27")
        cls.home = Team.objects.create(name="Huddersfield")
        cls.away = Team.objects.create(name="Doncaster")
        ExternalTeamId.objects.create(team=cls.home, provider="api_football", external_id="600101")
        ExternalTeamId.objects.create(team=cls.away, provider="api_football", external_id="600202")
        cls.fixture = Match.objects.create(
            home_team=cls.home, away_team=cls.away,
            tournament=cls.league, season=cls.season,
            start_timestamp=timezone.now() + timedelta(days=1),
            status="scheduled",
        )
        Match.objects.create(
            home_team=cls.home, away_team=cls.away,
            tournament=cls.league, season=cls.season,
            start_timestamp=timezone.now() - timedelta(days=1),
            status="finished", home_score=2, away_score=1,
        )
        rows = []
        for rank, native_id, name, points in (
            (1, 600101, "Huddersfield", 3),
            (2, 600202, "Doncaster", 0),
        ):
            rows.append({
                "rank": rank,
                "team": {"id": native_id, "name": name, "logo": None},
                "all": {"played": 1, "win": int(rank == 1),
                        "draw": 0, "lose": int(rank == 2),
                        "goals": {"for": 2 if rank == 1 else 1,
                                  "against": 1 if rank == 1 else 2}},
                "points": points, "goalsDiff": 3 if rank == 1 else -3,
            })
        TournamentStandings.objects.create(
            tournament=cls.league, season=cls.season,
            provider="api_football", league_external_id="39",
            season_external_id="2026",
            fetched_at=timezone.now(),
            data={"response": [{"league": {"name": "Premier League",
                                             "standings": [rows]}}]},
        )

    def test_provider_standings_html_and_source_identity(self):
        for lang, name in (("ru", "Хаддерсфилд"), ("uk", "Гаддерсфілд")):
            with self.subTest(lang=lang):
                with override(lang):
                    data = _build_standings(
                        self.fixture, {self.home.pk: "600101", self.away.pk: "600202"}
                    )
                self.assertTrue(data["available"])
                self.assertEqual(data["rows"][0]["team_name"], "Huddersfield")
                self.assertEqual(data["rows"][0]["team_display_name"], name)
                self.assertEqual(str(data["rows"][0]["team_id"]), "600101")

                response = self.client.get(
                    reverse("web:match-detail", args=(self.fixture.pk,)),
                    HTTP_ACCEPT_LANGUAGE=lang,
                )
                self.assertEqual(response.status_code, 200)
                self.assertContains(response, f"<strong>{name}</strong>", html=True)
                self.assertNotContains(response, "<strong>Huddersfield</strong>")

    def test_canonical_results_fallback_is_localized(self):
        TournamentStandings.objects.all().delete()
        for lang, name in (("ru", "Хаддерсфилд"), ("uk", "Гаддерсфілд")):
            with self.subTest(lang=lang), override(lang):
                data = _build_standings(
                    self.fixture, {self.home.pk: "600101", self.away.pk: "600202"}
                )
                self.assertTrue(data["available"])
                self.assertEqual(data["source"], "canonical_results")
                team_row = next(x for x in data["rows"] if x["team_name"] == "Huddersfield")
                self.assertEqual(team_row["team_display_name"], name)
                self.assertEqual(str(team_row["team_id"]), "600101")

    def test_unknown_provider_team_does_not_receive_a_guessed_translation(self):
        TournamentStandings.objects.all().delete()
        TournamentStandings.objects.create(
            tournament=self.league, season=self.season,
            provider="api_football", league_external_id="39",
            season_external_id="2026", fetched_at=timezone.now(),
            data={"response": [{"league": {"standings": [[{
                "rank": 1, "team": {"id": 999999, "name": "Unknown Club 2026"},
                "all": {"played": 0}, "points": 0,
            }]]}}]},
        )
        with override("ru"):
            data = _build_standings(
                self.fixture, {self.home.pk: "600101", self.away.pk: "600202"}
            )
        self.assertTrue(data["available"])
        self.assertEqual(data["rows"][0]["team_name"], "Unknown Club 2026")
        self.assertEqual(data["rows"][0]["team_display_name"], "Unknown Club 2026")
