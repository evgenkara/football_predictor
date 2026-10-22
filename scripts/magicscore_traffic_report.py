#!/usr/bin/env python3
"""Read-only, cookie-free aggregate report from Nginx combined access logs.

No HTTP calls, database writes or retained visitor identifiers. Visitor/session
figures are estimates; in particular, Cloudflare origin logs may not include
cached requests or actual client IPs unless trusted real-IP forwarding is set.
"""

from __future__ import annotations

import argparse
from collections import Counter, defaultdict
from datetime import date, datetime, timedelta
import glob
import gzip
import hashlib
import hmac
import ipaddress
import json
from pathlib import Path
import re
import secrets
from urllib.parse import urlsplit
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

LOG_RE = re.compile(
    r'^(?P<ip>\S+) \S+ \S+ \[(?P<timestamp>[^\]]+)\] '
    r'"(?P<request>[^\"]*)" (?P<status>\d{3}) (?:\d+|-) '
    r'"(?P<referrer>[^\"]*)" "(?P<ua>[^\"]*)"(?:\s.*)?$'
)
DATE_FORMAT = "%d/%b/%Y:%H:%M:%S %z"
BOT_RE = re.compile(
    r"bot|spider|crawler|slurp|scrapy|headless|lighthouse|"
    r"(curl|wget|python-requests|go-http-client|postman|uptime|"
    r"facebookexternalhit|applebot|ahrefs|semrush|bytespider|"
    r"telegrambot|discordbot|slackbot|petalbot|mj12bot)",
    re.IGNORECASE,
)
# Only these public HTML routes exist in the web.urls.py snapshot. Strict
# allowlisting prevents private callback/reset tokens or API URLs entering reports.
PUBLIC_PAGE_RE = re.compile(
    r"^/(?:$|live/?$|match/\d+/?$|team/\d+/[a-zA-Z0-9._~-]+/?$|"
    r"player/\d+/?$|privacy/?$|cookies/?$|policy/?$|terms/?$)"
)

SEARCH_HOSTS = {
    "google": ("google.",),
    "bing": ("bing.com",),
    "yandex": ("yandex.",),
    "duckduckgo": ("duckduckgo.com",),
    "yahoo": ("search.yahoo.",),
    "brave": ("search.brave.com",),
}


def search_engine(referrer: str) -> str | None:
    try:
        parsed = urlsplit(referrer)
        if parsed.scheme not in {"https", "http"}:
            return None
        host = (parsed.hostname or "").lower().rstrip(".")
    except ValueError:
        return None
    for name, fragments in SEARCH_HOSTS.items():
        for fragment in fragments:
            if fragment.endswith("."):
                # google.com.ua and yandex.ru etc; disallow notgoogle.com.
                if host.startswith(fragment) or ("." + fragment) in host:
                    return name
            elif host == fragment or host.endswith("." + fragment):
                return name
    return None


def public_page(path: str) -> bool:
    if len(path) > 512 or "//" in path or "/." in path:
        return False
    return bool(PUBLIC_PAGE_RE.fullmatch(path))


def expand_logs(patterns: list[str]) -> list[Path]:
    paths = sorted({Path(p) for pattern in patterns for p in glob.glob(pattern)})
    files = [p for p in paths if p.is_file()]
    if not files:
        raise ValueError("No log files found (check --log glob and permissions)")
    return files


