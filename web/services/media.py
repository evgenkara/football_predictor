import json
import re
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import quote, urlparse

from web.services.logo_registry import (
    TEAM_LOGO_REGISTRY,
    verified_logo_asset,
)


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


@dataclass(frozen=True)
class TeamLogoResolution:
    url: str | None
    status: str
    source_provider: str | None
    provider_id: str | None


def _provider_id(value):
    value = str(value or "").strip()
    return value if value.isdecimal() else None


def _provider_logo_url(provider_id):
    return (
        f"{API_SPORTS_MEDIA}"
        f"/football/teams/{quote(provider_id)}.png"
    )


def provider_team_logo_url(external_id):
    provider_id = _provider_id(external_id)
    return _provider_logo_url(provider_id) if provider_id else None


def player_photo_url(player_id, raw_photo_url=None):
    provider_id = _provider_id(player_id)

    if provider_id is None or provider_id == "0":
        return None

    expected = (
        f"{API_SPORTS_MEDIA}"
        f"/football/players/{quote(provider_id)}.png"
    )

    if not raw_photo_url:
        return expected

    parsed = urlparse(str(raw_photo_url))
    if (
        parsed.scheme == "https"
        and parsed.netloc == "media.api-sports.io"
        and parsed.path == f"/football/players/{provider_id}.png"
    ):
        return str(raw_photo_url)

    return expected


def official_pfl_player_photo_url(raw_url):
    """Permit only official PFL uploaded portraits (no arbitrary hotlinks).

    A PFL native ID is NOT an API-Football ID. The image must come from the
    saved, independently verified official player/gallery HTML.
    """
    if not isinstance(raw_url, str) or not 1 <= len(raw_url) <= 500:
        return None
    value = raw_url.strip()
    if value.startswith("/uploads/"):
        value = "https://pfl.ua" + value
    elif value.startswith("uploads/"):
        value = "https://pfl.ua/" + value
    parsed = urlparse(value)
    if (
        parsed.scheme != "https"
        or parsed.netloc not in ("pfl.ua", "www.pfl.ua")
        or parsed.query or parsed.fragment or parsed.params
        or not re.fullmatch(
            r"/uploads/[0-9]{4}/[A-Za-z0-9._-]+\.(?:jpe?g|png|webp)",
            parsed.path, re.IGNORECASE,
        )
    ):
        return None
    return "https://pfl.ua" + parsed.path


def _trusted_raw_logo(raw_logo_url, provider_id):
    if not raw_logo_url:
        return None

    parsed = urlparse(str(raw_logo_url))
    expected_path = f"/football/teams/{provider_id}.png"

    if (
        parsed.scheme == "https"
        and parsed.netloc == "media.api-sports.io"
        and parsed.path == expected_path
    ):
        return str(raw_logo_url)

    return None


def resolve_team_logo(
    external_id,
    *,
    team_id=None,
    raw_logo_url=None,
    registry=TEAM_LOGO_REGISTRY,
    unavailable_ids=UNAVAILABLE_TEAM_LOGOS,
):
    provider_id = _provider_id(external_id)

    if provider_id is None:
        return TeamLogoResolution(
            None,
            "missing_identity",
            None,
            None,
        )

    asset = verified_logo_asset(
        team_id=team_id,
        provider_id=provider_id,
        registry=registry,
    )

    if asset is not None:
        return TeamLogoResolution(
            asset.public_url,
            "verified_hosted",
            asset.source_provider,
            provider_id,
        )

    if provider_id in unavailable_ids:
        return TeamLogoResolution(
            None,
            "known_unavailable",
            "api_football",
            provider_id,
        )

    return TeamLogoResolution(
        _trusted_raw_logo(raw_logo_url, provider_id)
        or _provider_logo_url(provider_id),
        "provider_unverified",
        "api_football",
        provider_id,
    )


# Native IDs and crest files verified on the official PFL club pages.
# The TV-standings image differs from the usable club crest for these IDs.
# These exceptions must never be resolved by matching a team name.
PFL_OFFICIAL_CLUB_LOGO_EXCEPTIONS = {
    ("2b", "1577"): "https://pfl.ua/uploads/2507/iOcb2Z6mZGlM0TkexcqdWZBuPPXwWTCq.png",
    ("2b", "1593"): "https://pfl.ua/uploads/2607/02Yq_z3zZX5pDkGVgGY3HgnU-4koqXd2.png",
}


# Stable canonical Magicscore IDs verified against our public team pages:
# /team/672/karbon-cherkasy/ and /team/718/atlet/.
# PFL identity and artwork are pinned to the official club pages; no fuzzy
# matching, provider calls or raw-data projection needed for these two clubs.
PFL_CANONICAL_TEAM_LOGOS = {
    672: PFL_OFFICIAL_CLUB_LOGO_EXCEPTIONS[("2b", "1593")],
    718: PFL_OFFICIAL_CLUB_LOGO_EXCEPTIONS[("2b", "1577")],
}


def official_pfl_logo_source(group, native_id, url):
    """Proof that a URL is the specific official PFL asset for this native ID."""
    group, native_id = str(group), str(native_id)
    if group not in ("1", "2a", "2b") or not native_id.isdecimal():
        return None
    if url == f"https://pfl.ua/upload/tv/{group}/{native_id}.png":
        return "/standing-json-tv/" + group
    special = PFL_OFFICIAL_CLUB_LOGO_EXCEPTIONS.get((group, native_id))
    if special and url == special:
        return "/team/view/" + native_id
    return None


def trusted_pfl_team_logo(raw_data):
    """Only exact official PFL TV logo URL with corroborated native team ID."""
    if not isinstance(raw_data, dict):
        return None
    logo = raw_data.get("pfl_official_logo")
    if (not isinstance(logo, dict)
            or logo.get("provider") != "pfl_official"
            or logo.get("identity_verified") is not True):
        return None
    team = str(logo.get("team_external_id") or "")
    group = str(logo.get("group") or "")
    source = str(logo.get("source") or "")
    url = str(logo.get("url") or "")
    if group not in ("1", "2a", "2b") or not team.isdecimal():
        return None
    if source != official_pfl_logo_source(group, team, url):
        return None
    return url


def team_logo_url(
    external_id,
    *,
    team_id=None,
    raw_logo_url=None,
    country_code=None,
    is_national=False,
    pfl_raw_data=None,
):
    resolution = resolve_team_logo(
        external_id,
        team_id=team_id,
        raw_logo_url=raw_logo_url,
    )
    # Preserve verified hosted assets; do not replace them with third-party
    # network images. For unverified API-Football media and missing IDs, use
    # a proven official PFL team crest instead of an unreliable placeholder.
    if resolution.status == "verified_hosted" and resolution.url:
        return resolution.url
    # Known canonical IDs use the verified official club-page crest even when
    # a stale standings-TV crest or missing projection exists in raw data.
    known_pfl = PFL_CANONICAL_TEAM_LOGOS.get(team_id)
    if known_pfl:
        return known_pfl
    official_pfl = trusted_pfl_team_logo(pfl_raw_data)
    if official_pfl:
        return official_pfl
    if resolution.url:
        return resolution.url
    if is_national and len(str(country_code or "").strip()) == 2:
        return country_flag_url(country_code)
    return None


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
