"""Read-only competition catalog built from saved canonical fixtures.

The active ID index and localized catalog are cached; no provider HTTP or DB writes.
Competition pages remain addressable even when they have no match today.
"""
from collections import defaultdict
from datetime import timedelta

from django.core.cache import cache
from django.conf import settings
from django.db import connection
from django.urls import reverse
from django.utils import timezone
from django.utils.translation import get_language

from football.models import Match, Tournament, ExternalTournamentId
from web.services.localization import country_name
from web.services.country_regions import (
    country_flag_emoji, region_by_country, normalize_country,
    EXTRA_NAME_BY_CODE, EXTRA_FLAG_CODES, LEGACY_ISO3_COUNTRY_NAMES,
)
from web.services.media import country_flag_url, tournament_logo_url
from web.services.tournaments import (
    DEFAULT_FAVORITE_API_FOOTBALL_IDS, tournament_presentation,
)


CATALOG_CACHE_KEY = "ms:competition:active_ids:v1"
CATALOG_TTL_SECONDS = 900
CATALOG_MAX_TOURNAMENTS = 2000

# ISO2/ISO3 codes from the canonical tournament country_code, not guesses
# based on the league's name. Countries without a verified mapping go to World.
REGION_CODES = {
    "europe": set(("ENG GBR GB UK SCO WAL NIR ESP ES ITA IT DEU GER DE FRA FR UKR UA "
                   "PRT PT NLD NL BEL BE TUR TR GRC GR AUT AT CHE CH POL PL CZE CZ "
                   "HRV HR SRB RS DNK DK NOR NO SWE SE FIN FI ROU RO BGR BG HUN HU "
                   "SVK SK SVN SI ALB AL AND AD ARM AM AZE AZ BLR BY BIH BA CYP CY "
                   "EST EE GEO GE GIB GI IRL IE ISL IS KAZ KZ KOS XK LVA LV LTU LT "
                   "LUX LU MLT MT MDA MD MKD MK MNE ME RUS RU SMR SM").split()),
    "asia": set(("JPN JP CHN CN KOR KR PRK KP IND IN IDN ID THA TH VNM VN MYS MY "
                 "SGP SG PHL PH HKG HK TWN TW UZB UZ KAZ KZ IRN IR IRQ IQ SAU SA "
                 "QAT QA ARE AE UAE OMN OM BHR BH KWT KW JOR JO ISR IL PSE PS "
                 "LBN LB SYR SY YEM YE PAK PK BGD BD NPL NP LKA LK MNG MN "
                 "MMR MM KHM KH LAO LA KGZ KG TJK TJ TKM TM AFG AF").split()),
    "americas": set(("USA US CAN CA MEX MX BRA BR ARG AR CHL CL COL CO PER PE "
                     "URY UY PRY PY BOL BO ECU EC VEN VE CRI CR PAN PA GTM GT "
                     "SLV SV HND HN NIC NI CUB CU JAM JM HTI HT DOM DO "
                     "TTO TT SUR SR GUY GY").split()),
    "africa": set(("EGY EG MAR MA TUN TN DZA DZ NGA NG GHA GH ZAF ZA SEN SN "
                   "CIV CI CMR CM COD CD COG CG KEN KE UGA UG ETH ET "
                   "TZA TZ ZMB ZM ZWE ZW MLI ML BFA BF GIN GN "
                   "GAB GA AGO AO MOZ MZ RWA RW SDN SD SOM SO").split()),
    "oceania": set(("AUS AU NZL NZ FJI FJ PNG PG NCL NC SLB SB VUT VU").split()),
}

