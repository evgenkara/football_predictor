from __future__ import annotations

import math
import os
from xml.sax.saxutils import escape

from django.http import Http404, HttpResponse
from django.urls import reverse
from django.utils.text import slugify

from football.models import Match, Team


PUBLIC_BASE_URL = (
    os.getenv(
        "MAGICSCORE_PUBLIC_BASE_URL",
        "https://magicscore.pro",
    )
    .strip()
    .rstrip("/")
)

SITEMAP_PAGE_SIZE = 40_000


def _absolute(path):
    if not path.startswith("/"):
        path = f"/{path}"

    return f"{PUBLIC_BASE_URL}{path}"


def _xml_response(body):
    response = HttpResponse(
        body,
        content_type=(
            "application/xml; charset=utf-8"
        ),
    )

    response["Cache-Control"] = (
        "public, max-age=3600"
    )

    return response


def _urlset(urls):
    rows = [
        '<?xml version="1.0" encoding="UTF-8"?>',
        (
            '<urlset '
            'xmlns="http://www.sitemaps.org/'
            'schemas/sitemap/0.9">'
        ),
    ]

    for url in urls:
        rows.append(
            f"<url><loc>{escape(url)}</loc></url>"
        )

    rows.append("</urlset>")

    return "\n".join(rows)


def _sitemap_index(urls):
    rows = [
        '<?xml version="1.0" encoding="UTF-8"?>',
        (
            '<sitemapindex '
            'xmlns="http://www.sitemaps.org/'
            'schemas/sitemap/0.9">'
        ),
    ]

    for url in urls:
        rows.append(
            (
                "<sitemap>"
                f"<loc>{escape(url)}</loc>"
                "</sitemap>"
            )
        )

    rows.append("</sitemapindex>")

    return "\n".join(rows)


def _page_count(total):
    if total <= 0:
        return 0

    return math.ceil(
        total / SITEMAP_PAGE_SIZE
    )


def robots_txt(request):
    body = "\n".join(
        [
            "User-agent: *",
            "Allow: /",
            "",
            "Disallow: /api/",
            "Disallow: /search/api/",
            "Disallow: /admin/",
            "",
            (
                "Sitemap: "
                f"{PUBLIC_BASE_URL}/sitemap.xml"
            ),
            "",
        ]
    )

    response = HttpResponse(
        body,
        content_type="text/plain; charset=utf-8",
    )

    response["Cache-Control"] = (
        "public, max-age=3600"
    )

    return response


def sitemap_index(request):
    sitemap_urls = [
        _absolute(
            reverse("web:sitemap-static")
        )
    ]

    team_pages = _page_count(
        Team.objects.count()
    )

    match_pages = _page_count(
        Match.objects.count()
    )

    for page in range(
        1,
        team_pages + 1,
    ):
        sitemap_urls.append(
            _absolute(
                reverse(
                    "web:sitemap-teams",
                    kwargs={"page": page},
                )
            )
        )

    for page in range(
        1,
        match_pages + 1,
    ):
        sitemap_urls.append(
            _absolute(
                reverse(
                    "web:sitemap-matches",
                    kwargs={"page": page},
                )
            )
        )

    return _xml_response(
        _sitemap_index(
            sitemap_urls
        )
    )


def sitemap_static(request):
    urls = [
        _absolute(
            reverse("web:home")
        ),
    ]

    return _xml_response(
        _urlset(urls)
    )


def sitemap_teams(request, page):
    total = Team.objects.count()
    pages = _page_count(total)

    if page < 1 or page > pages:
        raise Http404

    start = (
        (page - 1)
        * SITEMAP_PAGE_SIZE
    )

    end = (
        start
        + SITEMAP_PAGE_SIZE
    )

    rows = (
        Team.objects
        .order_by("pk")
        .values_list(
            "pk",
            "name",
        )[start:end]
    )

    urls = []

    for team_id, name in rows:
        slug = (
            slugify(
                name or "",
                allow_unicode=False,
            )
            or f"team-{team_id}"
        )

        urls.append(
            _absolute(
                reverse(
                    "web:team-detail",
                    kwargs={
                        "team_id": team_id,
                        "slug": slug,
                    },
                )
            )
        )

    return _xml_response(
        _urlset(urls)
    )


def sitemap_matches(request, page):
    total = Match.objects.count()
    pages = _page_count(total)

    if page < 1 or page > pages:
        raise Http404

    start = (
        (page - 1)
        * SITEMAP_PAGE_SIZE
    )

    end = (
        start
        + SITEMAP_PAGE_SIZE
    )

    match_ids = (
        Match.objects
        .order_by("pk")
        .values_list(
            "pk",
            flat=True,
        )[start:end]
    )

    urls = [
        _absolute(
            reverse(
                "web:match-detail",
                args=[match_id],
            )
        )
        for match_id in match_ids
    ]

    return _xml_response(
        _urlset(urls)
    )
