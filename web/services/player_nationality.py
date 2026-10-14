"""Conservative nationality -> flag display for verified player fields.

A club's country, league or the spelling of a player's name is NOT evidence
of citizenship. Never infer nationality from any of these. Unknown stays blank.
No external flag-image requests: Unicode regional-indicator emoji only.
"""
from __future__ import annotations

import re
import unicodedata


# The first value is the ISO 3166-1 alpha-2 flag code. Additional entries
# are explicit source language aliases, not fuzzy or derived matches.
_COUNTRIES = {
    "af": "afghanistan", "al": "albania", "dz": "algeria",
    "ad": "andorra", "ao": "angola", "ag": "antigua and barbuda",
    "ar": "argentina|argentinian|argentine", "am": "armenia",
    "au": "australia|australian", "at": "austria", "az": "azerbaijan",
    "bs": "bahamas", "bh": "bahrain", "bd": "bangladesh",
    "bb": "barbados", "by": "belarus|білорусь|беларусь",
    "be": "belgium|belgian", "bz": "belize", "bj": "benin",
    "bt": "bhutan", "bo": "bolivia", "ba": "bosnia and herzegovina|bosnia",
    "bw": "botswana", "br": "brazil|brasil|brazilian",
    "bn": "brunei", "bg": "bulgaria|болгарія|болгария",
    "bf": "burkina faso", "bi": "burundi", "kh": "cambodia",
    "cm": "cameroon", "ca": "canada|canadian",
    "cv": "cape verde|cabo verde", "cf": "central african republic",
    "td": "chad", "cl": "chile", "cn": "china",
    "co": "colombia|colombian", "km": "comoros",
    "cg": "congo|republic of the congo",
    "cd": "dr congo|democratic republic of the congo|congo dr",
    "cr": "costa rica", "ci": "ivory coast|cote d ivoire|côte d'ivoire",
    "hr": "croatia|croatian|хорватія|хорватия",
    "cu": "cuba", "cy": "cyprus", "cz": "czechia|czech republic|czech",
    "dk": "denmark|danish", "dj": "djibouti",
    "dm": "dominica", "do": "dominican republic",
    "ec": "ecuador", "eg": "egypt|egyptian",
    "sv": "el salvador", "gq": "equatorial guinea", "er": "eritrea",
    "ee": "estonia", "sz": "eswatini|swaziland", "et": "ethiopia",
    "fj": "fiji", "fi": "finland|finnish",
    "fr": "france|french|франція|франция", "ga": "gabon",
    "gm": "gambia", "ge": "georgia|грузія|грузия",
    "de": "germany|german|німеччина|германия",
    "gh": "ghana", "gr": "greece|greek|греція|греция",
    "gd": "grenada", "gt": "guatemala", "gn": "guinea",
    "gw": "guinea bissau", "gy": "guyana",
    "ht": "haiti", "hn": "honduras",
    "hu": "hungary|hungarian|угорщина|венгрия",
    "is": "iceland", "in": "india", "id": "indonesia",
    "ir": "iran", "iq": "iraq",
    "ie": "ireland|republic of ireland|irish",
    "il": "israel", "it": "italy|italian|італія|италия",
    "jm": "jamaica", "jp": "japan|japanese",
    "jo": "jordan", "kz": "kazakhstan|казахстан",
    "ke": "kenya", "ki": "kiribati", "kp": "north korea",
    "kr": "south korea|korea republic|republic of korea",
    "kw": "kuwait", "kg": "kyrgyzstan",
    "la": "laos", "lv": "latvia|латвія|латвия",
    "lb": "lebanon", "ls": "lesotho", "lr": "liberia",
    "ly": "libya", "li": "liechtenstein",
    "lt": "lithuania|литва", "lu": "luxembourg",
    "mg": "madagascar", "mw": "malawi",
    "my": "malaysia", "mv": "maldives", "ml": "mali",
    "mt": "malta", "mh": "marshall islands",
    "mr": "mauritania", "mu": "mauritius", "mx": "mexico|mexican",
    "fm": "micronesia", "md": "moldova|молдова",
    "mc": "monaco", "mn": "mongolia", "me": "montenegro|чорногорія|черногория",
    "ma": "morocco|moroccan", "mz": "mozambique", "mm": "myanmar",
    "na": "namibia", "nr": "nauru", "np": "nepal",
    "nl": "netherlands|dutch|holland|нідерланди|нидерланды",
    "nz": "new zealand", "ni": "nicaragua", "ne": "niger",
    "ng": "nigeria|nigerian", "mk": "north macedonia|macedonia",
    "no": "norway|norwegian", "om": "oman",
    "pk": "pakistan", "pw": "palau", "ps": "palestine",
    "pa": "panama", "pg": "papua new guinea",
    "py": "paraguay", "pe": "peru",
    "ph": "philippines", "pl": "poland|polish|польща|польша",
    "pt": "portugal|portuguese|португалія|португалия",
    "qa": "qatar", "ro": "romania|romanian|румунія|румыния",
    "ru": "russia|russian|росія|россия",
    "rw": "rwanda", "kn": "saint kitts and nevis",
    "lc": "saint lucia", "vc": "saint vincent and the grenadines",
    "ws": "samoa", "sm": "san marino", "st": "sao tome and principe",
    "sa": "saudi arabia", "sn": "senegal",
    "rs": "serbia|serbian|сербія|сербия",
    "sc": "seychelles", "sl": "sierra leone",
    "sg": "singapore", "sk": "slovakia|slovak",
    "si": "slovenia|slovenian", "sb": "solomon islands",
    "so": "somalia", "za": "south africa",
    "ss": "south sudan", "es": "spain|spanish|іспанія|испания",
    "lk": "sri lanka", "sd": "sudan",
    "sr": "suriname", "se": "sweden|swedish",
    "ch": "switzerland|swiss", "sy": "syria",
    "tj": "tajikistan", "tz": "tanzania",
    "th": "thailand", "tl": "timor leste|east timor",
    "tg": "togo", "to": "tonga",
    "tt": "trinidad and tobago", "tn": "tunisia|tunisian",
    "tr": "turkey|turkiye|türkiye|turkish|туреччина|турция",
    "tm": "turkmenistan", "tv": "tuvalu", "ug": "uganda",
    "ua": "ukraine|ukrainian|україна|украина",
    "ae": "united arab emirates|uae", "gb": "united kingdom|british|great britain|uk",
    "us": "united states|united states of america|usa|american",
    "uy": "uruguay|uruguayan", "uz": "uzbekistan",
    "vu": "vanuatu", "va": "vatican city",
    "ve": "venezuela", "vn": "vietnam",
    "ye": "yemen", "zm": "zambia", "zw": "zimbabwe",
}


