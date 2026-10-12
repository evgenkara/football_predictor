from types import SimpleNamespace

from django.test import SimpleTestCase
from django.utils.translation import override

from web.services.tournaments import tournament_presentation


class TournamentPresentationTest(SimpleTestCase):

    def test_favorite_uses_canonical_api_country_without_raw_country(self):
        tournament = SimpleNamespace(
            name="LaLiga",
            country_code="ES",
            raw_data={},
        )

        with override("ru"):
            result = tournament_presentation(
                tournament,
                api_football_id="140",
            )

        self.assertEqual(result.region_name, "Испания")

    def test_api_country_is_localized(self):
        tournament = SimpleNamespace(
            name="Bundesliga 2",
            country_code="",
            raw_data={
                "api_football": {
                    "country": "Germany",
                },
            },
        )

        with override("ru"):
            result = tournament_presentation(
                tournament,
                api_football_id="999999",
            )

        self.assertEqual(result.region_name, "Германия")

    def test_missing_country_fails_closed_to_world(self):
        tournament = SimpleNamespace(
            name="Unknown Competition",
            country_code="ES",
            raw_data={},
        )

        with override("ru"):
            result = tournament_presentation(
                tournament,
                api_football_id="999999",
            )

        self.assertEqual(result.region_name, "Мир")
