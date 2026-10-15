"""Big Five first/second-division display names work without Team PKs.

These mappings are UI-only. They must never create canonical teams,
infer provider identities, or transliterate unknown team names.
"""
from django.test import SimpleTestCase

from web.templatetags.entity_names import localize_entity_name


EXPECTED = {
    "Wolverhampton Wanderers": ("Вулверхэмптон", "Вулвергемптон"),
    "Charlton Athletic": ("Чарльтон Атлетик", "Чарльтон Атлетік"),
    "Millwall": ("Миллуолл", "Міллволл"),
    "Lincoln City": ("Линкольн Сити", "Лінкольн Сіті"),
    "Bolton Wanderers": ("Болтон Уондерерс", "Болтон Вондерерз"),
    "AD Ceuta FC": ("Сеута", "Сеута"),
    "Burgos CF": ("Бургос", "Бургос"),
    "SV Elversberg": ("Эльверсберг", "Ельверсберг"),
    "Energie Cottbus": ("Энерги Котбус", "Енергі Котбус"),
    "Le Mans": ("Ле-Ман", "Ле-Ман"),
    "Stade Brestois 29": ("Брест", "Брест"),
    "Troyes": ("Труа", "Труа"),
    "Red Star FC": ("Ред Стар", "Ред Стар"),
    "Nancy": ("Нанси", "Нансі"),
    "Annecy": ("Анси", "Ансі"),
    "Dijon": ("Дижон", "Діжон"),
    "Pau": ("По", "По"),
    "Sochaux": ("Сошо", "Сошо"),
    "Dunkerque": ("Дюнкерк", "Дюнкерк"),
    "Guingamp": ("Генгам", "Генгам"),
    "Grenoble": ("Гренобль", "Гренобль"),
    "Rodez": ("Родез", "Родез"),
    "Clermont Foot": ("Клермон", "Клермон"),
    "Boulogne": ("Булонь", "Булонь"),
    "Laval": ("Лаваль", "Лаваль"),
    "Frosinone": ("Фрозиноне", "Фрозіноне"),
    "Monza": ("Монца", "Монца"),
    "Mantova": ("Мантова", "Мантова"),
    "Südtirol": ("Зюдтироль", "Зюдтіроль"),
    "Ascoli": ("Асколи", "Асколі"),
    "Avellino": ("Авеллино", "Авелліно"),
    "Cesena": ("Чезена", "Чезена"),
    "Padova": ("Падова", "Падова"),
    "Arezzo": ("Ареццо", "Ареццо"),
    "Virtus Entella": ("Виртус Энтелла", "Віртус Ентелла"),
    "Vicenza": ("Виченца", "Віченца"),
    "Carrarese": ("Каррарезе", "Каррарезе"),
    "Catanzaro": ("Катандзаро", "Катандзаро"),
    "Juve Stabia": ("Юве Стабия", "Юве Стабія"),
}

ALREADY_CURATED = {
    "Aston Villa": ("Астон Вилла", "Астон Вілла"),
    "Hull City": ("Халл Сити", "Галл Сіті"),
    "Sunderland": ("Сандерленд", "Сандерленд"),
    "Stoke City": ("Сток Сити", "Сток Сіті"),
    "Bristol City": ("Бристоль Сити", "Брістоль Сіті"),
    "Norwich City": ("Норвич Сити", "Норвіч Сіті"),
    "Cardiff City": ("Кардифф Сити", "Кардіфф Сіті"),
    "Burnley": ("Бёрнли", "Бернлі"),
    "Eintracht Frankfurt": ("Айнтрахт Франкфурт", "Айнтрахт Франкфурт"),
    "FC Heidenheim": ("Хайденхайм", "Гайденгайм"),
    "Auxerre": ("Осер", "Осер"),
    "Lorient": ("Лорьян", "Лор'ян"),
    "Toulouse": ("Тулуза", "Тулуза"),
    "Montpellier": ("Монпелье", "Монпельє"),
}


class BigFiveTwoDivisionsDisplayNamesTests(SimpleTestCase):
    def test_missing_and_previously_curated_names(self):
        self.assertEqual(len(EXPECTED), 39)
        self.assertEqual(len(ALREADY_CURATED), 14)
        for name, (ru, uk) in {**EXPECTED, **ALREADY_CURATED}.items():
            with self.subTest(name=name):
                self.assertEqual(localize_entity_name(name, "team", "ru"), ru)
                self.assertEqual(localize_entity_name(name, "team", "uk"), uk)

    def test_provider_variants_and_original_name_fallback(self):
        aliases = (
            ("Sudtirol", "Зюдтироль", "Зюдтіроль"),
            ("FC Sochaux-Montbéliard", "Сошо", "Сошо"),
            ("L.R. Vicenza", "Виченца", "Віченца"),
            ("Wolves", "Вулверхэмптон", "Вулвергемптон"),
            ("Stade Brestois", "Брест", "Брест"),
        )
        for alias, ru, uk in aliases:
            with self.subTest(alias=alias):
                self.assertEqual(localize_entity_name(alias, "team", "ru"), ru)
                self.assertEqual(localize_entity_name(alias, "team", "uk"), uk)

        for language in ("ru", "uk"):
            self.assertEqual(
                localize_entity_name("Hull City U19", "team", language),
                "Hull City U19",
            )
            self.assertEqual(
                localize_entity_name("Unknown Football Club 884", "team", language),
                "Unknown Football Club 884",
            )
