"""Conservative optional Wikidata/Wikipedia enrichment for Player Center.

ONLY a manual/controlled management command touches Wikimedia APIs.
The public profile reads PostgreSQL. Never trust a name-only match, reuse a
foreign provider ID, or turn Wikidata club-level totals into season stats.
"""
from __future__ import annotations

import os
import re
import time
import unicodedata
from datetime import date
from urllib.parse import quote

import httpx
from django.utils import timezone

from web.models import WikimediaPlayerEnrichment
from web.services.player_nationality import country_code

WIKIDATA_API = "https://www.wikidata.org/w/api.php"
LANGUAGES = ("ru", "uk", "en")
QID_RE = re.compile(r"Q[1-9][0-9]{0,15}\Z")
# A real public contact URL satisfies Wikimedia's User-Agent policy.
USER_AGENT = "MagicscorePlayerCenter/1.0 (https://magicscore.pro; contact: https://magicscore.pro/)"
MAX_BODY = 2_000_000


class WikimediaUnavailable(Exception):
    """External API is unhealthy or rate-limited; stop the current batch."""


class WikimediaBudgetExhausted(Exception):
    """The explicitly bounded request budget has been reached."""


class WikimediaClient:
    def __init__(self, *, max_requests=80, transport=None):
        self.max_requests = max_requests
        self.count = 0
        user_agent = os.getenv("MAGICSCORE_WIKIMEDIA_USER_AGENT", USER_AGENT)
        self.http = httpx.Client(
            timeout=httpx.Timeout(6.0),
            follow_redirects=False, transport=transport,
            headers={
                "User-Agent": user_agent,
                "Accept": "application/json",
                "Accept-Encoding": "gzip, deflate",
            },
        )

    def __enter__(self):
        return self

    def __exit__(self, *_):
        self.http.close()

    def get(self, url, params=None, *, missing_ok=False):
        """Bounded maxlag retry, respecting Retry-After and HTTP quota.

        Wikimedia may return HTTP 200 with {"error": {"code": "maxlag"}}
        when Wikidata Query Service is lagging. Never retry rate limits,
        server errors or non-maxlag API errors. At most 3 attempts total.
        """
        for attempt in range(3):
            if self.count >= self.max_requests:
                raise WikimediaBudgetExhausted()
            self.count += 1
            try:
                with self.http.stream("GET", url, params=params) as response:
                    retry_header = response.headers.get("Retry-After", "")
                    if response.status_code == 404 and missing_ok:
                        return None
                    if response.status_code in (429, 500, 502, 503, 504):
                        raise WikimediaUnavailable(
                            f"Wikimedia HTTP {response.status_code}; "
                            f"Retry-After={retry_header or 'unspecified'}"
                        )
                    response.raise_for_status()
                    data = bytearray()
                    for chunk in response.iter_bytes():
                        data.extend(chunk)
                        if len(data) > MAX_BODY:
                            raise WikimediaUnavailable("Wikimedia response too large")
                    import json
                    result = json.loads(data)
            except WikimediaUnavailable:
                raise
            except (httpx.HTTPError, ValueError, UnicodeDecodeError) as exc:
                raise WikimediaUnavailable(type(exc).__name__) from exc
            if not isinstance(result, dict):
                raise WikimediaUnavailable("Invalid Wikimedia JSON")

            error = result.get("error")
            if not error:
                return result
            code = str(error.get("code") or "unknown")[:60] if isinstance(error, dict) else "unknown"
            info = str(error.get("info") or "")[:180] if isinstance(error, dict) else ""
            if code != "maxlag":
                raise WikimediaUnavailable(f"Wikimedia API {code}: {info}")

            # The official backoff can exceed our safe single-run latency
            # ceiling. Stop rather than sleep less than Retry-After.
            try:
                advised_delay = float(retry_header) if retry_header else 5.0
            except ValueError:
                advised_delay = 5.0
            delay = max(5.0 * (attempt + 1), advised_delay)
            if attempt >= 2 or delay > 30.0 or self.count >= self.max_requests:
                raise WikimediaUnavailable(
                    f"Wikimedia API maxlag: {info}; "
                    f"Retry-After={retry_header or 'unspecified'}; "
                    f"attempts={attempt + 1}"
                )
            time.sleep(delay)
        raise WikimediaUnavailable("Wikimedia maxlag retry exhausted")

    def search(self, name):
        return self.get(WIKIDATA_API, {
            "action": "wbsearchentities", "format": "json",
            "search": name, "language": "en",
            "type": "item", "limit": 6, "maxlag": 5,
        }).get("search", [])

    def entities(self, ids, *, props="labels|aliases|claims|sitelinks"):
        if not ids:
            return {}
        result = {}
        # Anonymous wbgetentities calls must not exceed 50 items/request.
        for offset in range(0, len(ids), 50):
            page = self.get(WIKIDATA_API, {
                "action": "wbgetentities", "format": "json",
                "ids": "|".join(ids[offset:offset + 50]), "props": props,
                "languages": "en|ru|uk", "maxlag": 5,
            })
            result.update(page.get("entities") or {})
        return result

    def summary(self, lang, title):
        if lang not in LANGUAGES or not isinstance(title, str):
            return None
        # MediaWiki Action API TextExtracts: no deprecated RESTBase
        # dependency, single bounded request and native language selection.
        page = self.get(f"https://{lang}.wikipedia.org/w/api.php", {
            "action": "query", "prop": "extracts", "titles": title,
            "exintro": "1", "explaintext": "1", "exchars": 650,
            "redirects": "1", "format": "json", "maxlag": 5,
        })
        if not page:
            return None
        pages = (page.get("query") or {}).get("pages") or {}
        if not isinstance(pages, dict):
            return None
        for value in pages.values():
            if (isinstance(value, dict) and value.get("pageid")
                    and isinstance(value.get("extract"), str)):
                return {"type": "standard", "extract": value["extract"]}
        return None


