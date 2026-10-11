from __future__ import annotations

import hashlib
import json
import re
from dataclasses import dataclass
from urllib.parse import urlparse
from urllib.request import Request, urlopen


COLLECTOR_VERSION = "jleague_official_v1"
SCHEMA_VERSION = "1"

USER_AGENT = (
    "Mozilla/5.0 (compatible; MagicscoreResearch/1.0; "
    "+https://magicscore.pro)"
)

PUSH_RE = re.compile(
    r"self\.__next_f\.push\((\[.*?\])\)</script>",
    re.S,
)

ROUTE_RE = re.compile(
    r"/match/"
    r"(?P<tournament>[^/]+)/"
    r"(?P<year>\d{4})/"
    r"(?P<route_id>\d+)/?"
)

EVENT_TYPE_RE = re.compile(
    r'"eventType":"([^"]+)"'
)

PLAYER_ID_RE = re.compile(
    r'"playerId":"?(\d+)"?'
)

FORMATION_RE = re.compile(
    r'"formation":"([0-9]+(?:-[0-9]+){1,4})"'
)


@dataclass(frozen=True)
class FetchResult:
    url: str
    status: int
    headers: dict
    raw: bytes
    html: str
    flight: str
    sha256: str
    external_match_id: str
    tournament_code: str
    season_year: int | None
    route_id: str


def _safe_headers(headers) -> dict:
    blocked = {
        "set-cookie",
        "cookie",
        "authorization",
        "proxy-authorization",
    }

    out = {}

    for key, value in headers.items():
        if key.lower() in blocked:
            continue

        out[key.lower()] = value

    return out


def extract_flight(html: str) -> str:
    parts = []

    for match in PUSH_RE.finditer(html):
        try:
            obj = json.loads(match.group(1))
        except Exception:
            continue

        if (
            isinstance(obj, list)
            and len(obj) >= 2
            and isinstance(obj[1], str)
        ):
            parts.append(obj[1])

    return "\n".join(parts)


def route_identity(url: str):
    path = urlparse(url).path

    match = ROUTE_RE.search(path)

    if not match:
        raise ValueError(
            f"Unsupported J.League match URL: {url}"
        )

    tournament = match.group("tournament").lower()
    year = int(match.group("year"))
    route_id = match.group("route_id")

    external_match_id = (
        f"{tournament}:{year}:{route_id}"
    )

    return (
        external_match_id,
        tournament,
        year,
        route_id,
    )


def fetch_match_page(
    url: str,
    timeout: int = 30,
) -> FetchResult:
    external_match_id, tournament, year, route_id = (
        route_identity(url)
    )

    req = Request(
        url,
        headers={
            "User-Agent": USER_AGENT,
            "Accept": (
                "text/html,application/xhtml+xml,"
                "application/xml;q=0.9,*/*;q=0.8"
            ),
            "Accept-Language": "en,ja;q=0.8",
            "Cache-Control": "no-cache",
        },
    )

    with urlopen(
        req,
        timeout=timeout,
    ) as response:
        raw = response.read()

        status = int(
            getattr(
                response,
                "status",
                200,
            )
        )

        headers = _safe_headers(
            response.headers
        )

        charset = (
            response.headers.get_content_charset()
            or "utf-8"
        )

    html = raw.decode(
        charset,
        errors="replace",
    )

    flight = extract_flight(html)

    return FetchResult(
        url=url,
        status=status,
        headers=headers,
        raw=raw,
        html=html,
        flight=flight,
        sha256=hashlib.sha256(raw).hexdigest(),
        external_match_id=external_match_id,
        tournament_code=tournament,
        season_year=year,
        route_id=route_id,
    )


def event_types(flight: str) -> list[str]:
    return sorted(
        set(
            EVENT_TYPE_RE.findall(
                flight
            )
        )
    )


def player_ids(flight: str) -> list[str]:
    return sorted(
        set(
            PLAYER_ID_RE.findall(
                flight
            )
        ),
        key=lambda value: int(value),
    )


def formations(flight: str) -> list[str]:
    return sorted(
        set(
            FORMATION_RE.findall(
                flight
            )
        )
    )


def _extract_player_names(
    flight: str,
) -> dict[str, str]:
    """
    Best-effort only.

    J.League uses several object layouts:
      playerName ... playerId
      name ... eventType ... playerId

    Native player_id remains authoritative.
    """
    result = {}

    # Season/ranking/lineup-like objects.
    pattern_after = re.compile(
        r'"playerId":"?(\d+)"?'
        r'.{0,700}?'
        r'"playerName":"([^"]+)"',
        re.S,
    )

    for pid, name in pattern_after.findall(flight):
        if name.strip():
            result.setdefault(
                pid,
                name.strip(),
            )

    # Event objects normally place name before
    # legacyPlayerPhotoLookup.playerId.
    pattern_before = re.compile(
        r'"name":"([^"]+)"'
        r'.{0,700}?'
        r'"playerId":"?(\d+)"?',
        re.S,
    )

    for name, pid in pattern_before.findall(flight):
        if name.strip():
            result.setdefault(
                pid,
                name.strip(),
            )

    return result