# Readable fallbacks for tournaments with only canonical country_code.
# Do not display bare ENG/ESP/UKR codes as country labels.
COUNTRY_CODE_NAMES = {
    "ENG": "England", "GBR": "England", "GB": "England", "UK": "England",
    "SCO": "Scotland", "WAL": "Wales", "NIR": "Northern-Ireland",
    "ESP": "Spain", "ES": "Spain", "ITA": "Italy", "IT": "Italy",
    "DEU": "Germany", "GER": "Germany", "DE": "Germany",
    "FRA": "France", "FR": "France", "UKR": "Ukraine", "UA": "Ukraine",
    "PRT": "Portugal", "PT": "Portugal", "NLD": "Netherlands", "NL": "Netherlands",
    "BEL": "Belgium", "BE": "Belgium", "TUR": "Turkey", "TR": "Turkey",
    "GRC": "Greece", "GR": "Greece", "AUT": "Austria", "AT": "Austria",
    "CHE": "Switzerland", "CH": "Switzerland", "POL": "Poland", "PL": "Poland",
    "CZE": "Czech Republic", "CZ": "Czech Republic", "HRV": "Croatia",
    "HR": "Croatia", "SRB": "Serbia", "RS": "Serbia", "DNK": "Denmark",
    "DK": "Denmark", "NOR": "Norway", "NO": "Norway", "SWE": "Sweden",
    "SE": "Sweden", "FIN": "Finland", "FI": "Finland", "ROU": "Romania",
    "RO": "Romania", "BGR": "Bulgaria", "BG": "Bulgaria", "HUN": "Hungary",
    "HU": "Hungary", "SVK": "Slovakia", "SK": "Slovakia", "SVN": "Slovenia",
    "SI": "Slovenia", "IRL": "Ireland", "IE": "Ireland", "ISL": "Iceland",
    "IS": "Iceland", "CYP": "Cyprus", "CY": "Cyprus", "GEO": "Georgia",
    "GE": "Georgia", "KAZ": "Kazakhstan", "KZ": "Kazakhstan",
    "JPN": "Japan", "JP": "Japan", "CHN": "China", "CN": "China",
    "KOR": "South-Korea", "KR": "South-Korea", "IND": "India", "IN": "India",
    "IDN": "Indonesia", "ID": "Indonesia", "THA": "Thailand", "TH": "Thailand",
    "VNM": "Vietnam", "VN": "Vietnam", "AUS": "Australia", "AU": "Australia",
    "NZL": "New-Zealand", "NZ": "New-Zealand", "USA": "USA", "US": "USA",
    "CAN": "Canada", "CA": "Canada", "MEX": "Mexico", "MX": "Mexico",
    "BRA": "Brazil", "BR": "Brazil", "ARG": "Argentina", "AR": "Argentina",
    "CHL": "Chile", "CL": "Chile", "COL": "Colombia", "CO": "Colombia",
    "PER": "Peru", "PE": "Peru", "URY": "Uruguay", "UY": "Uruguay",
    "ECU": "Ecuador", "EC": "Ecuador",
    "EGY": "Egypt", "EG": "Egypt", "MAR": "Morocco", "MA": "Morocco",
    "TUN": "Tunisia", "TN": "Tunisia", "DZA": "Algeria", "DZ": "Algeria",
    "NGA": "Nigeria", "NG": "Nigeria", "GHA": "Ghana", "GH": "Ghana",
    "ZAF": "South-Africa", "ZA": "South-Africa",
    "SAU": "Saudi-Arabia", "SA": "Saudi-Arabia", "QAT": "Qatar",
    "QA": "Qatar", "ARE": "United-Arab-Emirates", "AE": "United-Arab-Emirates",
}