def _normalized(value):
    if not isinstance(value, str):
        return ""
    # Use exact normalized spellings (including canonical aliases), NOT
    # transliteration, token overlap, or fuzzy name matching.
    return " ".join(unicodedata.normalize("NFKC", value).casefold().split())


def _claims(entity, prop):
    for claim in (entity.get("claims") or {}).get(prop) or []:
        if isinstance(claim, dict) and claim.get("rank") != "deprecated":
            yield claim


def _claim_value(claim):
    value = ((claim.get("mainsnak") or {}).get("datavalue") or {}).get("value")
    return value


def _item_ids(entity, prop):
    found = []
    for claim in _claims(entity, prop):
        value = _claim_value(claim)
        qid = value.get("id") if isinstance(value, dict) else None
        if isinstance(qid, str) and QID_RE.fullmatch(qid):
            found.append(qid)
    return found


def _precise_date(value):
    if not isinstance(value, dict) or value.get("precision", 0) < 11:
        return ""
    stamp = str(value.get("time") or "")
    try:
        # +1990-01-30T00:00:00Z -> 1990-01-30
        candidate = stamp.lstrip("+")[:10]
        date.fromisoformat(candidate)
        return candidate
    except ValueError:
        return ""


def _birthdays(entity):
    return {value for value in (
        _precise_date(_claim_value(claim))
        for claim in _claims(entity, "P569")
    ) if value}


def _labels(entity):
    result = set()
    for value in (entity.get("labels") or {}).values():
        if isinstance(value, dict):
            result.add(_normalized(value.get("value")))
    for entries in (entity.get("aliases") or {}).values():
        for value in entries if isinstance(entries, list) else []:
            if isinstance(value, dict):
                result.add(_normalized(value.get("value")))
    return result


def _label(entity, lang):
    labels = entity.get("labels") or {}
    for language in (lang, "en", "uk", "ru"):
        value = labels.get(language)
        if isinstance(value, dict) and value.get("value"):
            return str(value["value"])[:180]
    return ""


def _qualifier(claim, prop):
    entries = (claim.get("qualifiers") or {}).get(prop) or []
    values = [
        ((entry.get("datavalue") or {}).get("value"))
        for entry in entries if isinstance(entry, dict)
    ]
    return values[0] if values else None


def _year(value):
    if not isinstance(value, dict):
        return None
    stamp = str(value.get("time") or "")
    try:
        year = int(stamp.lstrip("+")[:4])
        return year if 1850 <= year <= 2100 else None
    except ValueError:
        return None


def _nonnegative(value):
    try:
        # Wikidata quantities: {'amount': '+25', 'unit': '1'}.
        amount = value.get("amount") if isinstance(value, dict) else None
        if not isinstance(amount, str) or not re.fullmatch(r"\+?[0-9]+", amount):
            return None
        n = int(amount.lstrip("+"))
        return n if n <= 2000 else None
    except ValueError:
        return None


