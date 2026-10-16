"""Display-only entity localization; never modify canonical match/team/player IDs.

Reviewed catalog is versioned and shipped with the web release. Unreviewed
Latin names retain their original spelling; Cyrillic names may be romanized
for English display without changing stored canonical identity.
"""
from __future__ import annotations

import json
import re
import unicodedata
from functools import lru_cache
from pathlib import Path

from django import template
from django.utils.translation import get_language

register = template.Library()

LANGUAGES = {"ru": 0, "uk": 1, "en": 2}
CATALOG = Path(__file__).resolve().parent.parent / "data" / "entity_name_translations.json"

TEAM_ID_CATALOG = (
    Path(__file__).resolve().parent.parent / "data" / "team_locale_overrides.json"
)


@lru_cache(maxsize=1)
def _team_id_catalog():
    """Approved locales bound to canonical Team PK + identity signature.

    No database work during template rendering; stale signatures are ignored.
    """
    document = json.loads(TEAM_ID_CATALOG.read_text(encoding="utf-8"))
    if document.get("version") != 1:
        raise ValueError("Unsupported team locale override version")
    indexed = {}
    for row in document.get("teams", []):
        team_id = row.get("team_id")
        if not isinstance(team_id, int) or team_id <= 0 or team_id in indexed:
            raise ValueError("Invalid/duplicate canonical team locale ID")
        if any(
            not isinstance(row.get(k), str) or not row[k].strip()
            for k in ("canonical_name", "ru", "uk", "en")
        ):
            raise ValueError("Unreviewed or incomplete team locale entry")
        indexed[team_id] = row
    return indexed


def _identity_team_localization(value, name, language):
    """Resolve only if the reviewed row still belongs to THIS team identity."""
    team_id = getattr(value, "pk", None)
    if not isinstance(team_id, int) or team_id <= 0:
        return None
    record = _team_id_catalog().get(team_id)
    if record is None:
        return None
    if _key(record["canonical_name"]) != _key(name):
        # Test databases, other environments and import reseeding can reuse
        # the same integer PK for a *different* club. In that case the
        # ID-specific record is irrelevant; try the unambiguous name catalog.
        return None
    if (
        str(record.get("country_code") or "").upper()
        != str(getattr(value, "country_code", "") or "").upper()
        or str(record.get("gender") or "").casefold()
        != str(getattr(value, "gender", "") or "").casefold()
    ):
        # Same name but changed country/gender: do not borrow a translation
        # from another club with an ambiguous name.
        return name
    return record[language]


def identity_team_search_records(query, *, limit=120):
    """ID + identity signature for reviewed multilingual search matches."""
    key = _key(query)
    if len(key) < 2:
        return ()
    result = []
    for team_id, record in _team_id_catalog().items():
        if any(key in _key(record[lang]) for lang in ("ru", "uk", "en")):
            result.append((
                team_id,
                record["canonical_name"],
                record.get("country_code") or "",
                record.get("gender") or "",
            ))
            if len(result) > limit:
                return ()
    return tuple(result)


def identity_team_search_ids(query, *, limit=120):
    """Stable ID list for approved names, with no fuzzy identity matching."""
    return tuple(
        row[0] for row in identity_team_search_records(query, limit=limit)
    )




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



@lru_cache(maxsize=1)
def _curated_team_search_index():
    """Pure reviewed-name search index. Never resolve a club by fuzzy ID."""
    rows = json.loads(CATALOG.read_text(encoding="utf-8"))["kind"]["team"]
    safe = _indexed_catalog()["team"]
    index = []
    for row in rows:
        canonical = tuple(dict.fromkeys(str(value).strip() for value in
            [row[0], *row[1:]] if value))
        translations = tuple(row[1:4])
        # Ambiguous aliases are never eligible for automatic expansion.
        searchable = tuple(
            _key(alias) for alias in canonical
            if safe.get(_key(alias)) == translations
        )
        if searchable:
            index.append((canonical, searchable))
    return tuple(index)


def curated_team_search_aliases(query, *, limit=120):
    """Names from reviewed entries whose RU/UK/EN spelling matches query.

    Used by the site search to find canonical Team rows using an alternate
    display language. No DB writes, provider HTTP, or generated translations.
    """
    key = _key(query)
    if len(key) < 2:
        return ()
    result = set()
    for names, aliases in _curated_team_search_index():
        if any(key in alias for alias in aliases):
            result.update(names)
            if len(result) > limit:
                return ()  # Broad query: do not build unbounded SQL IN.
    return tuple(sorted(result))


