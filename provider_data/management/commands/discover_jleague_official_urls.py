from __future__ import annotations

import json
import re
import time
from html.parser import HTMLParser
from pathlib import Path
from urllib.parse import urlencode, urlparse
from urllib.request import Request, urlopen

from django.core.management.base import BaseCommand

from football.models import Match
from provider_data.raw_storage import raw_root


import unicodedata

from urllib.parse import parse_qs


class SFMS01ResultParser(HTMLParser):
    """Parse official results rows; score links own the native match card ID."""

    def __init__(self):
        super().__init__()
        self.rows = []
        self.cells = []
        self.links = []
        self.depth = 0
        self.in_cell = False

    def handle_starttag(self, tag, attrs):
        attrs = dict(attrs)
        if tag == "tr":
            self.depth += 1
            if self.depth == 1:
                self.cells, self.links = [], []
        elif self.depth and tag in ("td", "th"):
            self.in_cell = True
            self.cells.append("")
        elif self.depth and tag == "a":
            href = attrs.get("href") or ""
            # Official native match identity comes from the scoreboard link,
            # never from guessed sequential match_card_id values.
            parsed = urlparse(href)
            if "/SFMS02" in parsed.path.upper() or "sfms02" in parsed.path.lower():
                vals = parse_qs(parsed.query).get("match_card_id", [])
                if len(vals) == 1 and vals[0].isdigit():
                    self.links.append(vals[0])

    def handle_endtag(self, tag):
        if tag in ("td", "th"):
            self.in_cell = False
        elif tag == "tr" and self.depth:
            self.depth -= 1
            if self.depth == 0:
                self.rows.append((list(self.cells), list(self.links)))

    def handle_data(self, data):
        if self.depth and self.in_cell and self.cells:
            self.cells[-1] += data


def extract_sfms01_cards(html, league, year, month):
    parser = SFMS01ResultParser()
    parser.feed(html)
    expected = "J2" if league == "j2" else "J3"
    out = {}
    for cells, links in parser.rows:
        if len(links) != 1:
            continue
        normalized = [unicodedata.normalize("NFKC", x).upper() for x in cells]
        if not any(re.search(r"(?<![A-Z0-9])" + expected + r"(?![0-9])", x)
                   for x in normalized):
            continue
        summary = " ".join(x.strip() for x in normalized if x.strip())
        # Capture only completed games; the official card might not have
        # post-match statistics yet on a scheduled game.
        if not re.search(r"\b\d+\s*[-–]\s*\d+\b", summary):
            continue
        event_id = links[0]
        out[event_id] = {
            "external_match_id": f"data:match_card:{event_id}",
            "league": league, "year": year, "month": month,
            "match_card_id": event_id,
            "match_url": ("https://data.j-league.or.jp/SFMS02/"
                          f"?match_card_id={event_id}"),
            "discovered_from": "official_sfms01",
            "source_summary": summary[:900],
        }
    return list(out.values())


TOURNAMENT_IDS = {
    "j2": 96,
    "j3": 87,
}

USER_AGENT = (
    "Mozilla/5.0 (X11; Linux x86_64) "
    "AppleWebKit/537.36 "
    "Chrome/140 Safari/537.36"
)


class LinkParser(HTMLParser):
    def __init__(self):
        super().__init__()
        self.hrefs = []

    def handle_starttag(self, tag, attrs):
        if tag.lower() != "a":
            return

        href = dict(attrs).get("href")

        if href:
            self.hrefs.append(href)


def fetch_text(url, timeout=30):
    req = Request(
        url,
        headers={
            "User-Agent": USER_AGENT,
            "Accept": (
                "text/html,application/xhtml+xml,"
                "application/xml;q=0.9,*/*;q=0.8"
            ),
            "Accept-Language": "ja,en;q=0.8",
            "Accept-Encoding": "identity",
        },
    )

    with urlopen(req, timeout=timeout) as response:
        raw = response.read()
        final_url = response.geturl()
        status = int(
            getattr(response, "status", 200)
        )

        charset = (
            response.headers.get_content_charset()
            or "utf-8"
        )

    return (
        raw.decode(charset, errors="replace"),
        final_url,
        status,
    )


def build_search_url(league, year, month):
    # The legacy /match/search/ now redirects to /j1/match/ and silently
    # returns zero J2/J3 match links. Use the verified official DATA site.
    query = urlencode([
        ("competition_years", str(year)),
        ("section_months", str(month)),
    ])
    return "https://data.j-league.or.jp/SFMS01/search?" + query


