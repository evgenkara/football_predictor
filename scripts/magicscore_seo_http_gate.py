#!/usr/bin/env python3
"""Low-volume public SEO GET checks; does not call provider APIs.

Run outside VPS or from the workstation. Nonzero exit on any failed gate.
"""
from __future__ import annotations

import argparse
import json
import sys
import time
import urllib.error
import urllib.request
from html.parser import HTMLParser
from urllib.parse import parse_qs, urlsplit
from xml.etree import ElementTree


class SeoHTML(HTMLParser):
    def __init__(self):
        super().__init__()
        self.canonical = ""
        self.robots = ""
        self.calendar_links = []
        self.tournament_links = []

    def handle_starttag(self, tag, attrs):
        attrs = dict(attrs)
        if tag == "link" and attrs.get("rel") == "canonical":
            self.canonical = attrs.get("href", "")
        if tag == "meta" and attrs.get("name") == "robots":
            self.robots = attrs.get("content", "")
        if tag == "a" and attrs.get("href"):
            href = attrs["href"]
            url = urlsplit(href)
            if url.path.startswith("/tournaments/"):
                self.tournament_links.append(href)
            if url.path in ("", "/") or url.path.startswith("/tournaments/"):
                if {"date", "timezone", "tournament"} & set(parse_qs(url.query, keep_blank_values=True)):
                    self.calendar_links.append(href)


def fetch(base, path, timeout, require_focus=False):
    url = base.rstrip("/") + path
    request = urllib.request.Request(
        url,
        headers={"User-Agent": "Magicscore-SEO-Health/1.0", "Accept-Encoding": "identity"},
        method="GET",
    )
    started = time.monotonic()
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            status = response.status
            content_type = response.headers.get("Content-Type", "")
            # Bounded reads: never download arbitrary huge responses.
            max_size = 8 * 1024 * 1024 if path.startswith("/sitemap-focus-") else 2 * 1024 * 1024
            body = response.read(max_size + 1)
    except (OSError, urllib.error.URLError) as exc:
        return {"path": path, "ok": False, "error": str(exc)[:150]}
    result = {"path": path, "status": status,
              "elapsed_ms": round((time.monotonic() - started) * 1000),
              "uncompressed_bytes_read": len(body),
              "content_type": content_type}
    errors = []
    if status != 200:
        errors.append("status != 200")
    if path == "/robots.txt":
        if b"User-agent:" not in body or b"Sitemap:" not in body:
            errors.append("robots directives missing")
    elif path == "/sitemap.xml":
        try:
            root = ElementTree.fromstring(body)
            if not root.tag.endswith("sitemapindex"):
                errors.append("unexpected sitemap root")
            if require_focus:
                locations = [node.text or "" for node in root.iter() if node.tag.endswith("loc")]
                for kind in ("tournaments", "matches", "players"):
                    if not any(f"/sitemap-focus-{kind}-1.xml" in url for url in locations):
                        errors.append(f"missing focus sitemap: {kind}")
        except ElementTree.ParseError:
            errors.append("invalid or oversize sitemap XML")
    elif path.startswith("/sitemap-focus-"):
        try:
            root = ElementTree.fromstring(body)
            locations = [node.text or "" for node in root.iter() if node.tag.endswith("loc")]
            if not locations or len(locations) > 50_000 or any(urlsplit(url).query for url in locations):
                errors.append("focus sitemap empty, oversize or noncanonical")
            if not root.tag.endswith("urlset"):
                errors.append("unexpected sitemap root")
        except ElementTree.ParseError:
            errors.append("invalid or oversize focus sitemap XML")
    elif path == "/" or path.startswith("/tournaments/"):
        if len(body) > 1_800_000:
            errors.append("homepage HTML exceeds conservative 1.8MB gate")
        if b"canonical" not in body.lower():
            errors.append("page canonical missing")
        if require_focus:
            parsed = SeoHTML()
            parsed.feed(body.decode("utf-8", errors="replace"))
            expected = base.rstrip("/") + path.split("?", 1)[0]
            if parsed.canonical != expected:
                errors.append("unexpected canonical")
            if path.find("?") == -1 and "noindex" in parsed.robots:
                errors.append("clean page is noindex")
            if path.find("?") != -1 and "noindex" not in parsed.robots:
                errors.append("filter is not noindex")
            if parsed.calendar_links:
                errors.append(f"crawlable calendar links: {len(parsed.calendar_links)}")
            if path == "/" and not parsed.tournament_links:
                errors.append("no clean tournament links")
    result["ok"] = not errors
    result["errors"] = errors
    return result


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--base-url", default="https://magicscore.pro")
    parser.add_argument("--timeout", type=int, default=10)
    parser.add_argument("--require-focus", action="store_true",
                        help="Check focused sitemap children and canonical tournament navigation")
    parser.add_argument("--tournament-id", type=int, help="Optional known active tournament")
    parser.add_argument("--calendar-date", help="Optional YYYY-MM-DD; may be challenged by CDN")
    args = parser.parse_args()
    if not args.base_url.startswith("https://"):
        parser.error("base-url must use HTTPS")
    paths = ["/robots.txt", "/sitemap.xml", "/"]
    if args.tournament_id:
        paths.append(f"/tournaments/{args.tournament_id}/")
        if args.calendar_date:
            from datetime import date
            try:
                value = date.fromisoformat(args.calendar_date).isoformat()
            except ValueError:
                parser.error("--calendar-date must be YYYY-MM-DD")
            paths.append(f"/tournaments/{args.tournament_id}/?date={value}")
    if args.require_focus:
        paths.extend(f"/sitemap-focus-{kind}-1.xml" for kind in ("tournaments", "matches", "players"))
    checks = []
    for path in paths:
        check = fetch(args.base_url, path, args.timeout, require_focus=args.require_focus)
        checks.append(check)
        # Keep checks low-volume and below the new shared limit.
        time.sleep(0.55)
    output = {"ok": all(r["ok"] for r in checks), "checks": checks}
    print(json.dumps(output, ensure_ascii=False, indent=2))
    return 0 if output["ok"] else 1


if __name__ == "__main__":
    sys.exit(main())