# Only explicit ISO2 identities produce country flags. Unknown or
# international competitions use a neutral icon instead of a guessed flag.
FLAG_CODES = {
    "England": "gb", "Spain": "es", "Italy": "it",
    "Germany": "de", "France": "fr", "Ukraine": "ua",
    "Portugal": "pt", "Netherlands": "nl", "Belgium": "be",
    "Turkey": "tr", "Greece": "gr", "Austria": "at",
    "Switzerland": "ch", "Poland": "pl", "Czech Republic": "cz",
    "Croatia": "hr", "Serbia": "rs", "Denmark": "dk",
    "Norway": "no", "Sweden": "se", "Finland": "fi",
    "Romania": "ro", "Bulgaria": "bg", "Hungary": "hu",
    "Slovakia": "sk", "Slovenia": "si", "Ireland": "ie",
    "Iceland": "is", "Cyprus": "cy", "Georgia": "ge",
    "Kazakhstan": "kz", "Japan": "jp", "China": "cn",
    "South-Korea": "kr", "India": "in", "Indonesia": "id",
    "Thailand": "th", "Vietnam": "vn", "Australia": "au",
    "New-Zealand": "nz", "USA": "us", "Canada": "ca",
    "Mexico": "mx", "Brazil": "br", "Argentina": "ar",
    "Chile": "cl", "Colombia": "co", "Peru": "pe",
    "Uruguay": "uy", "Ecuador": "ec", "Egypt": "eg",
    "Morocco": "ma", "Tunisia": "tn", "Algeria": "dz",
    "Nigeria": "ng", "Ghana": "gh", "South-Africa": "za",
    "Saudi-Arabia": "sa", "Qatar": "qa",
    "United-Arab-Emirates": "ae",
}
# UK home nations are separate football identities, not the Union Jack.
# Bundled 4:3 SVGs from MIT-licensed lipis/flag-icons (license in static flags).
UK_FOOTBALL_FLAG_ASSETS = {
    "scotland": "web/flags/scotland.svg",
    "wales": "web/flags/wales.svg",
    "northern-ireland": "web/flags/northern-ireland.svg",
}
UK_FOOTBALL_CODE_NAMES = {
    "SCO": "scotland", "SCT": "scotland", "GB-SCT": "scotland",
    "WAL": "wales", "WLS": "wales", "GB-WLS": "wales",
    "NIR": "northern-ireland", "GB-NIR": "northern-ireland",
}


def uk_football_flag_asset(*, name="", code=""):
    normalized = normalize_country(name)
    return (
        UK_FOOTBALL_FLAG_ASSETS.get(normalized)
        or UK_FOOTBALL_FLAG_ASSETS.get(
            UK_FOOTBALL_CODE_NAMES.get(str(code or "").strip().upper(), "")
        )
    )


KNOWN_ISO2_FLAGS = frozenset(FLAG_CODES.values())


def catalog_flag_url(*, country_code="", provider_country=""):
    """Return a verified flag URL; never guess a country from an arbitrary code."""
    source = str(provider_country or "").strip()
    code = str(country_code or "").strip().upper()
    if uk_football_flag_asset(name=source, code=code):
        return None  # never mislabel Scotland, Wales or Northern Ireland 🇬🇧
    if normalize_country(source) in {"world", "international", "global", "europe"}:
        source = ""
    source = COUNTRY_CODE_NAMES.get(source.upper(), source)
    if not source:
        source = COUNTRY_CODE_NAMES.get(
            code, LEGACY_ISO3_COUNTRY_NAMES.get(code, EXTRA_NAME_BY_CODE.get(code, ""))
        )
    iso2 = FLAG_CODES.get(source) or EXTRA_FLAG_CODES.get(normalize_country(source))
    if not iso2 and len(code) == 2 and region_by_country(name=source, code=code):
        iso2 = code.lower()
    return country_flag_url(iso2) if iso2 else None


REGION_COUNTRIES = {
    "europe": {"england", "spain", "germany", "italy", "france",
               "ukraine", "portugal", "netherlands", "belgium", "scotland",
               "turkey", "poland", "greece", "austria", "switzerland"},
    "asia": {"japan", "china", "india", "south-korea", "saudi-arabia",
             "qatar", "iran", "united-arab-emirates", "thailand"},
    "americas": {"usa", "united-states", "mexico", "brazil", "argentina",
                 "colombia", "chile", "peru", "canada"},
    "africa": {"egypt", "morocco", "tunisia", "algeria", "nigeria",
               "ghana", "south-africa", "senegal"},
    "oceania": {"australia", "new-zealand"},
}
REGION_ORDER = ("europe", "asia", "americas", "africa", "oceania", "world", "other")
REGION_LABELS = {
    "ru": ("Европа", "Азия", "Америка", "Африка", "Океания", "Мир", "Другие страны"),
    "uk": ("Європа", "Азія", "Америка", "Африка", "Океанія", "Світ", "Інші країни"),
    "en": ("Europe", "Asia", "Americas", "Africa", "Oceania", "World", "Other countries"),
}
INTERNATIONAL_LABELS = {
    "ru": "Международные турниры",
    "uk": "Міжнародні турніри",
    "en": "International tournaments",
}


