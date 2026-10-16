"""Ukraine Persha/Druha Liha presentation and separate Group A/B standings.

Source: API-Football persisted standings and canonical saved match results.
All tests offline: no network, quotas or production writes.
"""
from datetime import timedelta
from types import SimpleNamespace

from django.test import SimpleTestCase, TestCase
from django.urls import reverse
from django.utils import timezone
from django.utils.translation import override

from football.models import (
    ExternalTeamId, Match, Season, Team, Tournament, TournamentStandings,
)
from web.services.match_center import _build_standings, _ukraine_second_group_key
from web.services.tournaments import tournament_presentation
from web.templatetags.entity_names import localize_entity_name, ukrainian_division


class UkrainianDivisionGroupParserTests(SimpleTestCase):
    def test_explicit_english_and_cyrillic_group_labels(self):
        for source, expected in (
            ("Group A", "A"),
            ("Group A - 1", "A"),
            ("Group B - 9", "B"),
            ("Група А", "A"),
            ("Група Б - 2", "B"),
            ("Группа А: тур 3", "A"),
            ("Группа Б", "B"),
        ):
            with self.subTest(source=source):
                self.assertEqual(_ukraine_second_group_key(source), expected)

    def test_unlabeled_rounds_never_guess_a_group(self):
        for source in (None, "", "Regular Season - 1", "Group C", "Group", "Play-offs"):
            with self.subTest(source=source):
                self.assertIsNone(_ukraine_second_group_key(source))


class UkraineClubAndCompetitionNameTests(SimpleTestCase):
    def test_three_exact_production_names(self):
        expected = (
            ("1. FC Köln", "Кёльн", "Кельн", "FC Cologne"),
            ("QPR", "Куинз Парк Рейнджерс", "Квінз Парк Рейнджерс", "Queens Park Rangers"),
            ("Celta de Vigo II", "Сельта Виго 2", "Сельта Віго 2", "Celta de Vigo II"),
        )
        for canonical, russian, ukrainian, english in expected:
            self.assertEqual(localize_entity_name(canonical, "team", "ru"), russian)
            self.assertEqual(localize_entity_name(canonical, "team", "uk"), ukrainian)
            self.assertEqual(localize_entity_name(canonical, "team", "en"), english)

    def test_league_labels_require_ukraine_identity(self):
        for canonical, division, ru, uk in (
            ("First League", 1, "Первая лига", "Перша ліга"),
            ("Second League", 2, "Вторая лига", "Друга ліга"),
            ("Persha Liha", 1, "Первая лига", "Перша ліга"),
            ("Druha Liha", 2, "Вторая лига", "Друга ліга"),
        ):
            entity = SimpleNamespace(
                name=canonical, country_code="UA",
                raw_data={"api_football": {"country": "Ukraine"}},
            )
            self.assertEqual(ukrainian_division(entity), division)
            self.assertEqual(localize_entity_name(entity, "tournament", "ru"), ru)
            self.assertEqual(localize_entity_name(entity, "tournament", "uk"), uk)
            with override("uk"):
                self.assertIn(uk, tournament_presentation(entity).title)
            for foreign in ("PL", "GB"):
                outsider = SimpleNamespace(
                    name=canonical, country_code=foreign, raw_data={},
                )
                self.assertIsNone(ukrainian_division(outsider))
                if canonical in ("First League", "Second League"):
                    self.assertEqual(
                        localize_entity_name(outsider, "tournament", "ru"), canonical
                    )


class UkrainianSecondLeagueStandingsTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.league = Tournament.objects.create(
            name="Second League", country_code="UA",
            raw_data={"api_football": {"country": "Ukraine", "standings": True}},
        )
        cls.season = Season.objects.create(
            tournament=cls.league, name="2026/27",
        )
        cls.a1 = Team.objects.create(name="Bratslav")
        cls.a2 = Team.objects.create(name="Dnister")
        cls.b1 = Team.objects.create(name="Carbon Cherkasy")
        cls.b2 = Team.objects.create(name="Atlet Kyiv")
        for team, external_id in (
            (cls.a1, "60001"), (cls.a2, "60002"),
            (cls.b1, "60003"), (cls.b2, "60004"),
        ):
            ExternalTeamId.objects.create(
                team=team, provider="api_football", external_id=external_id,
            )
        start = timezone.now()
        cls.target = Match.objects.create(
            home_team=cls.a1, away_team=cls.a2,
            tournament=cls.league, season=cls.season,
            start_timestamp=start + timedelta(days=1), status="scheduled",
            raw_data={"api_football": {"league": {"round": "Group A - 2"}}},
        )
        Match.objects.create(
            home_team=cls.a1, away_team=cls.a2,
            tournament=cls.league, season=cls.season,
            start_timestamp=start - timedelta(days=1),
            status="finished", home_score=2, away_score=1,
            raw_data={"api_football": {"league": {"round": "Group A - 1"}}},
        )
        Match.objects.create(
            home_team=cls.b1, away_team=cls.b2,
            tournament=cls.league, season=cls.season,
            start_timestamp=start - timedelta(days=1),
            status="finished", home_score=0, away_score=1,
            raw_data={"api_football": {"league": {"round": "Group B - 1"}}},
        )
        def row(team, ext_id, rank, group, points, goals_for, goals_against):
            return {
                "rank": rank, "team": {"id": int(ext_id), "name": team.name},
                "group": group, "points": points, "goalsDiff": goals_for - goals_against,
                "all": {
                    "played": 1, "win": int(points == 3), "draw": 0,
                    "lose": int(points == 0),
                    "goals": {"for": goals_for, "against": goals_against},
                },
            }
        cls.provider_groups = [
            [row(cls.a1, "60001", 1, "Group A", 3, 2, 1),
             row(cls.a2, "60002", 2, "Group A", 0, 1, 2)],
            [row(cls.b2, "60004", 1, "Group B", 3, 1, 0),
             row(cls.b1, "60003", 2, "Group B", 0, 0, 1)],
        ]
        cls.provider_record = TournamentStandings.objects.create(
            tournament=cls.league, season=cls.season,
            provider="api_football", league_external_id="336",
            season_external_id="2026", fetched_at=timezone.now(),
            data={"response": [{
                "league": {"name": "Second League", "standings": cls.provider_groups},
            }]},
        )

    def _standings(self):
        return _build_standings(self.target, {
            self.a1.pk: "60001", self.a2.pk: "60002",
        })

    def _assert_separated(self, data):
        self.assertTrue(data["available"])
        self.assertEqual([g["key"] for g in data["display_groups"]], ["A", "B"])
        self.assertEqual(
            [{r["team_name"] for r in g["rows"]} for g in data["display_groups"]],
            [{"Bratslav", "Dnister"}, {"Carbon Cherkasy", "Atlet Kyiv"}],
        )
        self.assertEqual([g["rows"][0]["points"] for g in data["display_groups"]], [3, 3])
        self.assertEqual(len(data["rows"]), 4)

    def test_provider_tables_ru_uk_and_html_are_separate(self):
        for lang, group_a, group_b in (
            ("ru", "Группа А", "Группа Б"),
            ("uk", "Група А", "Група Б"),
            ("en", "Group A", "Group B"),
        ):
            with self.subTest(lang=lang), override(lang):
                result = self._standings()
                self._assert_separated(result)
                self.assertEqual(
                    [g["label"] for g in result["display_groups"]],
                    [group_a, group_b],
                )
                self.assertEqual(result["source"], "provider")
                self.assertEqual(result["rows"][0]["team_id"], 60001)
            response = self.client.get(
                reverse("web:match-detail", args=(self.target.pk,)),
                HTTP_ACCEPT_LANGUAGE=lang,
            )
            self.assertEqual(response.status_code, 200)
            html = response.content.decode().split('id="standings"', 1)[-1]
            self.assertIn(group_a, html)
            self.assertIn(group_b, html)
            self.assertEqual(html.count('class="mc2-table"'), 2)

    def test_canonical_fallback_never_combines_cross_group_results(self):
        self.provider_record.delete()
        with override("uk"):
            result = self._standings()
            self._assert_separated(result)
            self.assertEqual(result["source"], "canonical_results")
            self.assertEqual(
                [g["label"] for g in result["display_groups"]],
                ["Група А", "Група Б"],
            )
            self.assertEqual(result["display_groups"][0]["rows"][0]["points"], 3)
            self.assertEqual(result["display_groups"][1]["rows"][0]["points"], 3)

    def test_partially_unlabeled_provider_group_is_not_guessed(self):
        payload = self.provider_record.data
        payload["response"][0]["league"]["standings"][0][1].pop("group", None)
        self.provider_record.data = payload
        self.provider_record.save(update_fields=["data"])
        with override("ru"):
            result = self._standings()
        self._assert_separated(result)
        self.assertEqual(result["source"], "canonical_results")

    def test_missing_provider_group_metadata_falls_back_to_labeled_fixtures(self):
        payload = self.provider_record.data
        for group in payload["response"][0]["league"]["standings"]:
            for row in group:
                row.pop("group", None)
        self.provider_record.data = payload
        self.provider_record.save(update_fields=["data"])
        with override("ru"):
            result = self._standings()
        self._assert_separated(result)
        self.assertEqual(result["source"], "canonical_results")
