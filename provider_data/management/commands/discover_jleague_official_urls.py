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
    query = urlencode(
        [
            ("category[]", league),
            ("year", str(year)),
            ("month[]", str(month)),
            ("section", ""),
        ]
    )

    return (
        "https://www.jleague.jp/"
        "match/search/?"
        + query
    )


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

                routes = extract_routes(
                    html,
                    league,
                    year,
                )

                print(
                    f"[{index:02}/{len(months):02}] "
                    f"{year}-{month:02} "
                    f"http={status} "
                    f"routes={len(routes)}"
                )

                print(
                    "    final:",
                    final_url,
                )

                for route in routes:
                    external_id = (
                        f"{league}:"
                        f"{year}:"
                        f"{route}"
                    )

                    discovered[
                        external_id
                    ] = {
                        "external_match_id": (
                            external_id
                        ),
                        "league": league,
                        "year": year,
                        "month": month,
                        "route_id": route,
                        "match_url": (
                            "https://www.jleague.jp/"
                            f"en/match/{league}/"
                            f"{year}/{route}/"
                            "summary/"
                        ),
                        "discovered_from": url,
                    }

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