def analyze(files: list[Path], start: date, end: date, timezone: str = "Europe/Kyiv", top: int = 10) -> dict:
    if end < start:
        raise ValueError("--to must not precede --from")
    tz = ZoneInfo(timezone)
    secret = secrets.token_bytes(32)  # per-process, never saved
    totals = Counter()
    by_day: dict[str, Counter] = defaultdict(Counter)
    pages: Counter = Counter()
    engines: Counter = Counter()
    uniques: set[bytes] = set()
    daily_uniques: dict[str, set[bytes]] = defaultdict(set)
    visit_events: dict[bytes, list[tuple[datetime, str]]] = defaultdict(list)
    first_log_day = None
    last_log_day = None
    parsed = 0

    for file in files:
        reader = gzip.open if file.suffix == ".gz" else open
        with reader(file, "rt", encoding="utf-8", errors="replace") as stream:
            for line in stream:
                totals["log_lines"] += 1
                match = LOG_RE.match(line.rstrip("\r\n"))
                if not match:
                    totals["unparsed_lines"] += 1
                    continue
                parsed += 1
                row = match.groupdict()
                try:
                    moment = datetime.strptime(row["timestamp"], DATE_FORMAT).astimezone(tz)
                except ValueError:
                    totals["unparsed_lines"] += 1
                    continue
                day = moment.date()
                if first_log_day is None or day < first_log_day:
                    first_log_day = day
                if last_log_day is None or day > last_log_day:
                    last_log_day = day
                if not start <= day <= end:
                    continue
                totals["range_requests"] += 1
                daystr = day.isoformat()
                ua = row["ua"]
                if BOT_RE.search(ua) or ua in {"", "-"}:
                    totals["filtered_bot_requests"] += 1
                    continue
                request = row["request"].split(" ")
                if len(request) != 3 or request[0] != "GET" or row["status"] != "200":
                    continue
                target = request[1]
                if not target.startswith("/"):
                    continue
                try:
                    path = urlsplit(target).path
                except ValueError:
                    continue
                if not public_page(path):
                    continue

                # Origin logs may contain Cloudflare edge IPs; we deliberately
                # do not treat those as verified individuals.
                ip = row["ip"]
                try:
                    ipaddress.ip_address(ip)
                except ValueError:
                    totals["invalid_ip_requests"] += 1
                    continue
                visitor = hmac.new(secret, (ip + "\0" + ua).encode("utf-8", "replace"), hashlib.sha256).digest()
                totals["page_views"] += 1
                by_day[daystr]["page_views"] += 1
                pages[path] += 1
                uniques.add(visitor)
                daily_uniques[daystr].add(visitor)

                engine = search_engine(row["referrer"])
                if engine:
                    engines[engine] += 1
                    by_day[daystr]["search_referrer_page_views"] += 1
                    if engine == "google":
                        by_day[daystr]["google_referrer_page_views"] += 1

                visit_events[visitor].append((moment, daystr))

    # Logrotate files are not necessarily read in chronological order.
    for events in visit_events.values():
        previous = None
        for moment, daystr in sorted(events):
            if previous is None or moment - previous >= timedelta(minutes=30):
                totals["estimated_sessions"] += 1
                by_day[daystr]["estimated_sessions"] += 1
            previous = moment

    if not parsed:
        raise ValueError("No Nginx combined-format entries parsed; no estimates produced")
    result = {
        "from": start.isoformat(),
        "to": end.isoformat(),
        "timezone": timezone,
        "log_coverage": {"first_day": first_log_day.isoformat() if first_log_day else None,
                         "last_day": last_log_day.isoformat() if last_log_day else None},
        "summary": {
            "page_views": totals["page_views"],
            "estimated_unique_visitors": len(uniques),
            "estimated_sessions": totals["estimated_sessions"],
            "search_referrer_page_views": sum(engines.values()),
            "google_referrer_page_views": engines["google"],
            "filtered_bot_requests": totals["filtered_bot_requests"],
            "log_lines": totals["log_lines"],
            "unparsed_lines": totals["unparsed_lines"],
        },
        "daily": [dict(date=day, page_views=cnt["page_views"],
                       estimated_unique_visitors=len(daily_uniques[day]),
                       estimated_sessions=cnt["estimated_sessions"],
                       search_referrer_page_views=cnt["search_referrer_page_views"],
                       google_referrer_page_views=cnt["google_referrer_page_views"])
                  for day, cnt in sorted(by_day.items())],
        "search_referrers": dict(engines.most_common()),
        "top_pages": [{"path": path, "views": number} for path, number in pages.most_common(top)],
        "limitations": [
            "Unique visitors and sessions are estimates from in-memory IP+user-agent combinations; not people.",
            "Cloudflare may cache requests before they reach Nginx; counts may understate edge traffic.",
            "Cloudflare origin IPs may be proxies unless trusted real-IP forwarding is configured.",
            "Search attribution requires a referrer, which browsers may omit.",
            "Only GET 200 public-looking URLs are counted; access logs cannot prove HTML was rendered.",
            "Search Console clicks, GA4 users and server page views are different metrics.",
        ],
    }
    return result


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--log", action="append", required=True, help="Nginx combined-format path/glob, repeatable; gzip supported")
    parser.add_argument("--from", dest="start", required=True, type=date.fromisoformat)
    parser.add_argument("--to", dest="end", required=True, type=date.fromisoformat)
    parser.add_argument("--tz", default="Europe/Kyiv")
    parser.add_argument("--top", default=10, type=int)
    parser.add_argument("--json", action="store_true")
    args = parser.parse_args(argv)
    try:
        result = analyze(expand_logs(args.log), args.start, args.end, args.tz, args.top)
    except (ValueError, OSError, ZoneInfoNotFoundError) as exc:
        parser.error(str(exc))
    if args.json:
        print(json.dumps(result, ensure_ascii=False, indent=2))
    else:
        print(f"MAGICSCORE · NGINX TRAFFIC · {result['from']} — {result['to']} ({result['timezone']})")
        print(f"Observed log dates: {result['log_coverage']['first_day']} .. {result['log_coverage']['last_day']}")
        print("NOTE: counts are origin-log estimates, not verified visitors or Google Search clicks")
        for key, value in result["summary"].items():
            print(f"  {key}: {value}")
        print("\nDaily: date / pages / unique~ / sessions~ / Google referrer pages")
        for row in result["daily"]:
            print("  {date}: {page_views} / {estimated_unique_visitors} / {estimated_sessions} / {google_referrer_page_views}".format(**row))
        print("\nTop pages:")
        for row in result["top_pages"]:
            print(f"  {row['views']:>6}  {row['path']}")
        print("\nSearch referrers: " + str(result["search_referrers"]))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