def _region_for(tournament, raw_country):
    name = str(tournament.name or "").casefold()
    if any(term in name for term in ("uefa", "champions league", "europa league",
                                     "conference league", "nations league")):
        if "afc " in name or "concacaf" in name or "caf " in name:
            pass
        elif "conmebol" not in name:
            return "europe"
    if any(term in name for term in ("afc ", "asian cup", "asia cup")):
        return "asia"
    if any(term in name for term in ("conmebol", "libertadores", "sudamericana",
                                     "concacaf", "copa america")):
        return "americas"
    if any(term in name for term in ("caf ", "africa cup")):
        return "africa"

    code = str(tournament.country_code or "").strip().upper()
    country_regions = ("europe", "asia", "americas", "africa", "oceania")
    for region in country_regions:
        if code in REGION_CODES[region]:
            return region
    source = normalize_country(raw_country)
    for region in country_regions:
        if source in REGION_COUNTRIES.get(region, ()):
            return region
    fallback_name = LEGACY_ISO3_COUNTRY_NAMES.get(code, "")
    region = region_by_country(name=raw_country, code=code) or region_by_country(name=fallback_name)
    if region:
        return region
    # World is for international tournaments, never a bucket for an
    # unknown country's domestic competition.
    if source and source not in ("world", "global", "international"):
        return "other"
    if code:
        return "other"
    # Provider country=World can also be an import placeholder for an
    # unidentified *domestic* competition. Only explicit world events belong
    # in the international bucket; never put Albania/Angola there by default.
    if any(marker in name for marker in (
        "world cup", "club world cup", "intercontinental", "fifa",
        "olympic", "international friendly", "friendlies",
    )):
        return "world"
    return "other"


def _isolated_db():
    # TestCase uses an atomic transaction even with in-memory SQLite.
    return connection.in_atomic_block or str(settings.DATABASES["default"]["NAME"]).startswith("test_")


def _catalog_tournament_ids():
    # Transaction-isolated Django test databases must never reuse an ID
    # index from another test's rolled-back fixtures.
    testing = _isolated_db()
    try:
        ids = None if testing else cache.get(CATALOG_CACHE_KEY)
    except Exception:
        ids = None
    if ids is not None:
        return ids
    now = timezone.now()
    # Active-season window: dayless catalog, bounded and globally cached.
    recent = list(
        Match.objects.filter(
            start_timestamp__gte=now - timedelta(days=120),
            start_timestamp__lt=now + timedelta(days=120),
        ).order_by().values_list("tournament_id", flat=True)
        .distinct()[:CATALOG_MAX_TOURNAMENTS]
    )
    defaults = list(ExternalTournamentId.objects.filter(
        provider="api_football",
        external_id__in=DEFAULT_FAVORITE_API_FOOTBALL_IDS,
    ).values_list("tournament_id", flat=True))
    ids = sorted(set(recent) | set(defaults))
    if not testing:
        try:
            cache.set(CATALOG_CACHE_KEY, ids, timeout=CATALOG_TTL_SECONDS)
        except Exception:
            pass
    return ids