def _candidate_supported(entity, *, names, birthday):
    return (
        bool({_normalized(name) for name in names} & _labels(entity))
        and birthday in _birthdays(entity)
        and "Q5" in _item_ids(entity, "P31")
        and ("Q937857" in _item_ids(entity, "P106")
             or bool(_item_ids(entity, "P54")))
    )


def _nationality_or_club_evidence(entity, ref, related):
    """Independent corroboration: nationality or past/current team.

    A matching name and birth date alone are NOT enough for publication.
    """
    # Public Player Center returns {"player": {...}, "statistics": [...]};
    # the test/research path may contain the same source fields directly.
    # Always take nationality from the verified player, never infer it from
    # the club/country of a fixture or the Wikidata candidate itself.
    source_player = ref.get("player") if isinstance(ref.get("player"), dict) else ref
    nationality = country_code(source_player.get("nationality"))
    nationals = _item_ids(entity, "P27")
    country_matches = set()
    for qid in nationals:
        item = related.get(qid) or {}
        for info in (item.get("labels") or {}).values():
            if isinstance(info, dict):
                resolved = country_code(info.get("value"))
                if resolved:
                    country_matches.add(resolved)

    if nationality and nationals and country_matches:
        if nationality not in country_matches:
            return False
        return True

    club_names = {
        _normalized(row.get("team"))
        for row in ref.get("statistics") or []
        if isinstance(row, dict) and row.get("team")
    }
    for qid in _item_ids(entity, "P54"):
        if club_names & _labels(related.get(qid) or {}):
            return True
    return False


def _metric_fact(entity, prop, *, minimum, maximum, units):
    """Conservative Wikidata physical measure; ignore unknown unit systems."""
    from decimal import Decimal, InvalidOperation
    for claim in _claims(entity, prop):
        value = _claim_value(claim)
        if not isinstance(value, dict):
            continue
        unit = str(value.get("unit") or "").rsplit("/", 1)[-1]
        scale = units.get(unit)
        if scale is None:
            continue
        try:
            amount = Decimal(str(value.get("amount"))) * Decimal(str(scale))
            if Decimal(str(minimum)) <= amount <= Decimal(str(maximum)):
                return int(amount.to_integral_value())
        except (InvalidOperation, ValueError):
            continue
    return None


def _facts(entity, related):
    birthplace_ids = _item_ids(entity, "P19")
    country_ids = _item_ids(entity, "P27")
    return {
        "birth_places": {
            lang: _label(related.get(birthplace_ids[0]) or {}, lang)
            for lang in LANGUAGES
        } if birthplace_ids else {},
        "citizenships": {
            lang: _label(related.get(country_ids[0]) or {}, lang)
            for lang in LANGUAGES
        } if country_ids else {},
        "height_cm": _metric_fact(
            entity, "P2048", minimum=130, maximum=225,
            units={"Q11573": 100, "Q174728": 1},
        ),
        "weight_kg": _metric_fact(
            entity, "P2067", minimum=40, maximum=200,
            units={"Q11570": 1, "Q41803": "0.001"},
        ),
    }


def _career(entity, related):
    rows = []
    for claim in _claims(entity, "P54"):
        value = _claim_value(claim)
        qid = value.get("id") if isinstance(value, dict) else None
        if not qid or qid not in related:
            continue
        item = related[qid]
        names = {lang: _label(item, lang) for lang in LANGUAGES}
        if not names["en"]:
            continue
        rows.append({
            "qid": qid, "names": names,
            "from": _year(_qualifier(claim, "P580")),
            "to": _year(_qualifier(claim, "P582")),
            "matches": _nonnegative(_qualifier(claim, "P1350")),
            "goals": _nonnegative(_qualifier(claim, "P1351")),
        })
    return sorted(rows, key=lambda row: (row["from"] or 0, row["to"] or 9999), reverse=True)[:75]


def _wiki_biographies(entity, client):
    out = {}
    links = entity.get("sitelinks") or {}
    for lang in LANGUAGES:
        title = (links.get(lang + "wiki") or {}).get("title")
        if not isinstance(title, str) or not title.strip():
            continue
        summary = client.summary(lang, title)
        if not isinstance(summary, dict):
            continue
        if summary.get("type") == "disambiguation":
            continue
        excerpt = summary.get("extract")
        if not isinstance(excerpt, str) or not excerpt.strip():
            continue
        # HTML escaping is handled by Django. Preserve original wording,
        # and explicitly attribute the article to Wikipedia/CC BY-SA.
        out[lang] = {
            "text": excerpt.strip()[:550],
            "url": f"https://{lang}.wikipedia.org/wiki/{quote(title.replace(' ', '_'), safe='')}",
            "license": "CC BY-SA",
        }
    return out


