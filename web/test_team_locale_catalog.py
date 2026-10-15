"""End-to-end identity-keyed RU/UK/EN localization using local PostgreSQL teams.

All provider HTTP mocked by omission: the code reads only Team and
ExternalTeamId. No mutations to football models.
"""
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from django.core.management.base import CommandError
from django.test import TestCase
from django.urls import reverse
from django.utils.translation import override

from football.models import ExternalTeamId, Team
from web.management.commands.team_locale_catalog import (
    _read_json, _write_json, build_verified_overrides, export_roster,
)
from web.templatetags.entity_names import (
    _team_id_catalog, identity_team_search_ids, team_name_i18n,
)


class PublishedTeamLocaleManifestTests(TestCase):
    def test_published_clubs_have_unique_ids_and_complete_locales(self):
        from web.templatetags.entity_names import TEAM_ID_CATALOG

        manifest = json.loads(TEAM_ID_CATALOG.read_text(encoding="utf-8"))
        rows = manifest["teams"]
        self.assertEqual(manifest["version"], 1)
        self.assertGreaterEqual(len(rows), 1176)
        self.assertEqual(len({r["team_id"] for r in rows}), len(rows))
        for row in rows:
            self.assertGreater(row["team_id"], 0)
            for key in ("canonical_name", "ru", "uk", "en"):
                self.assertTrue(str(row[key]).strip(), (row["team_id"], key))
            self.assertNotIn("(жен.)", row["ru"])
            self.assertNotIn("(жін.)", row["uk"])

    def test_active_football_names_match_editorial_conventions(self):
        from types import SimpleNamespace

        samples = (
            (5155, "FC Iberia 1999", "Иберия 1999", "Іберія 1999"),
            (4544, "Ferencvarosi TC", "Ференцварош", "Ференцварош"),
            (4651, "FK Crvena Zvezda", "Црвена Звезда", "Црвена Звезда"),
            (758, "Kashima", "Касима Антлерс", "Касіма Антлерс"),
            (5386, "Corinthians W", "Коринтианс Ж", "Корінтіанс Ж"),
        )
        for pk, name, ru, uk in samples:
            team = SimpleNamespace(pk=pk, name=name, country_code="", gender="")
            with self.subTest(team=pk), override("ru"):
                self.assertEqual(team_name_i18n(team), ru)
            with self.subTest(team=pk), override("uk"):
                self.assertEqual(team_name_i18n(team), uk)

    def test_240_active_club_labels_retain_native_provider_ids(self):
        from web.templatetags.entity_names import TEAM_ID_CATALOG
        manifest = json.loads(TEAM_ID_CATALOG.read_text(encoding="utf-8"))
        rows = [r for r in manifest["teams"] if r.get("verified_provider_ids", {}).get("api_football")]
        self.assertGreaterEqual(len(rows), 240)
        self.assertEqual(len({r["team_id"] for r in rows}), len(rows))
        for row in rows:
            self.assertTrue(row["canonical_name"].strip())
            self.assertTrue(str(row["verified_provider_ids"]["api_football"]).isdigit())

    def test_batch2_conventional_and_youth_names_render(self):
        from types import SimpleNamespace

        examples = (
            (3036, "Atletico Torque", "Монтевидео Сити Торке", "Монтевідео Сіті Торке"),
            (449, "Leicester", "Лестер", "Лестер"),
            (465, "Boca Juniors", "Бока Хуниорс", "Бока Хуніорс"),
            (10318, "Germany U17 W", "Германия U17 Ж", "Німеччина U17 Ж"),
            (12086, "Puerto Rico W U17", "Пуэрто-Рико U17 Ж", "Пуерто-Рико U17 Ж"),
        )
        for team_id, name, ru, uk in examples:
            obj = SimpleNamespace(pk=team_id, name=name, country_code="", gender="")
            with self.subTest(pk=team_id), override("ru"):
                self.assertEqual(team_name_i18n(obj), ru)
            with self.subTest(pk=team_id), override("uk"):
                self.assertEqual(team_name_i18n(obj), uk)

    def test_active_batch3_names_retain_provider_identity_and_football_spelling(self):
        from types import SimpleNamespace

        cases = (
            (7819, "Recreativo Huelva", "Рекреативо Уэльва", "Рекреатіво Уельва", "9410"),
            (3365, "Elfen Saitama W", "Эльфен Сайтама Ж", "Ельфен Сайтама Ж", "16946"),
            (13770, "Club Nacional de Football W", "Насьональ Монтевидео Ж", "Насьйональ Монтевідео Ж", "22549"),
            (1524, "Alloa Athletic", "Аллоа Атлетик", "Аллоа Атлетік", "1391"),
            (4005, "Luton", "Лутон Таун", "Лутон Таун", "1359"),
        )
        catalog = _team_id_catalog()
        for team_id, name, ru, uk, api_id in cases:
            record = catalog[team_id]
            self.assertEqual(record["canonical_name"], name)
            self.assertEqual(record["verified_provider_ids"]["api_football"], api_id)
            team = SimpleNamespace(
                pk=team_id, name=name, country_code="", gender="",
            )
            with self.subTest(team_id=team_id), override("ru"):
                self.assertEqual(team_name_i18n(team), ru)
            with self.subTest(team_id=team_id), override("uk"):
                self.assertEqual(team_name_i18n(team), uk)

    def test_female_clubs_use_same_short_suffix_in_both_languages(self):
        from web.templatetags.entity_names import TEAM_ID_CATALOG

        rows = json.loads(TEAM_ID_CATALOG.read_text(encoding="utf-8"))["teams"]
        female = [
            row for row in rows
            if row["canonical_name"].endswith((" W", " Women", " Ladies"))
        ]
        self.assertGreaterEqual(len(female), 90)
        for row in female:
            self.assertTrue(row["ru"].endswith(" Ж"), row)
            self.assertTrue(row["uk"].endswith(" Ж"), row)


