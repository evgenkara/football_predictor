"""Read-only tournament directory, built from canonical database identities.

No provider HTTP, no migrations and no whole Match/Team hydration.
"""
from collections import defaultdict
from types import SimpleNamespace

from django.core.cache import cache
from django.db.models.fields.json import KeyTextTransform, KeyTransform

from football.models import Tournament
from web.services.localization import country_name, language_code
from web.templatetags.entity_names import tournament_name_i18n

CATALOG_CACHE_KEY = "magicscore:competition-directory:v1"
CATALOG_TTL = 900

COUNTRY_CODES = {
    "ENG": "England", "GB": "England", "ESP": "Spain", "DEU": "Germany",
    "GER": "Germany", "ITA": "Italy", "FRA": "France", "UKR": "Ukraine",
    "UA": "Ukraine", "POR": "Portugal", "PRT": "Portugal", "NED": "Netherlands",
    "NLD": "Netherlands", "BEL": "Belgium", "SCO": "Scotland",
    "TUR": "Turkey", "GRE": "Greece", "AUT": "Austria",
    "SUI": "Switzerland", "CHE": "Switzerland", "POL": "Poland",
    "CZE": "Czech Republic", "CRO": "Croatia", "HRV": "Croatia",
    "SRB": "Serbia", "DEN": "Denmark", "DNK": "Denmark",
    "NOR": "Norway", "SWE": "Sweden", "FIN": "Finland",
    "ROU": "Romania", "BUL": "Bulgaria", "HUN": "Hungary",
    "SVK": "Slovakia", "SVN": "Slovenia", "IRL": "Ireland",
    "ISL": "Iceland", "WAL": "Wales", "NIR": "Northern Ireland",
    "BRA": "Brazil", "BR": "Brazil", "ARG": "Argentina",
    "USA": "USA", "US": "USA", "MEX": "Mexico", "JPN": "Japan",
    "CHN": "China", "AUS": "Australia", "KOR": "South Korea",
    "SAU": "Saudi Arabia", "IND": "India", "IDN": "Indonesia",
    "EGY": "Egypt", "MAR": "Morocco", "NGA": "Nigeria",
    "ZAF": "South Africa", "RSA": "South Africa",
    "COL": "Colombia", "CHI": "Chile", "CHL": "Chile",
    "URU": "Uruguay", "PER": "Peru", "ECU": "Ecuador",
    "CAN": "Canada", "JAM": "Jamaica", "VEN": "Venezuela",
    "WORLD": "World",
}
ALIASES = {
    "United States": "USA",
    "United States of America": "USA",
    "Czech-Republic": "Czech-Republic",
    "Czech Republic": "Czech-Republic",
    "Germany": "Germany",
    "Türkiye": "Turkey",
}
EUROPE = frozenset("""England Spain Germany Italy France Ukraine Portugal Netherlands Belgium Scotland
Turkey Greece Austria Switzerland Poland Czech-Republic Czech Republic Croatia Serbia Denmark
Norway Sweden Finland Romania Bulgaria Hungary Slovakia Slovenia Ireland Iceland Wales
Northern-Ireland Albania Andorra Armenia Azerbaijan Belarus Bosnia Cyprus Estonia Faroe-Islands
Georgia Gibraltar Kosovo Latvia Liechtenstein Lithuania Luxembourg Macedonia Malta Moldova
Montenegro Russia San-Marino Monaco Vatican Kazakhstan Israel""".split())
ASIA = frozenset("""Japan China South-Korea Saudi-Arabia India Indonesia Iran Iraq
United-Arab-Emirates Qatar Oman Bahrain Kuwait Jordan Lebanon Syria Palestine Yemen
Vietnam Thailand Malaysia Singapore Philippines Bangladesh Pakistan Sri-Lanka Nepal
Myanmar Cambodia Laos Mongolia Uzbekistan Turkmenistan Tajikistan Kyrgyzstan
Hong-Kong Chinese-Taipei Macao Afghanistan Bhutan Maldives North-Korea""".split())
AMERICAS = frozenset("""Brazil Argentina USA United-States Mexico Canada Colombia Chile
Uruguay Peru Ecuador Venezuela Bolivia Paraguay Costa-Rica Panama Guatemala
Honduras El-Salvador Nicaragua Jamaica Cuba Haiti Dominican-Republic
Trinidad-And-Tobago Curacao Barbados Belize Guyana Suriname Bermuda Bahamas
Antigua-And-Barbuda Aruba Grenada Guadeloupe""".split())
AFRICA = frozenset("""Egypt Morocco Nigeria South-Africa Algeria Tunisia Senegal Ghana
Ivory-Coast Cameroon Mali Kenya Ethiopia Uganda Tanzania Angola Benin Burkina-Faso
Congo Congo-DR Libya Sudan Zambia Zimbabwe Rwanda Togo Guinea Gambia Gabon
Somalia Eswatini Lesotho Malawi Mozambique Namibia Burundi Botswana Mauritius
Mauritania Madagascar Niger Liberia Sierra-Leone Chad Cape-Verde""".split())
OCEANIA = frozenset("""Australia New-Zealand Fiji Papua-New-Guinea
Samoa Tonga Vanuatu Solomon-Islands New-Caledonia Tahiti""".split())
REGION_ORDER = ("Europe", "Asia", "Americas", "Africa", "Oceania", "World")
# Normalize provider spelling variants without introducing new country IDs.
_CANONICAL_COUNTRIES = EUROPE | ASIA | AMERICAS | AFRICA | OCEANIA
CANONICAL_COUNTRY_NAMES = {
    " ".join(name.casefold().replace("-", " ").split()): name
    for name in _CANONICAL_COUNTRIES
}

