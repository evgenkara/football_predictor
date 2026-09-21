import json
from pathlib import Path
from urllib.parse import quote


API_SPORTS_MEDIA = "https://media.api-sports.io"


def _load_unavailable_team_logos():
    path = (
        Path(__file__).resolve().parent.parent
        / "data"
        / "unavailable_team_logos.json"
    )

    try:
        values = json.loads(
            path.read_text(
                encoding="utf-8"
            )
        )
    except (
        OSError,
        ValueError,
        TypeError,
    ):
        return frozenset()

    return frozenset(
        str(value)
        for value in values
    )


UNAVAILABLE_TEAM_LOGOS = (
    _load_unavailable_team_logos()
)


# Provider media is not always a real club crest: some valid
# API-Football team IDs return an "image not available"
# placeholder. Curated Magicscore assets take precedence.
TEAM_LOGO_OVERRIDES = {
    "26451": "/static/web/team-logos/26451.png",
}


def team_logo_url(external_id):
    if external_id in (None, ""):
        return None

    external_id = str(external_id)

    override = TEAM_LOGO_OVERRIDES.get(
        external_id
    )

    if override:
        return override

    if external_id in UNAVAILABLE_TEAM_LOGOS:
        return None

    return (
        f"{API_SPORTS_MEDIA}"
        f"/football/teams/{quote(external_id)}.png"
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
