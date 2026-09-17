from dataclasses import dataclass


# Canonical product favourites are identified by provider ID,
# never by a possibly ambiguous tournament name.
FAVORITE_API_FOOTBALL = {
    "39": {
        "region": "Англия",
        "name": "Премьер-лига",
    },
    "140": {
        "region": "Испания",
        "name": "Ла Лига",
    },
    "135": {
        "region": "Италия",
        "name": "Серия A",
    },
    "78": {
        "region": "Германия",
        "name": "Бундеслига",
    },
    "61": {
        "region": "Франция",
        "name": "Лига 1",
    },
    "333": {
        "region": "Украина",
        "name": "Премьер-лига",
    },
}


COUNTRY_RU = {
    "England": "Англия",
    "Spain": "Испания",
    "Italy": "Италия",
    "Germany": "Германия",
    "France": "Франция",
    "Ukraine": "Украина",
    "Portugal": "Португалия",
    "Netherlands": "Нидерланды",
    "Belgium": "Бельгия",
    "Scotland": "Шотландия",
    "Turkey": "Турция",
    "Greece": "Греция",
    "Austria": "Австрия",
    "Switzerland": "Швейцария",
    "Poland": "Польша",
    "Czech-Republic": "Чехия",
    "Czech Republic": "Чехия",
    "Croatia": "Хорватия",
    "Serbia": "Сербия",
    "Denmark": "Дания",
    "Norway": "Норвегия",
    "Sweden": "Швеция",
    "Finland": "Финляндия",
    "Romania": "Румыния",
    "Bulgaria": "Болгария",
    "Hungary": "Венгрия",
    "Slovakia": "Словакия",
    "Slovenia": "Словения",
    "Brazil": "Бразилия",
    "Argentina": "Аргентина",
    "USA": "США",
    "United States": "США",
    "Mexico": "Мексика",
    "Japan": "Япония",
    "China": "Китай",
    "Australia": "Австралия",
    "World": "Мир",
}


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
        region = favorite_meta["region"]
        name = favorite_meta["name"]

    else:
        source_country = api_data.get("country")

        if source_country:
            region = COUNTRY_RU.get(
                source_country,
                source_country,
            )
        else:
            region = (
                _sofascore_region(tournament)
                or tournament.country_code
                or "Мир"
            )

        name = tournament.name

        # API-Football often marks UEFA competitions as World.
        # For product presentation they belong under Europe.
        lowered = name.lower()

        if (
            region == "Мир"
            and (
                "uefa" in lowered
                or "champions league" in lowered
                or "europa league" in lowered
                or "conference league" in lowered
            )
        ):
            region = "Европа"

    title = f"{region} — {name}"

    return TournamentPresentation(
        api_football_id=api_id,
        region_name=region,
        tournament_name=name,
        title=title,
        flag_url=flag_url,
        is_favorite=api_id in FAVORITE_API_FOOTBALL,
    )