VIRTUAL_COUNTRY_NAMES = {
    "Europe": ("Еврокубки", "Єврокубки", "European competitions"),
    "Asia": ("Континентальные турниры", "Континентальні турніри", "Asian competitions"),
    "Americas": ("Континентальные турниры", "Континентальні турніри", "Continental competitions"),
    "Africa": ("Континентальные турниры", "Континентальні турніри", "African competitions"),
    "World": ("Международные турниры", "Міжнародні турніри", "International competitions"),
}
REGION_NAMES = {
    "Europe": ("Европа", "Європа", "Europe"),
    "Asia": ("Азия", "Азія", "Asia"),
    "Americas": ("Америка", "Америка", "Americas"),
    "Africa": ("Африка", "Африка", "Africa"),
    "Oceania": ("Океания", "Океанія", "Oceania"),
    "World": ("Мир", "Світ", "World"),
}


def normalized_country(country, code, tournament_name):
    name = str(country or "").strip()
    if not name:
        source_code = str(code or "").strip()
        name = COUNTRY_CODES.get(
            source_code.upper(),
            source_code if len(source_code) > 3 else "World",
        )
    name = ALIASES.get(name, name)
    name = CANONICAL_COUNTRY_NAMES.get(
        " ".join(name.casefold().replace("-", " ").split()), name,
    )
    lower = str(tournament_name or "").casefold()
    if name == "World":
        # The provider reports confederation competitions as "World".
        if "afc " in lower or "asian " in lower:
            return "Asia"
        if "caf " in lower or "african " in lower:
            return "Africa"
        if "conmebol" in lower or "concacaf" in lower or "libertadores" in lower:
            return "Americas"
        if any(word in lower for word in (
            "uefa", "europa league", "conference league", "champions league",
        )):
            return "Europe"
    return name


def region_of(country):
    if country == "Europe" or country in EUROPE:
        return "Europe"
    if country == "Asia" or country in ASIA:
        return "Asia"
    if country == "Americas" or country in AMERICAS:
        return "Americas"
    if country in AFRICA:
        return "Africa"
    if country in OCEANIA:
        return "Oceania"
    return "World"


def directory_data():
    try:
        cached = cache.get(CATALOG_CACHE_KEY)
        if cached is not None:
            return cached
    except Exception:
        pass

    grouped = defaultdict(list)
    qs = (
        Tournament.objects
        .annotate(api_country=KeyTextTransform(
            "country", KeyTransform("api_football", "raw_data")
        ))
        .order_by("id")
        .values_list("id", "name", "country_code", "api_country")
    )
    for pk, name, code, country in qs.iterator(chunk_size=1500):
        if not name or not name.strip():
            continue
        key = normalized_country(country, code, name)
        grouped[key].append((pk, name, code or ""))

    data = dict(grouped)
    try:
        cache.set(CATALOG_CACHE_KEY, data, timeout=CATALOG_TTL)
    except Exception:
        pass
    return data


def navigation_groups():
    directory = directory_data()
    groups = defaultdict(list)
    for key, leagues in directory.items():
        groups[region_of(key)].append({
            "key": key,
            "name": (
                VIRTUAL_COUNTRY_NAMES[key][{"ru": 0, "uk": 1, "en": 2}.get(language_code(), 2)]
                if key in VIRTUAL_COUNTRY_NAMES else (country_name(key) or key)
            ),
            "count": len(leagues),
        })
    lang = language_code()
    idx = {"ru": 0, "uk": 1, "en": 2}.get(lang, 2)
    return [{
        "key": region,
        "name": REGION_NAMES[region][idx],
        "countries": sorted(groups[region], key=lambda x: x["name"].casefold()),
    } for region in REGION_ORDER if groups[region]]


def tournaments_in_country(key):
    rows = directory_data().get(key)
    if rows is None:
        return None
    result = []
    for pk, name, code in rows:
        pseudo = SimpleNamespace(
            name=name, country_code=code,
            raw_data={"api_football": {"country": key}},
        )
        result.append({
            "id": pk, "name": tournament_name_i18n(pseudo),
            "url": f"/tournaments/{pk}/",
        })
    result.sort(key=lambda row: (row["name"].casefold(), row["id"]))
    return result