def _clean(value):
    if not isinstance(value, str):
        return ""
    if len(value) > 90:
        return ""
    value = unicodedata.normalize("NFKD", value.strip().casefold())
    value = "".join(ch for ch in value if not unicodedata.combining(ch))
    return " ".join(re.sub(r"[._-]+", " ", value).split())


# API-Football reports some constituent football associations as nationality.
# England / Scotland / Wales have Unicode subdivision flags; Northern
# Ireland has no generally supported standalone flag and uses the UK flag.
_COUNTRIES.update({
    "gb-eng": "england|english",
    "gb-sct": "scotland|scottish",
    "gb-wls": "wales|welsh",
    "gb-nir": "northern ireland",
})

_TO_CODE = {}
for _code, _names in _COUNTRIES.items():
    _TO_CODE[_clean(_code)] = _code
    for _name in _names.split("|"):
        _TO_CODE[_clean(_name)] = _code


def country_code(value):
    """Return explicit ISO code or None, without name/club inference."""
    return _TO_CODE.get(_clean(value))


def nationality_flag(value):
    """Unicode emoji for an explicitly supplied nationality; else empty."""
    code = country_code(value)
    if not code:
        return ""
    if code in ("gb-eng", "gb-sct", "gb-wls"):
        suffix = code.split("-", 1)[1]
        return "🏴" + "".join(chr(0xE0000 + ord(ch)) for ch in "gb" + suffix) + chr(0xE007F)
    if code == "gb-nir":
        return "🇬🇧"
    return "".join(chr(127397 + ord(ch)) for ch in code.upper())