# Fallback is strictly a phonetic display transliteration, not a source
# translation or an identity match. Reviewed catalog spellings always win.
_CYRILLIC = re.compile(r"[А-Яа-яЁёІіЇїЄєҐґ]+")
_LATIN = re.compile(r"[A-Za-zÀ-ÿĀ-ž]+")
_RU_ROMAN = dict(zip(
    "абвгдеёжзийклмнопрстуфхцчшщъыьэюя",
    ("a","b","v","g","d","e","yo","zh","z","i","y","k","l","m",
     "n","o","p","r","s","t","u","f","kh","ts","ch","sh",
     "shch","","y","","e","yu","ya"),
))
_UK_ROMAN = dict(zip(
    "абвгґдеєжзиіїйклмнопрстуфхцчшщьюя",
    ("a","b","v","h","g","d","e","ie","zh","z","y","i",
     "i","i","k","l","m","n","o","p","r","s","t","u",
     "f","kh","ts","ch","sh","shch","","iu","ia"),
))
_INITIAL_UK = {"є":"ye", "ї":"yi", "й":"y", "ю":"yu", "я":"ya"}
_LATIN_DIACRITIC = str.maketrans({
    "ł":"l", "ø":"o", "æ":"ae", "œ":"oe", "ß":"ss",
    "đ":"d", "þ":"th", "ð":"d",
})
_ROMAN_DIGRAPHS = (
    ("shch", "щ"), ("tsch", "ч"), ("dzh", "дж"),
    ("sch", "ш"), ("zh", "ж"), ("kh", "х"),
    ("tch", "ч"), ("sh", "ш"), ("ch", "ч"),
    ("ts", "ц"), ("ph", "ф"), ("th", "т"),
    ("ck", "к"), ("qu", "кв"), ("yu", "ю"),
    ("ya", "я"), ("yo", "ё"), ("ye", "е"),
    ("ee", "и"), ("oo", "у"),
)
_RU_LETTERS = dict(zip(
    "abcdefghijklmnopqrstuvwxyz",
    ("а","б","к","д","е","ф","г","х","и","дж","к","л",
     "м","н","о","п","к","р","с","т","у","в","в","кс","и","з"),
))
_UK_LETTERS = dict(_RU_LETTERS, i="і", y="і")
_SPECIAL_TERMS = {
    "ru": {"fc": "ФК", "cf": "ФК", "sc": "СК"},
    "uk": {"fc": "ФК", "cf": "ФК", "sc": "СК"},
}
_TOURNAMENT_TERMS = {
    "ru": {"league":"Лига", "cup":"Кубок", "division":"Дивизион",
           "championship":"Чемпионат", "premier":"Премьер",
           "super":"Супер", "national":"Национальная",
           "women":"Женщины", "youth":"Молодёжная"},
    "uk": {"league":"Ліга", "cup":"Кубок", "division":"Дивізіон",
           "championship":"Чемпіонат", "premier":"Прем'єр",
           "super":"Супер", "national":"Національна",
           "women":"Жінки", "youth":"Молодіжна"},
}


def _romanize_word(match):
    source = match.group()
    is_ukrainian = bool(re.search(r"[іїєґ]", source.casefold()))
    table = _UK_ROMAN if is_ukrainian else _RU_ROMAN
    converted = []
    for index, char in enumerate(source.casefold()):
        piece = (
            _INITIAL_UK.get(char, table.get(char, char))
            if is_ukrainian and index == 0 else table.get(char, char)
        )
        converted.append(piece)
    result = "".join(converted)
    if source.isupper():
        return result.upper()
    return result.capitalize() if source[0].isupper() else result


def _cyrillicize_word(match, language, kind):
    source = match.group()
    word = unicodedata.normalize(
        "NFKD", source.casefold().translate(_LATIN_DIACRITIC),
    )
    word = "".join(ch for ch in word if not unicodedata.combining(ch))
    if kind == "tournament" and word in _TOURNAMENT_TERMS[language]:
        return _TOURNAMENT_TERMS[language][word]
    if word in _SPECIAL_TERMS[language]:
        return _SPECIAL_TERMS[language][word]
    if source.isupper() and len(source) <= 4:
        return source
    table = _RU_LETTERS if language == "ru" else _UK_LETTERS
    parts, i = [], 0
    while i < len(word):
        replacement = None
        for latin, cyr in _ROMAN_DIGRAPHS:
            if word.startswith(latin, i):
                replacement = cyr
                if language == "uk" and latin == "ee":
                    replacement = "і"
                if language == "uk" and latin == "yo":
                    replacement = "йо"
                break
        if replacement:
            parts.append(replacement)
            i += len(latin)
        else:
            parts.append(table.get(word[i], word[i]))
            i += 1
    result = "".join(parts)
    return result.capitalize() if source[0].isupper() else result