def extract_routes(html, league, year):
    parser = LinkParser()
    parser.feed(html)

    route_re = re.compile(
        rf"^/match/"
        rf"{re.escape(league)}/"
        rf"{year}/"
        rf"(?P<route>\d+)/"
        rf"(?:(?:live|summary|lineup|stats)/?)?$",
        re.I,
    )

    routes = set()

    for href in parser.hrefs:
        href = href.replace("\\/", "/")
        path = urlparse(href).path

        match = route_re.match(path)

        if match:
            routes.add(
                match.group("route")
            )

    # Fallback for serialized Next.js strings.
    fallback = re.compile(
        rf"/match/"
        rf"{re.escape(league)}/"
        rf"{year}/"
        rf"(?P<route>\d+)/"
        rf"(?:live|summary|lineup|stats)?/?",
        re.I,
    )

    for match in fallback.finditer(html):
        routes.add(
            match.group("route")
        )

    return sorted(routes)


class Command(BaseCommand):
    help = (
        "Discover historical official J.League "
        "match URLs using monthly archive search."
    )

    def add_arguments(self, parser):
        parser.add_argument(
            "--league",
            choices=("j2", "j3"),
            required=True,
        )

        parser.add_argument(
            "--year",
            type=int,
            required=True,
        )

        parser.add_argument(
            "--month",
            type=int,
            choices=range(1, 13),
        )

        parser.add_argument(
            "--max-months",
            type=int,
            default=1,
            help=(
                "Safety default=1. "
                "Use 0 for all canonical months."
            ),
        )

        parser.add_argument(
            "--sleep",
            type=float,
            default=1.0,
        )

        parser.add_argument(
            "--timeout",
            type=int,
            default=30,
        )

    def handle(self, *args, **opts):
        league = opts["league"]
        year = opts["year"]

        tournament_id = (
            TOURNAMENT_IDS[league]
        )

        canonical = list(
            Match.objects
            .filter(
                tournament_id=tournament_id,
                start_timestamp__year=year,
            )
            .values_list(
                "start_timestamp",
                flat=True,
            )
            .order_by(
                "start_timestamp"
            )
        )

        canonical_months = sorted(
            {
                dt.month
                for dt in canonical
            }
        )

        if opts["month"]:
            months = [
                opts["month"]
            ]
        else:
            months = canonical_months

        if opts["max_months"] > 0:
            months = months[
                :opts["max_months"]
            ]

        out_dir = (
            raw_root()
            / "jleague_official"
            / "manifests"
        )

        out_dir.mkdir(
            parents=True,
            exist_ok=True,
        )

        out_path = (
            out_dir
            / f"{league}-{year}-discovery.jsonl"
        )

        # Preserve prior discoveries when extending
        # one month at a time.
        discovered = {}

        if out_path.exists():
            for line in out_path.read_text(
                encoding="utf-8"
            ).splitlines():
                if not line.strip():
                    continue

                row = json.loads(line)

                discovered[
                    row["external_match_id"]
                ] = row

        requests = 0
        errors = 0

        print("=" * 100)
        print(
            "J.LEAGUE OFFICIAL MONTHLY DISCOVERY"
        )
        print("=" * 100)

        print("league:", league)
        print("year:", year)
        print(
            "canonical matches:",
            len(canonical),
        )
        print(
            "canonical months:",
            canonical_months,
        )
        print(
            "requested months:",
            months,
        )
        print("output:", out_path)
        print()

        for index, month in enumerate(
            months,
            start=1,
        ):
            url = build_search_url(
                league,
                year,
                month,
            )

            try:
                html, final_url, status = (
                    fetch_text(
                        url,
                        timeout=opts["timeout"],
                    )
                )

                requests += 1

                cards = extract_sfms01_cards(html, league, year, month)
                if "data.j-league.or.jp/SFMS01/" not in final_url:
                    raise ValueError("SFMS01 request redirected away from official results")

                print(
                    f"[{index:02}/{len(months):02}] "
                    f"{year}-{month:02} http={status} cards={len(cards)}"
                )
                print("    final:", final_url)

                for row in cards:
                    row["discovered_from"] = url
                    discovered[row["external_match_id"]] = row

            except Exception as exc:
                errors += 1

                print(
                    "ERROR",
                    f"{year}-{month:02}",
                    repr(exc),
                )

            if (
                index < len(months)
                and opts["sleep"] > 0
            ):
                time.sleep(
                    opts["sleep"]
                )

        with out_path.open(
            "w",
            encoding="utf-8",
        ) as fh:
            for external_id in sorted(
                discovered
            ):
                fh.write(
                    json.dumps(
                        discovered[
                            external_id
                        ],
                        ensure_ascii=False,
                        sort_keys=True,
                    )
                    + "\n"
                )

        print()
        print("=" * 100)
        print("SUMMARY")
        print("=" * 100)
        print("requests:", requests)
        print("errors:", errors)
        print(
            "unique match URLs:",
            len(discovered),
        )
        print("manifest:", out_path)