def capability_probe(
    result: FetchResult,
) -> dict:
    flight = result.flight

    pids = player_ids(flight)
    names = _extract_player_names(
        flight
    )
    event_values = event_types(
        flight
    )
    formation_values = formations(
        flight
    )

    # These signals are intentionally conservative.
    lineup_signals = {
        "player_ids": len(pids),
        "formations": formation_values,
        "starting_tokens": (
            flight.lower().count(
                "starting"
            )
        ),
        "lineup_tokens": (
            flight.lower().count(
                "lineup"
            )
        ),
    }

    stat_tokens = {
        key: flight.count(key)
        for key in (
            '"shoot"',
            '"shoot_on_target"',
            '"ball_rate"',
            '"pass_count"',
            '"through_pass_count"',
            '"distance"',
            '"sprint"',
            '"ck"',
            '"offside"',
            '"foul"',
            '"tackle_count"',
            '"save_count"',
        )
    }

    return {
        "flight_chars": len(flight),
        "next_f_pushes": (
            result.html.count(
                "self.__next_f.push"
            )
        ),
        "player_ids": pids,
        "player_names": names,
        "event_types": event_values,
        "event_occurrences": len(
            EVENT_TYPE_RE.findall(
                flight
            )
        ),
        "formations": formation_values,
        "lineup_signals": lineup_signals,
        "stat_tokens": stat_tokens,
    }


def raw_payload(
    result: FetchResult,
    probe: dict,
) -> dict:
    """
    Raw-by-policy snapshot.

    Keep original HTML as received plus extracted
    React Flight stream. Later we can move HTML to
    object storage and retain payload_ref instead.
    """
    return {
        "transport": "official_web_nextjs",
        "url": result.url,
        "external_match_id": (
            result.external_match_id
        ),
        "tournament_code": (
            result.tournament_code
        ),
        "season_year": (
            result.season_year
        ),
        "route_id": result.route_id,
        "html": result.html,
        "flight": result.flight,
        "probe": probe,
    }


# =============================================================================
# MATCH IDENTITY
# =============================================================================

from datetime import datetime
from html import unescape
from html.parser import HTMLParser
from zoneinfo import ZoneInfo
import unicodedata


class _TextExtractor(HTMLParser):
    def __init__(self):
        super().__init__()
        self.parts = []

    def handle_data(self, data):
        value = data.strip()

        if value:
            self.parts.append(value)


def html_text(html: str) -> str:
    parser = _TextExtractor()
    parser.feed(html)

    return unescape(
        "\n".join(parser.parts)
    )


def normalize_team_name(value: str) -> str:
    value = unicodedata.normalize(
        "NFKD",
        value or "",
    )

    value = "".join(
        ch
        for ch in value
        if not unicodedata.combining(ch)
    )

    value = value.casefold()

    replacements = (
        "football club",
        "f.c.",
        "f.c",
        "fc",
        "club",
    )

    for token in replacements:
        value = value.replace(
            token,
            " ",
        )

    return "".join(
        ch
        for ch in value
        if ch.isalnum()
    )


def extract_match_identity(
    result: FetchResult,
) -> dict:
    flight = result.flight
    text = html_text(
        result.html
    )

    # -------------------------------------------------------------
    # TEAM NAMES
    # -------------------------------------------------------------

    home = ""
    away = ""

    patterns = (
        re.compile(
            r'"homeTeamName":"([^"]+)".{0,1000}?'
            r'"awayTeamName":"([^"]+)"',
            re.S,
        ),
        re.compile(
            r'"homeTeamName":"([^"]+)".{0,2000}?'
            r'"awayTeamName":"([^"]+)"',
            re.S,
        ),
    )

    for pattern in patterns:
        match = pattern.search(
            flight
        )

        if match:
            home = match.group(1).strip()
            away = match.group(2).strip()
            break

    # -------------------------------------------------------------
    # KICKOFF
    #
    # Official EN page format:
    # Sat, 22 Aug 2026, 18:00 (JST) KO
    # -------------------------------------------------------------

    kickoff = None

    kickoff_match = re.search(
        r'(?:Mon|Tue|Wed|Thu|Fri|Sat|Sun),\s*'
        r'(\d{1,2}\s+'
        r'[A-Z][a-z]{2}\s+'
        r'\d{4}),\s*'
        r'(\d{2}:\d{2})\s*'
        r'\(JST\)\s*KO',
        text,
    )

    if kickoff_match:
        naive = datetime.strptime(
            (
                kickoff_match.group(1)
                + " "
                + kickoff_match.group(2)
            ),
            "%d %b %Y %H:%M",
        )

        kickoff = naive.replace(
            tzinfo=ZoneInfo(
                "Asia/Tokyo"
            )
        )

    # -------------------------------------------------------------
    # SCORE
    # Prefer Flight keys when available.
    # -------------------------------------------------------------

    home_score = None
    away_score = None

    score_patterns = (
        re.compile(
            r'"homeScore":(\d+).{0,500}?'
            r'"awayScore":(\d+)',
            re.S,
        ),
        re.compile(
            r'"homeTeamScore":(\d+).{0,500}?'
            r'"awayTeamScore":(\d+)',
            re.S,
        ),
    )

    for pattern in score_patterns:
        match = pattern.search(
            flight
        )

        if match:
            home_score = int(
                match.group(1)
            )
            away_score = int(
                match.group(2)
            )
            break

    return {
        "external_match_id": (
            result.external_match_id
        ),
        "tournament_code": (
            result.tournament_code
        ),
        "season_year": (
            result.season_year
        ),
        "route_id": (
            result.route_id
        ),
        "home_name": home,
        "away_name": away,
        "home_name_normalized": (
            normalize_team_name(home)
        ),
        "away_name_normalized": (
            normalize_team_name(away)
        ),
        "kickoff": kickoff,
        "home_score": home_score,
        "away_score": away_score,
    }
