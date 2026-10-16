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
from web.services.match_center import _build_standings, _build_standings_raw, _ukraine_second_group_key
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
            ("Persha Liga", 1, "Первая лига", "Перша ліга"),
            ("Druha Liga", 2, "Вторая лига", "Друга ліга"),
        ):
            entity = SimpleNamespace(
                name=canonical, country_code="UA",
                raw_data={"api_football": {"country": "Ukraine"}},
            )
            self.assertEqual(ukrainian_division(entity), division)
            self.assertEqual(localize_entity_name(entity, "tournament", "ru"), ru)
            self.assertEqual(localize_entity_name(entity, "tournament", "uk"), uk)
            if canonical in ("Persha Liga", "Druha Liga"):
                # Homepage filters a plain string, not the Tournament object.
                self.assertEqual(localize_entity_name(canonical, "tournament", "ru"), ru)
                self.assertEqual(localize_entity_name(canonical, "tournament", "uk"), uk)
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
        return _build_standings_raw(self.target, {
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

    def test_partially_unlabeled_provider_group_uses_verified_membership(self):
        payload = self.provider_record.data
        payload["response"][0]["league"]["standings"][0][1].pop("group", None)
        self.provider_record.data = payload
        self.provider_record.save(update_fields=["data"])
        with override("ru"):
            result = self._standings()
        self._assert_separated(result)
        # Dnister is an explicitly PFL-verified Group A participant in 2026/27.
        self.assertEqual(result["source"], "provider")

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


class RealProductionUkrainianSecondLeagueTests(TestCase):
    """Regression for PFL 2026/27 and the provider response visible on 16 Oct.

    Raw provider 'group' is only 'Second League' and the rank starts over
    at #1 halfway through an 18-row table. No row contains Group A/B.
    """

    @classmethod
    def setUpTestData(cls):
        cls.league = Tournament.objects.create(
            name="Druha Liga", country_code="UA",
            raw_data={"api_football": {"country": "Ukraine", "standings": True}},
        )
        cls.season = Season.objects.create(tournament=cls.league, name="2026")
        cls.group_a_names = (
            "Bratslav", "Dnister", "Nyva Vinnytsia", "Podillya",
            "Vilkhivtsi", "Sambir-Nyva-2", "Skala 1911", "Dinaz", "Rukh Lviv",
        )
        cls.group_b_names = (
            "Karbon Cherkasy", "Trostianets", "Avanhard Lozova", "Atlet Kyiv",
            "Poltava-2", "Rebel Kyiv", "Oleksandriya-2",
            "Metalurh Zaporizhzhia", "Penuel Kryvyi Rih",
        )
        cls.teams = {}
        for index, name in enumerate(cls.group_a_names + cls.group_b_names, start=1):
            team = Team.objects.create(name=name)
            cls.teams[name] = team
            ExternalTeamId.objects.create(
                team=team, provider="api_football",
                external_id=str(700000 + index),
            )
        cls.target = Match.objects.create(
            home_team=cls.teams["Penuel Kryvyi Rih"],
            away_team=cls.teams["Karbon Cherkasy"],
            tournament=cls.league, season=cls.season,
            status="scheduled", start_timestamp=timezone.now() + timedelta(days=1),
            raw_data={"api_football": {"league": {"round": "Regular Season - 10"}}},
        )
        # The real canonical fixture feed may have only "Regular Season - N".
        for home, away in (("Bratslav", "Dnister"),
                           ("Penuel Kryvyi Rih", "Karbon Cherkasy")):
            Match.objects.create(
                home_team=cls.teams[home], away_team=cls.teams[away],
                tournament=cls.league, season=cls.season,
                status="finished", start_timestamp=timezone.now()-timedelta(days=1),
                home_score=2, away_score=1,
                raw_data={"api_football": {"league": {"round": "Regular Season - 9"}}},
            )
        cls.points_a = (23, 17, 16, 13, 12, 10, 8, 7, 4)
        cls.points_b = (18, 13, 13, 12, 11, 11, 10, 9, 5)
        rows = []
        for names, points in ((cls.group_a_names, cls.points_a),
                              (cls.group_b_names, cls.points_b)):
            for rank, (name, score) in enumerate(zip(names, points), start=1):
                native_id = ExternalTeamId.objects.get(
                    team=cls.teams[name], provider="api_football",
                ).external_id
                rows.append({
                    "rank": rank,
                    "team": {"id": int(native_id), "name": name},
                    "group": "Second League", "points": score,
                    "goalsDiff": 0,
                    "all": {
                        "played": 9, "win": 0, "draw": 0, "lose": 0,
                        "goals": {"for": 0, "against": 0},
                    },
                })
        cls.snapshot = TournamentStandings.objects.create(
            tournament=cls.league, season=cls.season,
            provider="api_football", league_external_id="336",
            season_external_id="2026", fetched_at=timezone.now(),
            data={"response": [{"league": {
                "name": "Second League", "standings": [rows],
            }}]},
        )

    def standings(self):
        return _build_standings(
            self.target,
            {
                self.teams["Penuel Kryvyi Rih"].pk: "700018",
                self.teams["Karbon Cherkasy"].pk: "700010",
            },
        )

    def test_real_flattened_provider_groups_and_both_language_surfaces(self):
        for lang, expected_name, expected_a, expected_b in (
            ("ru", "Вторая лига", "Группа А", "Группа Б"),
            ("uk", "Друга ліга", "Група А", "Група Б"),
        ):
            with self.subTest(lang=lang), override(lang):
                rows = self.standings()
                self.assertTrue(rows["available"])
                self.assertEqual(rows["source"], "provider")
                self.assertEqual([g["key"] for g in rows["display_groups"]], ["A", "B"])
                self.assertEqual(
                    [[r["team_name"] for r in g["rows"]] for g in rows["display_groups"]],
                    [list(self.group_a_names), list(self.group_b_names)],
                )
                self.assertEqual(rows["display_groups"][0]["rows"][0]["points"], 23)
                self.assertEqual(rows["display_groups"][1]["rows"][0]["points"], 18)
                self.assertEqual(rows["display_groups"][0]["rows"][0]["rank"], 1)
                self.assertEqual(rows["display_groups"][1]["rows"][0]["rank"], 1)
            response = self.client.get(
                reverse("web:match-detail", args=(self.target.pk,)),
                HTTP_ACCEPT_LANGUAGE=lang,
            )
            self.assertEqual(response.status_code, 200)
            html = response.content.decode()
            self.assertIn(expected_name, html)
            self.assertIn(expected_a, html)
            self.assertIn(expected_b, html)
            self.assertEqual(html.count('class="mc2-table"'), 2)

    def test_provider_list_order_does_not_define_group_letter(self):
        stored = self.snapshot.data
        flat = stored["response"][0]["league"]["standings"][0]
        stored["response"][0]["league"]["standings"] = [flat[9:], flat[:9]]
        self.snapshot.data = stored
        self.snapshot.save(update_fields=["data"])
        with override("ru"):
            groups = self.standings()["display_groups"]
        self.assertEqual(groups[0]["rows"][0]["team_name"], "Bratslav")
        self.assertEqual(groups[1]["rows"][0]["team_name"], "Karbon Cherkasy")

    def test_legacy_null_avanhard_row_does_not_hide_group_b(self):
        payload = self.snapshot.data
        row = payload["response"][0]["league"]["standings"][0][11]
        self.assertEqual(row["team"]["name"], "Avanhard Lozova")
        row["team"] = {"id": None, "name": None}
        row.update({"rank": 7, "points": 4, "goalsDiff": -3})
        row["all"] = {
            "played": 5, "win": 1, "draw": 1, "lose": 3,
            "goals": {"for": 4, "against": 7},
        }
        self.snapshot.data = payload
        self.snapshot.save(update_fields=["data"])
        with override("ru"):
            data = self.standings()
        self.assertTrue(data["available"])
        self.assertEqual(data["source"], "provider")
        self.assertEqual([g["key"] for g in data["display_groups"]], ["A", "B"])
        self.assertEqual(
            len([row for row in data["display_groups"][1]["rows"]
                 if row["team_name"] == "Avanhard Lozova"]), 1,
        )

    def test_unverified_season_does_not_use_2026_roster(self):
        self.snapshot.season_external_id = "2025"
        self.snapshot.save(update_fields=["season_external_id"])
        with override("ru"):
            data = self.standings()
        # With no explicit group labels in provider rows, only stored
        # season-2026 PFL identities are authorized to split this table.
        self.assertEqual(data["source"], "official_participants")
        self.assertFalse(data["complete"])
        self.assertEqual([len(x["rows"]) for x in data["display_groups"]], [9, 9])

    def test_canonical_regular_season_fallback_uses_only_same_group_fixtures(self):
        self.snapshot.delete()
        with override("uk"):
            data = self.standings()
        self.assertTrue(data["available"])
        self.assertEqual(data["source"], "official_participants")
        self.assertFalse(data["complete"])
        groups = data["display_groups"]
        self.assertEqual([g["key"] for g in groups], ["A", "B"])
        self.assertEqual([len(g["rows"]) for g in groups], [9, 9])
        self.assertEqual(
            [{r["team_name"] for r in g["rows"]} for g in groups],
            [set(self.group_a_names), set(self.group_b_names)],
        )
        self.assertTrue(all(row["rank"] is None and row["points"] is None
                            for row in data["rows"]))
        self.assertEqual([g["label"] for g in groups], ["Група А", "Група Б"])

    def test_unverified_unknown_team_in_2026_snapshot_fails_closed(self):
        payload = self.snapshot.data
        payload["response"][0]["league"]["standings"][0][0]["team"]["name"] = "Unknown Kyiv Newcomer"
        self.snapshot.data = payload
        self.snapshot.save(update_fields=["data"])
        with override("ru"):
            data = self.standings()
        self.assertEqual(data["source"], "official_participants")
        self.assertEqual(len(data["display_groups"]), 2)
        self.assertEqual(len(data["rows"]), 18)
        self.assertFalse(data["complete"])

    def test_screenshot_regression_only_one_group_with_two_finished_teams(self):
        # Production screenshot: Group Б has just two rows and Group A is
        # absent because there is no usable provider standings snapshot.
        self.snapshot.delete()
        Match.objects.filter(
            tournament=self.league, season=self.season,
            status="finished", home_team__name="Bratslav",
        ).delete()
        for lang, group_a, group_b in (
            ("ru", "Группа А", "Группа Б"),
            ("uk", "Група А", "Група Б"),
        ):
            with self.subTest(lang=lang), override(lang):
                value = self.standings()
                self.assertTrue(value["available"])
                self.assertEqual(value["source"], "official_participants")
                self.assertEqual([g["key"] for g in value["display_groups"]], ["A", "B"])
                self.assertEqual([len(g["rows"]) for g in value["display_groups"]], [9, 9])
                self.assertEqual(len(value["rows"]), 18)
                self.assertEqual(value["verified_stat_rows"], 0)
                self.assertFalse(value["complete"])
                self.assertTrue(all(row["rank"] is None and row["points"] is None
                                    for row in value["rows"]))
            response = self.client.get(
                reverse("web:match-detail", args=(self.target.pk,)),
                HTTP_ACCEPT_LANGUAGE=lang,
            )
            self.assertEqual(response.status_code, 200)
            html = response.content.decode()
            self.assertIn(group_a, html)
            self.assertIn(group_b, html)
            self.assertEqual(html.count('class="mc2-table"'), 2)
            self.assertIn("непол" if lang == "ru" else "непов", html.lower())

    def _seed_saved_official_pfl_tables(self, *, only_a=False, invalid=False):
        from provider_data.models import Provider, ProviderRawSnapshot

        provider = Provider.objects.create(
            slug="pfl_official", name="Official Ukrainian PFL",
            is_enabled=False,
        )
        names = {
            "A": (
                "БРАЦЛАВ", "ДНІСТЕР", "НИВА", "ПОДІЛЛЯ",
                "ВІЛЬХІВЦІ", "САМБІР-НИВА-2", "СКАЛА 1911",
                "ДІНАЗ", "РУХ",
            ),
            "B": (
                "КАРБОН", "ТРОСТЯНЕЦЬ", "АВАНГАРД", "АТЛЕТ",
                "ПОЛТАВА-2", "РЕБЕЛ", "ОЛЕКСАНДРІЯ-2",
                "МЕТАЛУРГ", "ПЕНУЕЛ",
            ),
        }
        for key in ("A",) if only_a else ("A", "B"):
            rows = []
            for rank, name in enumerate(names[key], start=1):
                wins = 9 - rank
                losses = 8 - wins
                rows.append({
                    "teamId": 800000 + (0 if key == "A" else 100) + rank,
                    "team": name,
                    "position": rank,
                    "matches": 8,
                    "wins": wins,
                    "draws": 0,
                    "losses": losses,
                    "goalsFor": wins,
                    "goalsAgainst": losses,
                    "goalDiff": wins - losses,
                    "points": wins * 3,
                    "logo": "",
                })
            if invalid and key == "B":
                rows[1]["team"] = "НЕВІДОМИЙ КЛУБ"
            ProviderRawSnapshot.objects.create(
                provider=provider, capability="standings",
                endpoint="/standing-json-tv/2" + key.lower(),
                semantic_status="success", fetched_at=timezone.now(),
                payload=rows,
            )

    def test_saved_official_pfl_snapshots_repair_two_team_table_without_http(self):
        self.snapshot.delete()
        Match.objects.filter(
            tournament=self.league, season=self.season,
            status="finished", home_team__name="Bratslav",
        ).delete()
        self._seed_saved_official_pfl_tables()
        for lang, group_a, group_b in (
            ("ru", "Группа А", "Группа Б"),
            ("uk", "Група А", "Група Б"),
        ):
            with self.subTest(lang=lang), override(lang):
                data = self.standings()
                self.assertEqual(data["source"], "pfl_official_saved")
                self.assertTrue(data["complete"])
                self.assertEqual(data["verified_stat_rows"], 18)
                self.assertEqual([len(g["rows"]) for g in data["display_groups"]], [9, 9])
                self.assertEqual([g["label"] for g in data["display_groups"]], [group_a, group_b])
                self.assertEqual(
                    [g["rows"][0]["points"] for g in data["display_groups"]],
                    [24, 24],
                )
                self.assertEqual(
                    [g["rows"][0]["team_name"] for g in data["display_groups"]],
                    ["Bratslav", "Karbon Cherkasy"],
                )
                self.assertTrue(all(row["team_id"] is None for row in data["rows"]))
            response = self.client.get(
                reverse("web:match-detail", args=(self.target.pk,)),
                HTTP_ACCEPT_LANGUAGE=lang,
            )
            self.assertEqual(response.status_code, 200)
            html = response.content.decode()
            self.assertIn(group_a, html)
            self.assertIn(group_b, html)
            self.assertEqual(html.count('class="mc2-table"'), 2)

    def test_partial_pfl_snapshots_keep_full_roster_without_invented_results(self):
        self.snapshot.delete()
        self._seed_saved_official_pfl_tables(only_a=True)
        data = self.standings()
        self.assertEqual(data["source"], "official_participants")
        self.assertEqual([len(g["rows"]) for g in data["display_groups"]], [9, 9])
        self.assertTrue(all(row["points"] is None for row in data["rows"]))

    def test_saved_pfl_numeric_strings_and_verified_logo_paths(self):
        from provider_data.models import ProviderRawSnapshot
        self.snapshot.delete()
        self._seed_saved_official_pfl_tables()
        for snapshot in ProviderRawSnapshot.objects.all():
            payload = snapshot.payload
            for row in payload:
                for field in (
                    "teamId", "position", "matches", "wins", "draws",
                    "losses", "goalsFor", "goalsAgainst", "goalDiff", "points",
                ):
                    row[field] = str(row[field])
                row["logo"] = (
                    f"https://pfl.ua/upload/tv/2"
                    f"{'a' if snapshot.endpoint.endswith('2a') else 'b'}/"
                    f"{row['teamId']}.png"
                )
            snapshot.payload = payload
            snapshot.save(update_fields=["payload"])
        with override("uk"):
            data = self.standings()
        self.assertEqual(data["source"], "pfl_official_saved")
        self.assertEqual(data["display_groups"][0]["rows"][0]["points"], 24)
        self.assertEqual(
            data["display_groups"][0]["rows"][0]["team_logo"],
            "https://pfl.ua/upload/tv/2a/800001.png",
        )


    def test_all_eighteen_roster_names_localized_with_no_numeric_data(self):
        from web.templatetags.entity_names import localize_entity_name
        self.snapshot.delete()
        for lang in ("ru", "uk"):
            with self.subTest(lang=lang), override(lang):
                data = self.standings()
                self.assertEqual([len(g["rows"]) for g in data["display_groups"]], [9, 9])
                for row in data["rows"]:
                    name = row["team_name"]
                    with self.subTest(lang=lang, team=name):
                        self.assertEqual(
                            row["team_display_name"],
                            localize_entity_name(name, "team", lang),
                        )
                        self.assertNotEqual(row["team_display_name"], name)

    def test_verified_projected_pfl_logo_survives_sparse_match_data(self):
        self.snapshot.delete()
        team = self.teams["Karbon Cherkasy"]
        team.raw_data = {
            "pfl_official_logo": {
                "provider": "pfl_official",
                "identity_verified": True,
                "team_external_id": "812345",
                "group": "2b",
                "url": "https://pfl.ua/upload/tv/2b/812345.png",
                "source": "/standing-json-tv/2b",
            },
        }
        team.save(update_fields=["raw_data"])
        with override("ru"):
            data = self.standings()
        row = next(r for r in data["display_groups"][1]["rows"]
                   if r["team_name"] == "Karbon Cherkasy")
        self.assertEqual(row["team_display_name"], "Карбон Черкассы")
        self.assertEqual(row["team_logo"], "https://pfl.ua/upload/tv/2b/812345.png")
        self.assertFalse(data["complete"])

    def test_standings_html_shows_official_goals_and_localized_names(self):
        self.snapshot.delete()  # use saved PFL source, not complete API-Football test table
        self._seed_saved_official_pfl_tables()
        for lang, team_name in (
            ("ru", "Карбон Черкассы"),
            ("uk", "Карбон Черкаси"),
        ):
            response = self.client.get(
                reverse("web:match-detail", args=(self.target.pk,)),
                HTTP_ACCEPT_LANGUAGE=lang,
            )
            self.assertEqual(response.status_code, 200)
            html = response.content.decode()
            self.assertIn(team_name, html)
            self.assertIn("З:П", html)
            self.assertIn('<td class="secondary">8:0</td>', html)  # seeded official row: 8 for, 0 against
            self.assertEqual(html.count('class="mc2-table"'), 2)

    def test_unknown_official_pfl_name_quarantines_stored_snapshots(self):
        self.snapshot.delete()
        self._seed_saved_official_pfl_tables(invalid=True)
        data = self.standings()
        self.assertEqual(data["source"], "official_participants")
        self.assertFalse(data["complete"])
        self.assertEqual(len(data["rows"]), 18)