def _phonetic_fallback(source, kind, language):
    # Display accuracy takes priority over made-up transliterations.
    # Unreviewed Latin proper names remain unchanged for RU/UK. An unknown
    # spelling must not become a plausible but incorrect team/player identity.
    # Only Cyrillic -> Latin for EN remains safe as a display fallback.
    if language == "en":
        return _CYRILLIC.sub(_romanize_word, source)
    return source


# Names like "First League" occur in many countries. Scope these
# translations to an explicitly Ukrainian Tournament identity.
_UKRAINIAN_DIVISION_NAMES = {
    "first league": 1, "1st league": 1, "persha liha": 1, "persha liga": 1,
    "перша ліга": 1, "первая лига": 1,
    "second league": 2, "2nd league": 2, "druha liha": 2, "druha liga": 2,
    "друга ліга": 2, "вторая лига": 2,
}
_UKRAINIAN_DIVISION_LABELS = {
    1: {"ru": "Первая лига", "uk": "Перша ліга", "en": "First League"},
    2: {"ru": "Вторая лига", "uk": "Друга ліга", "en": "Second League"},
}


def ukrainian_division(value):
    """Return 1/2 only for a Ukraine Tournament with a recognized division."""
    if not hasattr(value, "name"):
        return None
    raw = getattr(value, "raw_data", None) or {}
    if not isinstance(raw, dict):
        raw = {}
    provider = raw.get("api_football") or {}
    if not isinstance(provider, dict):
        provider = {}
    # Prefer neither raw-country nor country_code in isolation: historic
    # imports sometimes retain an empty or generic provider country.
    sources = (
        str(provider.get("country") or "").casefold().strip(),
        str(getattr(value, "country_code", "") or "").casefold().strip(),
    )
    if not any(country in {"ua", "ukr", "ukraine", "україна", "украина"} for country in sources):
        return None
    return _UKRAINIAN_DIVISION_NAMES.get(_key(value.name))


def localize_entity_name(value, kind, language=None):
    name = getattr(value, "name", value)
    if not isinstance(name, str):
        return "" if name is None else str(name)
    lang = str(language or get_language() or "ru").split("-", 1)[0].lower()
    index = LANGUAGES.get(lang)
    if index is None:
        return name
    if kind == "tournament":
        division = ukrainian_division(value)
        if division is not None:
            return _UKRAINIAN_DIVISION_LABELS[division][lang]
    if kind == "team":
        verified = _identity_team_localization(value, name, lang)
        if verified is not None:
            return verified
    translations = _indexed_catalog().get(kind, {}).get(_key(name))
    if translations:
        return translations[index] or name
    if kind == "team":
        # Football clubs are proper names, not strings to transliterate.
        # "Hamburger" must never become a made-up Russian/English form.
        # Publish a verified RU/UK/EN name or preserve the original.
        return name
    return _phonetic_fallback(name, kind, lang)


@register.filter
def team_name_i18n(value):
    return localize_entity_name(value, "team")


@register.filter
def tournament_name_i18n(value):
    return localize_entity_name(value, "tournament")


# Football positions describe a player's role, not the player's identity.
# They require semantic localization rather than phonetic transliteration.
_POSITION_VARIANTS = {
    "goalkeeper": ("goalkeeper", "keeper", "g", "gk", "вр", "вратарь", "воротар"),
    "defender": ("defender", "defence", "defense", "d", "df", "def",
                 "cb", "lb", "rb", "lwb", "rwb", "защитник", "захисник"),
    "midfielder": ("midfielder", "midfield", "m", "mf", "mid",
                   "cm", "cdm", "cam", "lm", "rm", "полузащитник", "півзахисник"),
    "forward": ("forward", "striker", "attacker", "attack", "f", "fw",
                "st", "cf", "lw", "rw", "нападающий", "нападник"),
}
_POSITION_LABELS = {
    "ru": {
        "goalkeeper": "Вратарь", "defender": "Защитник",
        "midfielder": "Полузащитник", "forward": "Нападающий",
    },
    "uk": {
        "goalkeeper": "Воротар", "defender": "Захисник",
        "midfielder": "Півзахисник", "forward": "Нападник",
    },
    "en": {
        "goalkeeper": "Goalkeeper", "defender": "Defender",
        "midfielder": "Midfielder", "forward": "Forward",
    },
}
_POSITION_KEYS = {
    alias: position
    for position, aliases in _POSITION_VARIANTS.items()
    for alias in aliases
}


@register.filter
def player_position_i18n(value):
    """Translate exact known football roles; do not touch unknown provider data."""
    source = str(value or "").strip()
    if not source:
        return source
    language = str(get_language() or "ru").split("-", 1)[0].lower()
    role = _POSITION_KEYS.get(_key(source))
    return _POSITION_LABELS.get(language, {}).get(role, source)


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
