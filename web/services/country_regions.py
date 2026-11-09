"""Known football country identities for the read-only tournament navigation.

No geopolitics inference by league name and no third-party country API.
Only explicitly recognized names/codes receive a continent or flag.
Source labels may contain spaces, hyphens or underscores.
"""
import re
import unicodedata


def normalize_country(value):
    text = unicodedata.normalize("NFKD", str(value or ""))
    text = "".join(c for c in text if not unicodedata.combining(c))
    return re.sub(r"[^a-z0-9]+", "-", text.casefold()).strip("-")


COUNTRY_GROUPS = {
    "europe": """
        albania andorra armenia austria azerbaijan belarus belgium bosnia
        bosnia-and-herzegovina bulgaria croatia cyprus czech-republic
        czechia denmark england estonia faroe-islands finland france georgia
        germany gibraltar greece hungary iceland ireland italy kazakhstan
        kosovo latvia liechtenstein lithuania luxembourg macedonia
        north-macedonia malta moldova montenegro netherlands
        northern-ireland norway poland portugal romania russia san-marino
        scotland serbia slovakia slovenia spain sweden switzerland turkey
        ukraine wales
    """,
    "asia": """
        afghanistan bahrain bangladesh bhutan brunei cambodia china
        chinese-taipei hong-kong india indonesia iran iraq israel japan
        jordan kuwait kyrgyzstan laos lebanon macao malaysia maldives
        mongolia myanmar nepal north-korea oman pakistan palestine
        philippines qatar saudi-arabia singapore south-korea sri-lanka
        syria tajikistan thailand timor-leste turkmenistan
        united-arab-emirates uzbekistan vietnam yemen
    """,
    "americas": """
        antigua-and-barbuda aruba bahamas barbados belize bermuda bolivia
        brazil canada cayman-islands chile colombia costa-rica cuba curacao
        dominica dominican-republic ecuador el-salvador grenada guadeloupe
        guatemala guyana haiti honduras jamaica martinique mexico montserrat
        nicaragua panama paraguay peru puerto-rico saint-lucia
        saint-kitts-and-nevis saint-vincent-and-the-grenadines suriname
        trinidad-and-tobago usa united-states uruguay venezuela
    """,
    "africa": """
        algeria angola benin botswana burkina-faso burundi cameroon
        cape-verde central-african-republic chad comoros congo congo-dr
        democratic-republic-of-the-congo djibouti egypt equatorial-guinea
        eritrea eswatini ethiopia gabon gambia ghana guinea guinea-bissau
        ivory-coast kenya lesotho liberia libya madagascar malawi mali
        mauritania mauritius morocco mozambique namibia niger nigeria
        rwanda sao-tome-and-principe senegal seychelles sierra-leone
        somalia south-africa south-sudan sudan tanzania togo tunisia
        uganda zambia zimbabwe
    """,
    "oceania": """
        australia cook-islands fiji french-polynesia guam
        new-caledonia new-zealand papua-new-guinea samoa
        solomon-islands tahiti tonga vanuatu
    """,
}
COUNTRY_GROUPS = {
    region: frozenset(words.split())
    for region, words in COUNTRY_GROUPS.items()
}

