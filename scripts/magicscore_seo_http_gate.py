#!/usr/bin/env python3
"""Three low-volume public SEO GET checks; does not call provider APIs.

Run outside VPS or from the workstation. Nonzero exit on any failed gate.
"""
from __future__ import annotations

import argparse
import json
import sys
import time
import urllib.error
import urllib.request
from xml.etree import ElementTree


def fetch(base, path, timeout):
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
            body = response.read(2 * 1024 * 1024 + 1)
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
        except ElementTree.ParseError:
            errors.append("invalid or oversize sitemap XML")
    elif path == "/":
        if len(body) > 1_800_000:
            errors.append("homepage HTML exceeds conservative 1.8MB gate")
        if b"canonical" not in body.lower():
            errors.append("homepage canonical missing")
    result["ok"] = not errors
    result["errors"] = errors
    return result


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--base-url", default="https://magicscore.pro")
    parser.add_argument("--timeout", type=int, default=10)
    args = parser.parse_args()
    if not args.base_url.startswith("https://"):
        parser.error("base-url must use HTTPS")
    checks = [fetch(args.base_url, path, args.timeout)
              for path in ("/robots.txt", "/sitemap.xml", "/")]
    output = {"ok": all(r["ok"] for r in checks), "checks": checks}
    print(json.dumps(output, ensure_ascii=False, indent=2))
    return 0 if output["ok"] else 1


if __name__ == "__main__":
    sys.exit(main())
