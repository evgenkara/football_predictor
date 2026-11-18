"""Content-only whitelist; never restricts collectors, LIVE or football product."""

import re

PRIORITY = {"A": 1.0, "B": 0.75, "C": 0.5}
_COUNTRIES = {
    "england": "GB", "eng": "GB", "uk": "GB", "united kingdom": "GB",
    "spain": "ES", "esp": "ES", "italy": "IT", "ita": "IT",
    "germany": "DE", "ger": "DE", "france": "FR", "fra": "FR",
    "ukraine": "UA", "ukr": "UA", "portugal": "PT",
    "netherlands": "NL", "turkey": "TR", "türkiye": "TR",
    "brazil": "BR", "argentina": "AR", "usa": "US", "united states": "US",
    "saudi arabia": "SA", "mexico": "MX", "japan": "JP",
    "south korea": "KR", "korea republic": "KR",
    "world": "WORLD", "international": "WORLD",
    "europe": "EUROPE", "asia": "ASIA", "africa": "AFRICA",
}
_NATIONAL = {
    "GB": {"premier league": "A", "fa cup": "B", "efl cup": "B"},
    "ES": {"la liga": "A", "primera division": "A", "copa del rey": "B"},
    "IT": {"serie a": "A", "coppa italia": "B"},
    "DE": {"bundesliga": "A", "dfb pokal": "B"},
    "FR": {"ligue 1": "A", "coupe de france": "B"},
    "UA": {"premier league": "B", "ukrainian premier league": "B", "upl": "B"},
    "PT": {"primeira liga": "B", "liga portugal": "B"},
    "NL": {"eredivisie": "B"},
    "TR": {"super lig": "B", "süper lig": "B"},
    "BR": {"serie a": "B", "brasileirao serie a": "B"},
    "AR": {"liga profesional argentina": "B", "primera division": "B"},
    "US": {"major league soccer": "C", "mls": "C"},
    "SA": {"saudi pro league": "C"},
    "MX": {"liga mx": "C"},
    "JP": {"j1 league": "C"},
    "KR": {"k league 1": "C"},
}
_GLOBAL = {
    "uefa champions league": "A",
    "uefa european championship": "A",
    "fifa world cup": "A",
    "uefa europa league": "B",
    "uefa conference league": "B",
    "uefa europa conference league": "B",
    "copa america": "B",
    "africa cup of nations": "B",
    "afc asian cup": "B",
    "uefa nations league": "B",
    "afc champions league elite": "C",
}
_EUROPE_ONLY = {
    "champions league": "A", "europa league": "B",
    "conference league": "B", "european championship": "A",
}


def _name(value):
    return " ".join(re.sub(r"[^\w\s]+", " ", str(value or "").casefold()).split())


def competition_tier(name, country):
    country = str(country or "").strip()
    country = _COUNTRIES.get(country.casefold(), country.upper())
    key = _name(name)
    tier = _NATIONAL.get(country, {}).get(key)
    if tier:
        return tier
    if country == "EUROPE" and key in _EUROPE_ONLY:
        return _EUROPE_ONLY[key]
    if country in {"EUROPE", "WORLD", "ASIA", "AFRICA", "INT"}:
        return _GLOBAL.get(key)
    return None


def parse_explicit_ids(value):
    """Format A:12,13;B:22;C:30. No guesses on duplicates or malformed data."""
    if value in ("", None):
        return {}
    if not isinstance(value, str):
        raise ValueError("Editorial IDs must be a string.")
    result = {}
    for group in value.split(";"):
        parts = group.split(":")
        if len(parts) != 2:
            raise ValueError("Expected A:ids;B:ids;C:ids.")
        tier, raw = parts[0].strip().upper(), parts[1]
        if tier not in PRIORITY or not raw.strip():
            raise ValueError("Invalid editorial priority tier.")
        for token in raw.split(","):
            token = token.strip()
            if not re.fullmatch(r"[1-9]\d*", token):
                raise ValueError("Canonical tournament IDs must be positive.")
            pk = int(token)
            if pk in result:
                raise ValueError("Duplicate tournament override.")
            result[pk] = tier
    return result


def approved_tournaments(tournaments, overrides=None):
    """Return canonical ID->tier; unknown rows are never implicitly approved."""
    explicit = dict(overrides or {})
    found, allowed = set(), {}
    for tournament in tournaments:
        pk = tournament.pk
        found.add(pk)
        tier = explicit.get(pk) or competition_tier(
            tournament.name, tournament.country_code
        )
        if tier in PRIORITY:
            allowed[pk] = tier
    if set(explicit) - found:
        raise ValueError("Editorial overrides contain nonexistent tournament IDs.")
    return allowed
