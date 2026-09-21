from dataclasses import dataclass

from web.services.localization import (
    country_name,
    europe_name,
    favorite_name,
)



# Canonical product favourites are identified by provider ID,
# never by a possibly ambiguous tournament name.
FAVORITE_API_FOOTBALL = {
    "39": {
        "country": "England",
        "name": "Premier League",
    },
    "140": {
        "country": "Spain",
        "name": "La Liga",
    },
    "135": {
        "country": "Italy",
        "name": "Serie A",
    },
    "78": {
        "country": "Germany",
        "name": "Bundesliga",
    },
    "61": {
        "country": "France",
        "name": "Ligue 1",
    },
    "333": {
        "country": "Ukraine",
        "name": "Premier League",
    },
}


LEAGUE_PRIORITIES = (
    ("england", ("premier league",)),
    ("spain", ("laliga", "la liga")),
    ("italy", ("serie a",)),
    ("germany", ("bundesliga",)),
    ("france", ("ligue 1",)),
    (
        "ukraine",
        ("premier league", "ukrainian premier league", "premier liha"),
    ),
)


def league_priority(name, country):
    """Return the deterministic product rank without relying on database IDs."""

    normalized_name = " ".join(
        str(name or "").casefold().replace("-", " ").split()
    )
    normalized_country = " ".join(
        str(country or "").casefold().replace("-", " ").split()
    )
    normalized_country = {
        "gb": "england",
        "gb eng": "england",
        "eng": "england",
        "uk": "england",
        "es": "spain",
        "esp": "spain",
        "it": "italy",
        "ita": "italy",
        "de": "germany",
        "deu": "germany",
        "fr": "france",
        "fra": "france",
        "ua": "ukraine",
        "ukr": "ukraine",
    }.get(normalized_country, normalized_country)

    for priority, (expected_country, names) in enumerate(LEAGUE_PRIORITIES):
        if normalized_country == expected_country and normalized_name in names:
            return priority

    return len(LEAGUE_PRIORITIES)



@dataclass(frozen=True)
class TournamentPresentation:
    api_football_id: str | None
    region_name: str
    tournament_name: str
    title: str
    flag_url: str | None
    is_favorite: bool


def _sofascore_region(tournament):
    raw = tournament.raw_data or {}

    category = raw.get("category") or {}

    if not category:
        unique = raw.get("uniqueTournament") or {}
        category = unique.get("category") or {}

    translations = (
        (category.get("fieldTranslations") or {})
        .get("nameTranslation")
        or {}
    )

    region = translations.get("ru")

    if not region:
        country = category.get("country") or {}
        region = (
            country.get("name")
            or category.get("name")
        )

    return region


def tournament_presentation(
    tournament,
    api_football_id=None,
):
    api_id = (
        str(api_football_id)
        if api_football_id is not None
        else None
    )

    favorite_meta = FAVORITE_API_FOOTBALL.get(
        api_id
    )

    raw = tournament.raw_data or {}
    api_data = raw.get("api_football") or {}

    flag_url = api_data.get("flag")

    if favorite_meta:
        region = country_name(
            favorite_meta["country"]
        )
        name = favorite_name(
            api_id,
            favorite_meta["name"],
        )

    else:
        source_country = api_data.get("country")

        if source_country:
            region = country_name(
                source_country
            )
        else:
            region = (
                _sofascore_region(tournament)
                or tournament.country_code
                or country_name("World")
            )

        name = tournament.name

        # API-Football often marks UEFA competitions as World.
        # For product presentation they belong under Europe.
        lowered = name.lower()

        if (
            region == country_name("World")
            and (
                "uefa" in lowered
                or "champions league" in lowered
                or "europa league" in lowered
                or "conference league" in lowered
            )
        ):
            region = europe_name()

    title = f"{region} — {name}"

    return TournamentPresentation(
        api_football_id=api_id,
        region_name=region,
        tournament_name=name,
        title=title,
        flag_url=flag_url,
        is_favorite=api_id in FAVORITE_API_FOOTBALL,
    )