def resolve_enrichment(native_id, *, client, player_profile):
    """Search exact names, verify DOB + independent nationality/club clue."""
    player = player_profile["player"]
    name = player["name"]
    birthday = player.get("birth_date") or ""
    if not name or not birthday:
        return None

    # An API-Football short display name can differ from explicit
    # firstname+lastname. Both are native supplied values, not fuzzy guesses.
    names = [name]
    first, last = player.get("firstname"), player.get("lastname")
    if isinstance(first, str) and first.strip() and isinstance(last, str) and last.strip():
        full_name = f"{first.strip()} {last.strip()}"
        if _normalized(full_name) != _normalized(name):
            names.append(full_name)
    seen = set()
    ids = []
    for source_name in names:
        for item in client.search(source_name):
            qid = item.get("id") if isinstance(item, dict) else None
            if isinstance(qid, str) and QID_RE.fullmatch(qid) and qid not in seen:
                ids.append(qid)
                seen.add(qid)
            if len(ids) >= 8:
                break
        if len(ids) >= 8:
            break
    if not ids:
        return None
    entities = client.entities(ids)
    candidates = [
        (qid, entities[qid])
        for qid in ids if isinstance(entities.get(qid), dict)
        and _candidate_supported(entities[qid], names=names, birthday=birthday)
    ]
    if not candidates:
        return None
    related_ids = set()
    for _, item in candidates:
        related_ids.update(_item_ids(item, "P27"))
        related_ids.update(_item_ids(item, "P54"))
        related_ids.update(_item_ids(item, "P19"))
    # Keep label resolution bounded even for legendary long-career players.
    related = client.entities(sorted(related_ids)[:150], props="labels|aliases") if related_ids else {}
    verified = [
        (qid, entity) for qid, entity in candidates
        if _nationality_or_club_evidence(entity, player_profile, related)
    ]
    if len(verified) != 1:
        return None  # Ambiguous or insufficient identity -> never publish.
    qid, entity = verified[0]
    return {
        "qid": qid,
        "wikidata_url": f"https://www.wikidata.org/wiki/{qid}",
        "career": _career(entity, related),
        "facts": _facts(entity, related),
        "biography": _wiki_biographies(entity, client),
    }


def cached_enrichment(native_id, *, language="ru"):
    """Page-only database read. Zero outbound HTTP and no per-view writes."""
    row = WikimediaPlayerEnrichment.objects.filter(
        api_player_id=native_id, state="verified",
    ).first()
    if not row or row.data.get("qid") != row.wikidata_qid:
        return None
    data = row.data
    if not isinstance(data.get("career"), list):
        return None
    lang = language if language in LANGUAGES else "ru"
    biographies = data.get("biography") or {}
    # Never silently show EN Wikipedia text under a RU/UK language tag.
    bio = biographies.get(lang)
    return {
        "qid": row.wikidata_qid,
        "wikidata_url": f"https://www.wikidata.org/wiki/{row.wikidata_qid}",
        "career": [{
            **entry, "name": (entry.get("names") or {}).get(lang)
            or (entry.get("names") or {}).get("en", ""),
        } for entry in data["career"] if isinstance(entry, dict)],
        "facts": {
            "birth_place": ((data.get("facts") or {}).get("birth_places") or {}).get(lang, ""),
            "citizenship": ((data.get("facts") or {}).get("citizenships") or {}).get(lang, ""),
            "height_cm": (data.get("facts") or {}).get("height_cm"),
            "weight_kg": (data.get("facts") or {}).get("weight_kg"),
        },
        "biography": bio if isinstance(bio, dict) else None,
    }


def enrich_one(native_id, *, client, profile):
    result = resolve_enrichment(native_id, client=client, player_profile=profile)
    state = "verified" if result else "unmatched"
    WikimediaPlayerEnrichment.objects.update_or_create(
        api_player_id=native_id, defaults={
            "wikidata_qid": result["qid"] if result else "",
            "state": state, "data": result or {},
            "checked_at": timezone.now(),
        },
    )
    return state
