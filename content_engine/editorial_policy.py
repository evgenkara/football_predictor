"""Fail-closed editorial competition policy; never changes match collection coverage."""

from __future__ import annotations

import re
from collections import Counter

TIER_PRIORITY = {"A": 1.0, "B": 0.75, "C": 0.50}

# Exact name + country aliases, NOT substring matching. Country is part of identity:
# e.g. "Premier League" in Indonesia must never be treated as England's EPL.
_NATIONAL = {
    "GB": {
        "premier league": "A", "english premier league": "A",
        "fa cup": "B", "efl cup": "B", "league cup": "B",
    },
    "ES": {"la liga": "A", "primera division": "A", "copa del rey": "B"},
    "IT": {"serie a": "A", "coppa italia": "B"},
    "DE": {"bundesliga": "A", "1 bundesliga": "A", "dfb pokal": "B"},
    "FR": {"ligue 1": "A", "coupe de france": "B"},
    "UA": {"premier league": "B", "ukrainian premier league": "B", "upl": "B"},
    "PT": {"primeira liga": "B", "liga portugal": "B"},
    "NL": {"eredivisie": "B", "knvb beker": "B"},
    "TR": {"super lig": "B", "süper lig": "B"},
    "BR": {"serie a": "B", "brasileirao serie a": "B"},
    "AR": {"liga profesional argentina": "B", "primera division": "B"},
    "US": {"major league soccer": "C", "mls": "C"},
    "SA": {"saudi pro league": "C", "pro league": "C"},
    "MX": {"liga mx": "C"},
    "JP": {"j1 league": "C", "j league division 1": "C"},
    "KR": {"k league 1": "C"},
}
_INTERNATIONAL = {
    "uefa champions league": "A",
    "champions league": "A",
    "uefa european championship": "A",
    "european championship": "A",
    "fifa world cup": "A",
    "world cup": "A",
    "uefa europa league": "B",
    "europa league": "B",
    "uefa conference league": "B",
    "uefa europa conference league": "B",
    "conference league": "B",
    "copa america": "B",
    "africa cup of nations": "B",
    "afc asian cup": "B",
    "uefa nations league": "B",
    "afc champions league elite": "C",
    "afc champions league": "C",
}
_COUNTRIES = {
    "england": "GB", "uk": "GB", "united kingdom": "GB", "eng": "GB",
    "spain": "ES", "esp": "ES",
    "italy": "IT", "ita": "IT",
    "germany": "DE", "ger": "DE",
    "france": "FR", "fra": "FR",
    "ukraine": "UA", "ukr": "UA",
    "portugal": "PT", "netherlands": "NL", "holland": "NL",
    "turkey": "TR", "türkiye": "TR", "brazil": "BR", "argentina": "AR",
    "united states": "US", "usa": "US", "saudi arabia": "SA",
    "mexico": "MX", "japan": "JP", "south korea": "KR",
    "korea republic": "KR", "europe": "EUROPE",
    "international": "WORLD", "world": "WORLD", "asia": "ASIA",
}
_INTERNATIONAL_COUNTRIES = {"", "WORLD", "EUROPE", "ASIA", "INT", "EU"}
_ASIAN_ONLY = {"afc asian cup", "afc champions league", "afc champions league elite"}


def _normalized_name(value):
    if not isinstance(value, str):
        return ""
    value = value.casefold().replace("ı", "i")
    value = re.sub(r"[^\w\s]+", " ", value, flags=re.UNICODE)
    return " ".join(value.split())


def curated_tier(name, country_code):
    """Whitelist only exact, country-bound tournament identities."""
    country = str(country_code or "").strip()
    country = _COUNTRIES.get(country.casefold(), country.upper())
    normalized = _normalized_name(name)
    national = _NATIONAL.get(country, {})
    if normalized in national:
        return national[normalized]
    if country in _INTERNATIONAL_COUNTRIES:
        if normalized in _ASIAN_ONLY and country not in {"", "ASIA", "WORLD", "INT"}:
            return None
        # Ambiguous bare "Champions League" must be continent-tagged, never blank.
        if not country and normalized in {"champions league", "world cup", "conference league"}:
            return None
        return _INTERNATIONAL.get(normalized)
    return None


def parse_extra_tiers(value):
    """Parse explicit canonical-ID exceptions: 'A:12,13;B:22;C:34'.

    Empty is valid, invalid/duplicate/contradictory rules fail closed.
    """
    if value is None or value == "":
        return {}
    if not isinstance(value, str):
        raise ValueError("Editorial tournament overrides must be a string.")
    output = {}
    for chunk in value.split(";"):
        if not chunk.strip() or ":" not in chunk:
            raise ValueError("Expected A:ids;B:ids;C:ids.")
        label, values = chunk.split(":", 1)
        label = label.strip().upper()
        if label not in TIER_PRIORITY or not values.strip():
            raise ValueError("Unknown/empty editorial competition tier.")
        for token in values.split(","):
            if not re.fullmatch(r"[1-9][0-9]*", token.strip()):
                raise ValueError("Editorial tournament IDs must be positive integers.")
            identifier = int(token.strip())
            if identifier in output:
                raise ValueError("Editorial tournament ID is listed more than once.")
            output[identifier] = label
    return output


def max_daily_videos():
    """Three independently selected videos for each of three destinations."""
    return {"youtube": 3, "facebook": 3, "instagram": 3}
