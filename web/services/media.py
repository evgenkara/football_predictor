from urllib.parse import quote


API_SPORTS_MEDIA = "https://media.api-sports.io"


def team_logo_url(external_id):
    if external_id in (None, ""):
        return None

    return (
        f"{API_SPORTS_MEDIA}"
        f"/football/teams/{quote(str(external_id))}.png"
    )


def tournament_logo_url(external_id):
    if external_id in (None, ""):
        return None

    return (
        f"{API_SPORTS_MEDIA}"
        f"/football/leagues/{quote(str(external_id))}.png"
    )


def country_flag_url(country_code):
    code = str(country_code or "").strip().lower()

    if not code:
        return None

    # World / international competitions don't have
    # a meaningful country flag.
    if code in {
        "world",
        "int",
        "intl",
        "international",
    }:
        return None

    return (
        f"{API_SPORTS_MEDIA}"
        f"/flags/{quote(code)}.svg"
    )
