"""RU/UK football clubs in Big Five top two divisions: production fixture gaps.

The observed Team names are from the read-only production fixtures snapshot
(2026-10-16, -14/+45 days), with membership verified against 2026/27
league club directories. These are display-only names, never new Team IDs.
"""

from django.test import SimpleTestCase

from web.templatetags.entity_names import _indexed_catalog, _key, localize_entity_name


# Approved, exact canonical spellings observed on production match pages.
EXPECTED = {
    "Coventry": ("Ковентри", "Ковентрі"),
    "Ipswich": ("Ипсвич", "Іпсвіч"),
    "Birmingham": ("Бирмингем", "Бірмінгем"),
    "Blackburn": ("Блэкберн", "Блекберн"),
    "Cardiff": ("Кардифф", "Кардіфф"),
    "Norwich": ("Норвич", "Норвіч"),
    "Preston": ("Престон", "Престон"),
    "Sheffield Utd": ("Шеффилд Юнайтед", "Шеффілд Юнайтед"),
    "Malaga": ("Малага", "Малага"),
    "Deportivo La Coruna": ("Депортиво Ла-Корунья", "Депортіво Ла-Корунья"),
    "Albacete": ("Альбасете", "Альбасете"),
    "Cadiz": ("Кадис", "Кадіс"),
    "Castellón": ("Кастельон", "Кастельйон"),
    "Eldense": ("Эльденсе", "Ельденсе"),
    "Tenerife": ("Тенерифе", "Тенерифе"),
    "Sabadell": ("Сабадель", "Сабадель"),
    "Cordoba": ("Кордова", "Кордова"),
    "Granada": ("Гранада", "Гранада"),
    "Oviedo": ("Овьедо", "Ов'єдо"),
    "Eibar": ("Эйбар", "Ейбар"),
    "Almeria": ("Альмерия", "Альмерія"),
    "FC Augsburg": ("Аугсбург", "Аугсбург"),
    "FSV Mainz 05": ("Майнц 05", "Майнц 05"),
    "FC Schalke 04": ("Шальке 04", "Шальке 04"),
    "1. FC Nürnberg": ("Нюрнберг", "Нюрнберг"),
    "1. FC Heidenheim": ("Хайденхайм", "Гайденгайм"),
    "1. FC Magdeburg": ("Магдебург", "Магдебург"),
    "1. FC Kaiserslautern": ("Кайзерслаутерн", "Кайзерслаутерн"),
    "Arminia Bielefeld": ("Арминия Билефельд", "Армінія Білефельд"),
    "VfL Osnabrück": ("Оснабрюк", "Оснабрюк"),
    "Eintracht Braunschweig": ("Айнтрахт Брауншвейг", "Айнтрахт Брауншвейг"),
    "SV Darmstadt 98": ("Дармштадт 98", "Дармштадт 98"),
    "SpVgg Greuther Fürth": ("Гройтер Фюрт", "Гройтер Фюрт"),
    "Dynamo Dresden": ("Динамо Дрезден", "Динамо Дрезден"),
    "Benevento": ("Беневенто", "Беневенто"),
    "Modena": ("Модена", "Модена"),
    "Vicenza Virtus": ("Виченца", "Віченца"),
    "Le Havre": ("Гавр", "Гавр"),
    "RED Star FC 93": ("Ред Стар", "Ред Стар"),
}
BY_COMPETITION = {
    "ENG Premier League": 2,
    "ENG Championship": 6,
    "ESP LaLiga": 2,
    "ESP Segunda": 11,
    "GER Bundesliga": 3,
    "GER 2.Bundesliga": 10,
    "ITA Serie B": 3,
    "FRA Ligue 1": 1,
    "FRA Ligue 2": 1,
}


class BigFiveTopTwoActiveLocaleTests(SimpleTestCase):
    def test_approved_names(self):
        self.assertEqual(len(EXPECTED), 39)
        self.assertEqual(sum(BY_COMPETITION.values()), 39)
        for original, (ru, uk) in EXPECTED.items():
            with self.subTest(team=original):
                self.assertEqual(localize_entity_name(original, "team", "ru"), ru)
                self.assertEqual(localize_entity_name(original, "team", "uk"), uk)
                actual = _indexed_catalog()["team"].get(_key(original))
                self.assertIsNotNone(actual)
                self.assertEqual(tuple(actual[:2]), (ru, uk))

    def test_do_not_infer_other_clubs_from_short_names(self):
        for name in (
            "Granada II", "Coventry U19", "Ipswich U21",
            "Derby County W", "Real", "Institute",
            "Le Havre U19", "Red Star FC U19",
        ):
            for lang in ("ru", "uk"):
                with self.subTest(name=name, language=lang):
                    self.assertEqual(localize_entity_name(name, "team", lang), name)
