"""Display-only entity localization; never modify canonical match/team/player IDs.

Reviewed catalog is versioned and shipped with the web release. Unknown names
stay in provider spelling rather than being mistransliterated or guessed.
"""
from __future__ import annotations

import json
from functools import lru_cache
from pathlib import Path

from django import template
from django.utils.translation import get_language

register = template.Library()

LANGUAGES = {"ru": 0, "uk": 1, "en": 2}
CATALOG = Path(__file__).resolve().parent.parent / "data" / "entity_name_translations.json"


def _key(value):
    return " ".join(str(value or "").strip().casefold().split())


@lru_cache(maxsize=1)
def _indexed_catalog():
    data = json.loads(CATALOG.read_text(encoding="utf-8"))
    if data.get("version") != 1:
        raise ValueError("Unsupported entity translation catalog")
    indexed = {}
    for kind, rows in data["kind"].items():
        mapping = {}
        for row in rows:
            if not isinstance(row, list) or len(row) < 4:
                raise ValueError("Malformed entity locale row")
            translated = tuple(row[1:4])
            for alias in [row[0], *row[4:], *translated]:
                key = _key(alias)
                if not key:
                    continue
                # Never pick an arbitrary winner when two clubs share an alias.
                existing = mapping.get(key)
                if existing is not None and existing != translated:
                    mapping[key] = None
                elif key not in mapping:
                    mapping[key] = translated
        indexed[kind] = mapping
    return indexed


def localize_entity_name(value, kind, language=None):
    name = getattr(value, "name", value)
    if not isinstance(name, str):
        return "" if name is None else str(name)
    lang = str(language or get_language() or "ru").split("-", 1)[0].lower()
    index = LANGUAGES.get(lang)
    if index is None:
        return name
    translations = _indexed_catalog().get(kind, {}).get(_key(name))
    if not translations:
        return name
    return translations[index] or name


@register.filter
def team_name_i18n(value):
    return localize_entity_name(value, "team")


@register.filter
def tournament_name_i18n(value):
    return localize_entity_name(value, "tournament")


@register.filter
def player_name_i18n(value):
    return localize_entity_name(value, "player")


@register.filter
def nationality_name_i18n(value):
    """Display readable country names, never bare ISO codes in player tooltips."""
    from web.services.localization import country_name
    from web.services.player_nationality import _COUNTRIES, country_code

    code = country_code(value)
    if not code:
        return value or ""
    if code == "gb-nir":
        source = "Northern-Ireland"
    elif code in ("gb-eng", "gb-sct", "gb-wls"):
        source = {"gb-eng": "England", "gb-sct": "Scotland", "gb-wls": "Wales"}[code]
    else:
        source = _COUNTRIES[code].split("|", 1)[0].title()
    return country_name(source) or source
