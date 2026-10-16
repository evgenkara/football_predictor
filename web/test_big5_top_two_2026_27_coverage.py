"""Pinned 2026/27 Big Five top-two club roster and RU/UK display acceptance gate.

Only checks published display spellings; no database or provider requests.
"""

from django.test import SimpleTestCase

from web.templatetags.entity_names import localize_entity_name

LEAGUES_2026_27 = {
    "ENG_PREMIER": ("AFC Bournemouth", "Arsenal", "Aston Villa", "Brentford", "Brighton & Hove Albion", "Chelsea", "Coventry City", "Crystal Palace", "Everton", "Fulham", "Hull City", "Ipswich Town", "Leeds United", "Liverpool", "Manchester City", "Manchester United", "Newcastle United", "Nottingham Forest", "Sunderland", "Tottenham Hotspur"),
    "ENG_CHAMPIONSHIP": ("Swansea City", "West Ham United", "Middlesbrough", "Wolverhampton Wanderers", "West Bromwich Albion", "Queens Park Rangers", "Stoke City", "Bristol City", "Charlton Athletic", "Birmingham City", "Millwall", "Lincoln City", "Southampton", "Wrexham", "Bolton Wanderers", "Blackburn Rovers", "Norwich City", "Sheffield United", "Portsmouth", "Watford", "Cardiff City", "Derby County", "Preston North End", "Burnley"),
    "ESP_LALIGA": ("Athletic Club", "Atlético Madrid", "Osasuna", "Celta Vigo", "Deportivo Alavés", "Elche", "FC Barcelona", "Getafe", "Levante UD", "Málaga", "Racing Santander", "Rayo Vallecano", "Deportivo La Coruña", "Espanyol", "Real Betis", "Real Madrid", "Real Sociedad", "Sevilla", "Valencia", "Villarreal"),
    "ESP_SEGUNDA": ("AD Ceuta FC", "Albacete", "Burgos CF", "Cádiz", "CD Castellón", "CD Eldense", "Leganés", "Tenerife", "CE Sabadell", "Celta Fortuna", "Córdoba", "FC Andorra", "Girona FC", "Granada", "Real Sociedad B", "Mallorca", "Real Oviedo", "Sporting Gijón", "Real Valladolid", "Eibar", "Almería", "Las Palmas"),
    "GER_BUNDESLIGA": ("SC Freiburg", "Borussia Dortmund", "Bayern Munich", "Bayer Leverkusen", "RB Leipzig", "FC Augsburg", "Werder Bremen", "Mainz 05", "SV Elversberg", "FC Köln", "VfB Stuttgart", "Hamburger SV", "FC Schalke 04", "Eintracht Frankfurt", "SC Paderborn 07", "Union Berlin", "1899 Hoffenheim", "Borussia Mönchengladbach"),
    "GER_2BUNDESLIGA": ("Hertha BSC", "FC Nürnberg", "FC Heidenheim", "FC Magdeburg", "VfL Wolfsburg", "FC Kaiserslautern", "FC St. Pauli", "Energie Cottbus", "Arminia Bielefeld", "VfL Osnabrück", "Eintracht Braunschweig", "VfL Bochum 1848", "Hannover 96", "Darmstadt 98", "Greuther Fürth", "Dynamo Dresden", "Karlsruher SC", "Holstein Kiel"),
    "FRA_LIGUE1": ("Monaco", "Lyon", "Paris FC", "Lille", "Rennes", "Paris Saint-Germain", "Angers", "Strasbourg", "Le Mans", "Auxerre", "Stade Brestois 29", "Lorient", "Toulouse", "Nice", "Lens", "Troyes", "Marseille", "Le Havre"),
    "FRA_LIGUE2": ("Saint-Étienne", "Red Star FC", "Reims", "Montpellier", "Nancy", "Annecy", "Dijon", "Pau", "Sochaux", "Metz", "Dunkerque", "Guingamp", "Nantes", "Grenoble", "Rodez", "Clermont Foot", "Boulogne", "Laval"),
    "ITA_SERIEA": ("Atalanta", "Bologna", "Cagliari", "Como", "Fiorentina", "Frosinone", "Genoa", "Inter", "Juventus", "Lazio", "Lecce", "AC Milan", "Monza", "Napoli", "Parma", "AS Roma", "Sassuolo", "Torino", "Udinese", "Venezia"),
    "ITA_SERIEB": ("Palermo", "Mantova", "Modena", "Südtirol", "Ascoli", "Avellino", "Pisa", "Benevento", "Hellas Verona", "Cesena", "Padova", "Arezzo", "Virtus Entella", "Cremonese", "Empoli", "Vicenza", "Carrarese", "Sampdoria", "Catanzaro", "Juve Stabia"),
}


class BigFiveTopTwoLocaleCoverageTests(SimpleTestCase):
    def test_all_ten_divisions_have_reviewed_team_locales(self):
        self.assertEqual(len(LEAGUES_2026_27), 10)
        self.assertEqual(sum(map(len, LEAGUES_2026_27.values())), 198)
        for league, names in LEAGUES_2026_27.items():
            for name in names:
                with self.subTest(league=league, club=name):
                    ru = localize_entity_name(name, "team", "ru")
                    uk = localize_entity_name(name, "team", "uk")
                    self.assertTrue(ru.strip())
                    self.assertTrue(uk.strip())
                    self.assertNotEqual(ru, name)
                    self.assertNotEqual(uk, name)

    def test_distinct_rosters(self):
        for league, names in LEAGUES_2026_27.items():
            with self.subTest(league=league):
                self.assertEqual(len(set(names)), len(names))
