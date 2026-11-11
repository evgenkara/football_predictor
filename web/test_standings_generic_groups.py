"""Regression tests: source group boundaries must survive to Match Center.

All examples use persisted snapshots; no provider HTTP, quota or production DB.
"""
from copy import deepcopy
from datetime import timedelta
from unittest.mock import patch

from django.test import SimpleTestCase, TestCase
from django.urls import reverse
from django.utils import timezone
from django.utils.translation import override

from football.models import ExternalTeamId, Match, Season, Team, Tournament, TournamentStandings
from web.services.match_center import _build_standings, _provider_standings_sections


def provider_row(team_id, team_name, rank, group=None):
    return {
        "rank": rank,
        "team": {"id": team_id, "name": team_name, "logo": None},
        "group": group,
        "all": {"played": 2, "win": 1, "draw": 0, "lose": 1,
                "goals": {"for": 2, "against": 1}},
        "points": 3,
        "goalsDiff": 1,
    }


class StandingsGroupParserTests(SimpleTestCase):
    def test_flattened_named_groups_are_split_without_reordering(self):
        data = [[
            provider_row(1, "A1", 1, "Group A"),
            provider_row(3, "B1", 1, "Group B"),
            provider_row(2, "A2", 2, "Group A"),
            provider_row(4, "B2", 2, "Group B"),
        ]]
        with override("ru"):
            result = _provider_standings_sections(data)
        self.assertEqual([s["label"] for s in result], ["Группа A", "Группа B"])
        self.assertEqual(
            [[r["team"]["name"] for r in s["rows"]] for s in result],
            [["A1", "A2"], ["B1", "B2"]],
        )

    def test_provider_array_boundaries_with_no_labels_remain_separate(self):
        data = [
            [provider_row(1, "A1", 1), provider_row(2, "A2", 2)],
            [provider_row(3, "B1", 1), provider_row(4, "B2", 2)],
        ]
        for language, expected in (
            ("ru", ["Таблица 1", "Таблица 2"]),
            ("uk", ["Таблиця 1", "Таблиця 2"]),
            ("en", ["Table 1", "Table 2"]),
        ):
            with self.subTest(language=language), override(language):
                result = _provider_standings_sections(data)
                self.assertEqual([s["label"] for s in result], expected)
                self.assertEqual([len(s["rows"]) for s in result], [2, 2])

    def test_flat_rank_resets_are_neutral_tables_not_fake_groups(self):
        data = [[
            provider_row(1, "A1", 1), provider_row(2, "A2", 2),
            provider_row(3, "A3", 3), provider_row(4, "B1", 1),
            provider_row(5, "B2", 2), provider_row(6, "B3", 3),
        ]]
        with override("ru"):
            result = _provider_standings_sections(data)
        self.assertEqual([s["label"] for s in result], ["Таблица 1", "Таблица 2"])
        self.assertEqual([len(s["rows"]) for s in result], [3, 3])
        self.assertEqual([s["rows"][0]["rank"] for s in result], [1, 1])

    def test_rank_ties_or_incomplete_sequences_are_not_split(self):
        for ranks in ((1, 1, 2, 1, 2), (1, 2, 4, 1, 2), (1, 2, 1)):
            with self.subTest(ranks=ranks):
                rows = [
                    provider_row(i + 1, f"Team {i}", rank)
                    for i, rank in enumerate(ranks)
                ]
                result = _provider_standings_sections([rows])
                self.assertEqual(len(result), 1)
                self.assertEqual(len(result[0]["rows"]), len(rows))

    def test_missing_group_identity_never_assigned_to_named_group(self):
        data = [[
            provider_row(1, "A1", 1, "Group A"),
            provider_row(2, "Unknown", 1),
            provider_row(3, "B1", 1, "Group B"),
        ]]
        with override("ru"):
            result = _provider_standings_sections(data)
        self.assertEqual(len(result), 3)
        self.assertEqual(result[1]["label"], "Таблица 2")
        self.assertEqual(
            [s["rows"][0]["team"]["name"] for s in result],
            ["A1", "Unknown", "B1"],
        )

    def test_single_league_unchanged(self):
        result = _provider_standings_sections([[
            provider_row(1, "A1", 1), provider_row(2, "A2", 2),
        ]])
        self.assertEqual(len(result), 1)
        self.assertEqual(result[0]["label"], "")


class SavedMultiGroupStandingsTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.league = Tournament.objects.create(
            name="European Youth Qualification",
            raw_data={"api_football": {"standings": True}},
        )
        cls.season = Season.objects.create(tournament=cls.league, name="2026")
        cls.teams = [
            Team.objects.create(name=name)
            for name in ("LUX U17", "ITA U17", "FRA U17", "GER U17")
        ]
        for team, external_id in zip(cls.teams, (71001, 71002, 71003, 71004)):
            ExternalTeamId.objects.create(
                team=team, provider="api_football", external_id=str(external_id),
            )
        cls.match = Match.objects.create(
            tournament=cls.league, season=cls.season,
            home_team=cls.teams[0], away_team=cls.teams[1],
            start_timestamp=timezone.now() + timedelta(days=1),
            status="scheduled",
        )
        cls.snap = TournamentStandings.objects.create(
            tournament=cls.league, season=cls.season,
            provider="api_football", league_external_id="90001",
            season_external_id="2026", fetched_at=timezone.now(),
            data={"response": [{"league": {
                "name": "European Youth Qualification",
                "standings": [
                    [provider_row(71001, "LUX U17", 1, "Group A"),
                     provider_row(71002, "ITA U17", 2, "Group A")],
                    [provider_row(71003, "FRA U17", 1, "Group B"),
                     provider_row(71004, "GER U17", 2, "Group B")],
                ],
            }}]},
        )

    def standings(self):
        return _build_standings(
            self.match, {team.pk: str(external_id)
                         for team, external_id in zip(
                             self.teams, (71001, 71002, 71003, 71004)
                         )},
        )

    def test_saved_arrays_render_two_independent_tables_in_html(self):
        for language, names in (
            ("ru", ("Группа A", "Группа B")),
            ("uk", ("Група A", "Група B")),
            ("en", ("Group A", "Group B")),
        ):
            with self.subTest(language=language), override(language):
                data = self.standings()
                self.assertTrue(data["available"])
                self.assertEqual(data["source"], "provider")
                self.assertEqual([s["label"] for s in data["display_groups"]], list(names))
                self.assertEqual([len(s["rows"]) for s in data["display_groups"]], [2, 2])
                self.assertEqual([s["rows"][0]["rank"] for s in data["display_groups"]], [1, 1])
                self.assertEqual(data["display_groups"][0]["rows"][0]["points"], 3)
                self.assertTrue(data["display_groups"][0]["rows"][0]["is_match_team"])
                self.assertFalse(data["display_groups"][1]["rows"][0]["is_match_team"])

                with patch("requests.sessions.Session.request", side_effect=AssertionError(
                    "Match Center must not fetch new provider data"
                )):
                    response = self.client.get(
                        reverse("web:match-detail", args=(self.match.pk,)),
                        HTTP_ACCEPT_LANGUAGE=language,
                    )
                self.assertEqual(response.status_code, 200)
                html = response.content.decode().split('id="standings"', 1)[-1]
                self.assertEqual(html.count('class="mc2-standings-group-heading"'), 2)
                self.assertEqual(html.count('class="mc2-table-wrap"'), 2)
                self.assertIn(names[0], html)
                self.assertIn(names[1], html)

    def test_single_flat_array_with_row_labels_keeps_groups(self):
        payload = deepcopy(self.snap.data)
        groups = payload["response"][0]["league"]["standings"]
        payload["response"][0]["league"]["standings"] = [groups[0] + groups[1]]
        self.snap.data = payload
        self.snap.save(update_fields=["data"])
        with override("ru"):
            result = self.standings()
        self.assertEqual([g["label"] for g in result["display_groups"]], ["Группа A", "Группа B"])
        self.assertEqual([len(g["rows"]) for g in result["display_groups"]], [2, 2])
        self.assertEqual([g["rows"][0]["rank"] for g in result["display_groups"]], [1, 1])

    def test_saved_flat_rank_resets_stay_separate_without_group_metadata(self):
        payload = deepcopy(self.snap.data)
        groups = payload["response"][0]["league"]["standings"]
        for row in groups[0] + groups[1]:
            row.pop("group", None)
        payload["response"][0]["league"]["standings"] = [groups[0] + groups[1]]
        self.snap.data = payload
        self.snap.save(update_fields=["data"])
        with override("ru"):
            result = self.standings()
        self.assertEqual([section["label"] for section in result["display_groups"]],
                         ["Таблица 1", "Таблица 2"])
        self.assertEqual([len(section["rows"]) for section in result["display_groups"]],
                         [2, 2])

    def test_single_ungrouped_league_remains_one_table(self):
        payload = deepcopy(self.snap.data)
        standings = payload["response"][0]["league"]["standings"]
        for row in standings[0]:
            row["group"] = ""
        payload["response"][0]["league"]["standings"] = [standings[0]]
        self.snap.data = payload
        self.snap.save(update_fields=["data"])
        with override("ru"):
            result = self.standings()
        self.assertEqual(len(result["display_groups"]), 1)
        self.assertEqual(result["display_groups"][0]["label"], "")
        self.assertEqual(len(result["rows"]), 2)