# ISO 3166-1 alpha-2 football identities omitted from the older site list.
# Keeping explicit mappings prevents invented flags for unknown source codes.
EXTRA_COUNTRY_CODES = {
    "africa": "BJ BW BI CV CF TD KM DJ GQ ER GW MG MW MR MU MZ NA NE ST SC SL SS",
    "asia": "BN BT LK MV MN MM NP KP PK TL",
    "americas": "AG AW BS BB BZ BM KY DM GD GP MQ MS PR LC KN VC",
    "oceania": "CK PF GU PG WS TO",
    "europe": "FO LI LU MD MK ME",
}
EXTRA_COUNTRY_CODES = {
    region: frozenset(codes.split())
    for region, codes in EXTRA_COUNTRY_CODES.items()
}
EXTRA_FLAG_CODES = {
    "albania": "al", "armenia": "am", "azerbaijan": "az",
    "bangladesh": "bd", "barbados": "bb", "benin": "bj",
    "bermuda": "bm", "bhutan": "bt", "bolivia": "bo",
    "botswana": "bw", "brunei": "bn", "burkina-faso": "bf",
    "burundi": "bi", "cameroon": "cm", "cape-verde": "cv",
    "central-african-republic": "cf", "chad": "td",
    "comoros": "km", "congo": "cg", "congo-dr": "cd",
    "costa-rica": "cr", "cuba": "cu", "curacao": "cw",
    "dominican-republic": "do", "el-salvador": "sv",
    "equatorial-guinea": "gq", "eritrea": "er",
    "estonia": "ee", "ethiopia": "et", "faroe-islands": "fo",
    "fiji": "fj", "gabon": "ga", "gambia": "gm",
    "guadeloupe": "gp", "guatemala": "gt", "guinea": "gn",
    "guinea-bissau": "gw", "haiti": "ht", "honduras": "hn",
    "hong-kong": "hk", "iran": "ir", "iraq": "iq",
    "ivory-coast": "ci", "jamaica": "jm", "jordan": "jo",
    "kenya": "ke", "kosovo": "xk", "kuwait": "kw",
    "kyrgyzstan": "kg", "laos": "la", "latvia": "lv",
    "lebanon": "lb", "lesotho": "ls", "liberia": "lr",
    "libya": "ly", "lithuania": "lt", "luxembourg": "lu",
    "macao": "mo", "macedonia": "mk", "malawi": "mw",
    "malaysia": "my", "maldives": "mv", "mali": "ml",
    "malta": "mt", "mauritania": "mr", "mauritius": "mu",
    "moldova": "md", "mongolia": "mn", "montenegro": "me",
    "mozambique": "mz", "myanmar": "mm", "namibia": "na",
    "nepal": "np", "nicaragua": "ni", "niger": "ne",
    "north-korea": "kp", "oman": "om", "pakistan": "pk",
    "palestine": "ps", "panama": "pa", "paraguay": "py",
    "philippines": "ph", "puerto-rico": "pr",
    "rwanda": "rw", "san-marino": "sm", "senegal": "sn",
    "sierra-leone": "sl", "singapore": "sg", "somalia": "so",
    "south-sudan": "ss", "sri-lanka": "lk", "sudan": "sd",
    "suriname": "sr", "syria": "sy", "tajikistan": "tj",
    "tanzania": "tz", "togo": "tg",
    "trinidad-and-tobago": "tt", "turkmenistan": "tm",
    "uganda": "ug", "uzbekistan": "uz", "venezuela": "ve",
    "yemen": "ye", "zambia": "zm", "zimbabwe": "zw",
    "aruba": "aw", "bahamas": "bs", "belize": "bz",
    "israel": "il", "south-africa": "za",
}


# Human-readable fallback for old canonical tournament rows that have
# only a two-letter country code and no provider country name.
EXTRA_NAME_BY_CODE = {
    alpha2.upper(): slug.replace("-", " ").title()
    for slug, alpha2 in EXTRA_FLAG_CODES.items()
}
EXTRA_NAME_BY_CODE.update({
    "CD": "Congo-DR", "BF": "Burkina-Faso",
    "CI": "Ivory-Coast", "MK": "Macedonia",
})


def region_by_country(*, name="", code=""):
    code = str(code or "").strip().upper()
    for region, codes in EXTRA_COUNTRY_CODES.items():
        if code in codes:
            return region
    normalized = normalize_country(name)
    if not normalized or normalized in {"world", "international", "global"}:
        return None
    for region, names in COUNTRY_GROUPS.items():
        if normalized in names:
            return region
    return None


def country_flag_emoji(*, country_name="", country_code="", known_iso2=None):
    normalized = normalize_country(country_name)
    if normalized in {"world", "international", "global", "europe"}:
        return ""
    two = (
        known_iso2.get(country_name)
        if known_iso2 else None
    ) or EXTRA_FLAG_CODES.get(normalized)
    if not two:
        code = str(country_code or "").strip().upper()
        if len(code) == 2 and region_by_country(code=code, name=country_name):
            two = code.lower()
    if not two or not re.fullmatch(r"[a-z]{2}", two):
        return ""
    return "".join(chr(0x1F1E6 + ord(letter) - 97) for letter in two)
