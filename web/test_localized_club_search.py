"""Public site search works in the active RU/UK/EN language without ID rewrites."""
from django.test import TestCase
from django.urls import reverse
from django.utils.translation import override

from football.models import Team
from web.templatetags.entity_names import curated_team_search_aliases


class LocalizedClubSearchTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.liverpool = Team.objects.create(name="Liverpool", country_code="GB")
        cls.rukh = Team.objects.create(name="Rukh Lviv", country_code="UA")
        cls.unknown = Team.objects.create(
            name="Unverified Club 9000", country_code="UA"
        )

    def search(self, query, language):
        with override(language):
            result = self.client.get(
                reverse("web:search-api"), {"q": query},
                HTTP_ACCEPT_LANGUAGE=language,
            )
        self.assertEqual(result.status_code, 200)
        return result.json()["teams"]

    def test_russian_search_finds_english_canonical_club(self):
        teams = self.search("Ливерпуль", "ru")
        self.assertEqual(teams[0]["id"], self.liverpool.pk)
        self.assertEqual(teams[0]["name"], "Ливерпуль")
        self.assertEqual(teams[0]["canonical_name"], "Liverpool")

    def test_ukrainian_alias_search_finds_english_canonical_club(self):
        teams = self.search("Рух Львів", "uk")
        self.assertEqual(teams[0]["id"], self.rukh.pk)
        self.assertEqual(teams[0]["name"], "Рух Львів")
        self.assertEqual(teams[0]["canonical_name"], "Rukh Lviv")

    def test_display_language_does_not_modify_team_in_database(self):
        teams = self.search("Liverpool", "uk")
        self.assertEqual(teams[0]["name"], "Ліверпуль")
        self.assertEqual(teams[0]["canonical_name"], "Liverpool")
        self.liverpool.refresh_from_db()
        self.assertEqual(self.liverpool.name, "Liverpool")

    def test_unknown_club_remains_unmodified(self):
        teams = self.search("Unverified Club 9000", "ru")
        self.assertEqual(teams[0]["name"], "Unverified Club 9000")

    def test_android_api_retains_canonical_name_and_adds_display_name(self):
        from api.v1.serializers import serialize_team

        for lang, expected in (
            ("ru", "Ливерпуль"),
            ("uk", "Ліверпуль"),
            ("en", "Liverpool"),
        ):
            with self.subTest(lang=lang), override(lang):
                item = serialize_team(self.liverpool)
                self.assertEqual(item["id"], self.liverpool.pk)
                self.assertEqual(item["name"], "Liverpool")
                self.assertEqual(item["display_name"], expected)

    def test_short_query_and_unknown_names_do_not_expand_without_review(self):
        self.assertEqual(curated_team_search_aliases("x"), ())
        self.assertEqual(curated_team_search_aliases("imaginary football club"), ())
