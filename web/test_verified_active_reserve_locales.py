"""Reviewed youth and reserve squad names from production fixture coverage (2026-10-16)."""

from django.test import SimpleTestCase
from web.templatetags.entity_names import localize_entity_name

SQUAD_LOCALES = {
    "Zbrojovka Brno U19": ("Збройовка Брно U19", "Збройовка Брно U19"),
    "Sparta Praha U19": ("Спарта Прага U19", "Спарта Прага U19"),
    "Opava U19": ("Опава U19", "Опава U19"),
    "Sporting CP U19": ("Спортинг U19", "Спортінг U19"),
    "IMT Novi Beograd U19": ("ИМТ Белград U19", "ІМТ Белград U19"),
    "Basel II": ("Базель II", "Базель II"),
    "Winterthur II": ("Винтертур II", "Вінтертур II"),
    "CSKA Sofia III": ("ЦСКА София III", "ЦСКА Софія III"),
    "Levski Sofia II": ("Левски София II", "Левскі Софія II"),
    "Septemvri Sofia II": ("Септември София II", "Септемврі Софія II"),
    "OFK Beograd U19": ("ОФК Белград U19", "ОФК Белград U19"),
    "Zbrojovka Brno II": ("Збройовка Брно II", "Збройовка Брно II"),
    "Viktoria Plzeň II": ("Виктория Пльзень II", "Вікторія Пльзень II"),
    "Ružomberok II": ("Ружомберок II", "Ружомберок II"),
    "Fenerbahce U19": ("Фенербахче U19", "Фенербахче U19"),
    "Freiburg II": ("Фрайбург II", "Фрайбург II"),
    "FSV Mainz 05 II": ("Майнц 05 II", "Майнц 05 II"),
    "Augsburg II": ("Аугсбург II", "Аугсбург II"),
    "Eintracht Frankfurt II": ("Айнтрахт Франкфурт II", "Айнтрахт Франкфурт II"),
    "Sparta Rotterdam II": ("Спарта Роттердам II", "Спарта Роттердам II"),
    "Oud-Heverlee Leuven II": ("Ауд-Хеверле Лёвен II", "Ауд-Геверле Левен II"),
    "Royal Antwerp II": ("Антверпен II", "Антверпен II"),
    "Deportivo La Coruña II": ("Депортиво Ла-Корунья II", "Депортіво Ла-Корунья II"),
    "Bayer Leverkusen U19": ("Байер Леверкузен U19", "Баєр Леверкузен U19"),
}


class ReviewedActiveReserveClubLocalesTests(SimpleTestCase):
    def test_only_reviewed_squad_names(self):
        self.assertEqual(len(SQUAD_LOCALES), 24)
        for source, (ru, uk) in SQUAD_LOCALES.items():
            with self.subTest(name=source):
                self.assertEqual(localize_entity_name(source, "team", "ru"), ru)
                self.assertEqual(localize_entity_name(source, "team", "uk"), uk)

    def test_unverified_squads_keep_provider_names(self):
        for source in ("BATE II", "Gomel II", "Cruzeiro U20", "Lech Poznań II"):
            for language in ("ru", "uk"):
                with self.subTest(name=source, lang=language):
                    self.assertEqual(localize_entity_name(source, "team", language), source)