class FootballNameQualityTests(TestCase):
    def test_hamburger_is_hamburg_not_burger_by_real_identity(self):
        from types import SimpleNamespace

        teams = (
            (106, "Hamburger SV", "DE", "M", "Гамбург", "Гамбург"),
            (2646, "Hamburger SV", "", "", "Гамбург", "Гамбург"),
            (3635, "Hamburger SV II", "", "", "Гамбург II", "Гамбург II"),
            (688, "Hamburger SV U19", "", "", "Гамбург U19", "Гамбург U19"),
            (1144, "Hamburger SV W", "", "", "Гамбург Ж", "Гамбург Ж"),
        )
        for pk, name, country, gender, ru, uk in teams:
            team = SimpleNamespace(pk=pk, name=name,
                                   country_code=country, gender=gender)
            for lang, expected in (("ru", ru), ("uk", uk)):
                with self.subTest(pk=pk, lang=lang), override(lang):
                    self.assertEqual(team_name_i18n(team), expected)
                    self.assertNotIn("бургер", team_name_i18n(team).casefold())

    def test_unreviewed_club_is_not_machine_transliterated(self):
        from web.templatetags.entity_names import localize_entity_name

        for lang, name in (("en", "Невідомий футбольний клуб"),
                           ("ru", "Unknown Football Club"),
                           ("uk", "Unknown Football Club")):
            self.assertEqual(localize_entity_name(name, "team", lang), name)


class IdentityCollisionRegressionTests(TestCase):
    def test_reused_pk_does_not_mask_previously_reviewed_liverpool(self):
        # PK 3 belongs to Real Madrid in the exported production manifest,
        # but may be used by Liverpool in a test or another database.
        from types import SimpleNamespace

        team = SimpleNamespace(
            pk=3, name="Liverpool", country_code="GB", gender="",
        )
        with override("ru"):
            self.assertEqual(team_name_i18n(team), "Ливерпуль")
        with override("uk"):
            self.assertEqual(team_name_i18n(team), "Ліверпуль")

    def test_same_name_changed_identity_keeps_original(self):
        from types import SimpleNamespace

        # The real Hamburg record is DE/M. A different club with PK 106
        # must not inherit its RU/UK display name.
        team = SimpleNamespace(
            pk=106, name="Hamburger SV", country_code="US", gender="M",
        )
        with override("ru"):
            self.assertEqual(team_name_i18n(team), "Hamburger SV")

    def test_search_does_not_return_unrelated_club_from_reused_pk(self):
        Team.objects.create(
            pk=106,
            name="Fictional Football Club 901",
            country_code="DE",
            gender="M",
        )
        with override("ru"):
            response = self.client.get(
                reverse("web:search-api"), {"q": "Гамбург"},
                HTTP_ACCEPT_LANGUAGE="ru",
            )
        self.assertEqual(response.status_code, 200)
        self.assertNotIn(
            106, [row["id"] for row in response.json()["teams"]],
        )