def build_tournament_catalog(*, selected_date=None, selected_tournament=None):
    """Return localized continent / country / tournament accordion rows."""
    ids = list(_catalog_tournament_ids())
    language = (get_language() or "ru").split("-", 1)[0].lower()
    if language not in REGION_LABELS:
        language = "en"
    # Never create a per-date or unbounded per-tournament cache. Only the
    # common active catalogue is shared, separately for each language.
    extra = selected_tournament is not None and selected_tournament.pk not in ids
    cache_key = f"ms:competition:catalog:v1:{language}"
    use_cache = not extra and not _isolated_db()
    if use_cache:
        try:
            cached = cache.get(cache_key)
            if cached is not None:
                return cached
        except Exception:
            pass
    if extra:
        ids.append(selected_tournament.pk)
    if not ids:
        return []
    rows = Tournament.objects.in_bulk(ids)
    provider_ids = dict(ExternalTournamentId.objects.filter(
        tournament_id__in=ids, provider="api_football",
    ).values_list("tournament_id", "external_id"))
    groups = defaultdict(lambda: defaultdict(list))
    for tid, tournament in rows.items():
        raw = (tournament.raw_data or {}).get("api_football") or {}
        api_id = provider_ids.get(tid) or raw.get("id")
        presentation = tournament_presentation(tournament, api_id)
        raw_country = raw.get("country")
        # Recover only explicit, saved country metadata when a provider has
        # replaced its country field with the generic label 'World'.
        if normalize_country(raw_country) in ("", "world", "international"):
            metadata = tournament.raw_data or {}
            league = raw.get("league") or {}
            candidates = (
                raw.get("country_name"), metadata.get("country"),
                metadata.get("country_name"),
                league.get("country") if isinstance(league, dict) else None,
            )
            for candidate in candidates:
                if region_by_country(name=candidate):
                    raw_country = candidate
                    break
        region = _region_for(tournament, raw_country)
        if presentation.is_favorite:
            country = presentation.region_name
        elif raw_country and str(raw_country).casefold() != "world":
            source = str(raw_country).strip()
            source = COUNTRY_CODE_NAMES.get(source.upper(), source)
            country = country_name(source) or source
        elif tournament.country_code and region != "world":
            code = str(tournament.country_code).strip().upper()
            source = COUNTRY_CODE_NAMES.get(
                code, LEGACY_ISO3_COUNTRY_NAMES.get(code, EXTRA_NAME_BY_CODE.get(code, code))
            )
            country = country_name(source) or source
        else:
            country = INTERNATIONAL_LABELS[language]
        flag_source = raw_country
        if not flag_source or normalize_country(flag_source) == "world":
            code = str(tournament.country_code or "").upper()
            flag_source = COUNTRY_CODE_NAMES.get(
                code, LEGACY_ISO3_COUNTRY_NAMES.get(code, EXTRA_NAME_BY_CODE.get(code, ""))
            )
        regional_flag_asset = uk_football_flag_asset(
            name=flag_source, code=tournament.country_code,
        )
        emoji = country_flag_emoji(
            country_name=flag_source,
            country_code=tournament.country_code,
            known_iso2=FLAG_CODES,
        ) if region != "world" and not regional_flag_asset else ""
        groups[region][country].append({
            "flag_asset": (
                "web/flags/globe.svg"
                if country == INTERNATIONAL_LABELS[language]
                else regional_flag_asset
                if regional_flag_asset
                else "web/flags/czechia.svg"
                if normalize_country(flag_source) in {"czechia", "czech-republic"}
                or str(tournament.country_code or "").upper() in {"CZE", "CZ"}
                else "web/flags/england.svg"
                if normalize_country(flag_source) == "england" and region == "europe"
                else ""
            ),
            "flag_emoji": emoji,
            "pinned": presentation.is_favorite,
            "flag": catalog_flag_url(
                country_code=tournament.country_code,
                provider_country=flag_source,
            ) if region not in ("world", "other") and not regional_flag_asset else None,
            "id": tid,
            "name": presentation.tournament_name,
            "url": reverse("web:tournament-detail", args=[tid]),
            "logo": tournament_logo_url(api_id),
        })
    output = []
    for idx, region in enumerate(REGION_ORDER):
        countries = groups.get(region)
        if not countries:
            continue
        country_rows = []
        preferred_countries = {
            country_name(source): position
            for position, source in enumerate(
                ("England", "Spain", "Germany", "Italy", "France", "Ukraine")
            )
        }
        for name, competitions in sorted(
            countries.items(),
            key=lambda row: (preferred_countries.get(row[0], 99), row[0].casefold()),
        ):
            country_rows.append({
                "name": name,
                "flag_asset": next(
                    (item["flag_asset"] for item in competitions if item["flag_asset"]), ""
                ),
                "flag_emoji": next(
                    (item["flag_emoji"] for item in competitions if item["flag_emoji"]), ""
                ),
                "flag": next((item["flag"] for item in competitions if item["flag"]), None),
                "tournaments": sorted(
                    competitions,
                    key=lambda x: (0 if x["pinned"] else 1, x["name"].casefold(), x["id"]),
                ),
            })
        output.append({
            "name": REGION_LABELS[language][idx],
            "key": region,
            "countries": country_rows,
        })
    if use_cache:
        try:
            cache.set(cache_key, output, timeout=CATALOG_TTL_SECONDS)
        except Exception:
            pass
    return output

