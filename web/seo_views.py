from __future__ import annotations

import math
import os
from xml.sax.saxutils import escape

from django.http import Http404, HttpResponse
from django.urls import reverse

from football.models import Match, Team
from provider_data.product_models import ProviderProductEntity
from web.services.native_player_sections import (
    PLAYER_CARD_ENDPOINTS, _source_player, player_url,
)
from web.services.team_center import team_url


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


def _published_native_player_ids():
    """Only real source-native identities which the public view can render.

    Avoid listing every raw/provider ID: both the strict identity check and
    the nonempty name match Player Center's own publication predicate.
    Distinct numeric IDs are sorted for deterministic sitemap pagination.
    """
    ids = set()
    rows = ProviderProductEntity.objects.filter(
        provider_slug="api_football",
        entity_type="player",
        source_endpoint__in=PLAYER_CARD_ENDPOINTS,
    ).only(
        "external_id", "data", "source_endpoint", "entity_type",
    ).iterator(chunk_size=250)
    for row in rows:
        native_id = row.external_id
        if not native_id.isdigit() or int(native_id) <= 0:
            continue
        player = _source_player(row, native_id)
        if player and isinstance(player.get("name"), str) and player["name"].strip():
            ids.add(int(native_id))
    return sorted(ids)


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

    # Player Center only publishes exact provider-native identities that
    # have an accessible /player/<id>/ page (not every source observation).
    player_pages = _page_count(len(_published_native_player_ids()))
    for page in range(1, player_pages + 1):
        sitemap_urls.append(
            _absolute(reverse(
                "web:sitemap-players", kwargs={"page": page},
            ))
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
        _absolute(
            reverse("web:live-matches")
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
        .only(
            "id",
            "name",
            "slug",
        )[start:end]
    )

    urls = []

    for team in rows:
        urls.append(_absolute(team_url(team)))

    return _xml_response(
        _urlset(urls)
    )


def sitemap_players(request, page):
    player_ids = _published_native_player_ids()
    pages = _page_count(len(player_ids))
    if page < 1 or page > pages:
        raise Http404

    start = (page - 1) * SITEMAP_PAGE_SIZE
    urls = [
        _absolute(player_url(pid))
        for pid in player_ids[start:start + SITEMAP_PAGE_SIZE]
    ]
    return _xml_response(_urlset(urls))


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