class TeamIdentityLocaleTests(TestCase):
    def setUp(self):
        self.club = Team.objects.create(
            name="Rangers", country_code="GB", gender="men",
        )
        self.other = Team.objects.create(
            name="Rangers", country_code="US", gender="men",
        )
        ExternalTeamId.objects.create(
            team=self.club, provider="api_football", external_id="123456",
        )
        self.originals = {
            x.pk: x.name for x in (self.club, self.other)
        }

    def _approved_roster(self):
        roster = export_roster()
        self.assertEqual(roster["total_teams"], 2)
        self.assertEqual(roster["coverage"]["same_name_multiple_teams"], 2)
        rows = {r["team_id"]: r for r in roster["teams"]}
        self.assertEqual(
            rows[self.club.pk]["verified_provider_ids"],
            {"api_football": "123456"},
        )
        self.assertFalse(rows[self.club.pk]["approved"])
        row = rows[self.club.pk]
        row.update({
            "ru": "Рейнджерс (Шотландия)",
            "uk": "Рейнджерс (Шотландія)",
            "en": "Rangers (Scotland)",
            "approved": True,
        })
        return roster

    def test_export_covers_every_database_team_without_guessing_duplicate_names(self):
        roster = self._approved_roster()
        second = next(
            row for row in roster["teams"] if row["team_id"] == self.other.pk
        )
        self.assertEqual(second["ru"], "")
        self.assertEqual(second["uk"], "")
        self.assertFalse(second["approved"])

    def test_approved_team_override_picks_exact_id_without_db_name_changes(self):
        roster = self._approved_roster()
        validated = build_verified_overrides(roster)
        self.assertEqual(len(validated["teams"]), 1)
        with TemporaryDirectory() as folder:
            path = Path(folder) / "team_locale_overrides.json"
            _write_json(path, validated)
            with patch("web.templatetags.entity_names.TEAM_ID_CATALOG", path):
                _team_id_catalog.cache_clear()
                try:
                    for lang, expected in (
                        ("ru", "Рейнджерс (Шотландия)"),
                        ("uk", "Рейнджерс (Шотландія)"),
                        ("en", "Rangers (Scotland)"),
                    ):
                        with self.subTest(lang=lang), override(lang):
                            self.assertEqual(team_name_i18n(self.club), expected)
                    self.assertEqual(
                        identity_team_search_ids("Шотланд"),
                        (self.club.pk,),
                    )
                    # A club with another ID cannot borrow the reviewed row.
                    with override("uk"):
                        self.assertNotEqual(
                            team_name_i18n(self.other),
                            "Рейнджерс (Шотландія)",
                        )
                finally:
                    _team_id_catalog.cache_clear()
        for club in (self.club, self.other):
            club.refresh_from_db()
            self.assertEqual(club.name, self.originals[club.pk])

    def test_identity_drift_fails_closed(self):
        reviewed = build_verified_overrides(self._approved_roster())
        with TemporaryDirectory() as folder:
            path = Path(folder) / "team_locale_overrides.json"
            _write_json(path, reviewed)
            self.club.country_code = "US"
            with patch("web.templatetags.entity_names.TEAM_ID_CATALOG", path):
                _team_id_catalog.cache_clear()
                try:
                    with override("ru"):
                        self.assertEqual(team_name_i18n(self.club), "Rangers")
                finally:
                    _team_id_catalog.cache_clear()

    def test_modified_provider_link_is_rejected_before_publication(self):
        roster = self._approved_roster()
        row = next(r for r in roster["teams"] if r["approved"])
        row["verified_provider_ids"]["api_football"] = "77777"
        with self.assertRaisesRegex(CommandError, "identity changed"):
            build_verified_overrides(roster)

    def test_unapproved_and_incomplete_rows_are_never_published(self):
        roster = self._approved_roster()
        row = next(r for r in roster["teams"] if r["approved"])
        row["uk"] = ""
        with self.assertRaisesRegex(CommandError, "missing approved uk"):
            build_verified_overrides(roster)
        row["approved"] = False
        self.assertEqual(build_verified_overrides(roster)["teams"], [])

    def test_export_json_gzip_roundtrip(self):
        with TemporaryDirectory() as folder:
            path = Path(folder) / "teams.json.gz"
            _write_json(path, export_roster())
            loaded = _read_json(path)
            self.assertEqual(loaded["total_teams"], 2)
            self.assertEqual(len(loaded["teams"]), 2)

    def test_search_api_finds_approved_cyrillic_id_override(self):
        validated = build_verified_overrides(self._approved_roster())
        with TemporaryDirectory() as folder:
            path = Path(folder) / "team_locale_overrides.json"
            _write_json(path, validated)
            with patch("web.templatetags.entity_names.TEAM_ID_CATALOG", path):
                _team_id_catalog.cache_clear()
                try:
                    with override("uk"):
                        response = self.client.get(
                            reverse("web:search-api"),
                            {"q": "Рейнджерс (Шотландія)"},
                            HTTP_ACCEPT_LANGUAGE="uk",
                        )
                    self.assertEqual(response.status_code, 200)
                    rows = response.json()["teams"]
                    self.assertTrue(any(
                        r["id"] == self.club.pk
                        and r["name"] == "Рейнджерс (Шотландія)"
                        for r in rows
                    ))
                finally:
                    _team_id_catalog.cache_clear()
