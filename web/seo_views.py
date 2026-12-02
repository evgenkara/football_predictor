from __future__ import annotations

import math
import os
from xml.sax.saxutils import escape

from django.db.models import Case, CharField, F, When
from django.db.models.fields.json import KeyTextTransform, KeyTransform
from django.http import Http404, HttpResponse
from django.urls import reverse

from football.models import Match, Team
from provider_data.product_models import ProviderProductEntity
from web.services.native_player_sections import (
    PLAYER_CARD_ENDPOINTS, player_url,
)
from web.services.sitemap_players_snapshot import read_player_ids_snapshot
from web.services.sitemap_focus_snapshot import read_focus_snapshot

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


# PFL web release 2026-10-25: /sitemap.xml must not hydrate every player
# JSON snapshot into Gunicorn and loop through it in Python. SQL JSONB
# extraction performs the SAME exact-native-ID + nonblank-name publication
# predicate as native_player_sections._source_player().
_DIRECT_PLAYER_ENDPOINTS = (
    "/players/squads",
    "product_sync/api_football_current_squad",
    "product_sync/api_football_match_detail",
)


def _published_native_player_ids():
    """Return stable numerically sorted native IDs, without loading JSON.

    The source data is stored both as direct player JSON (squad-derived) and
    as {"player": ...} on other endpoints. Require JSON player.id exactly
    equal to the text external_id, and require a non-whitespace player name.
    Deduplicate many observations of the same native player in PostgreSQL.
    """
    direct_id = KeyTextTransform("id", "data")
    direct_name = KeyTextTransform("name", "data")
    wrapped = KeyTransform("player", "data")
    wrapped_id = KeyTextTransform("id", wrapped)
    wrapped_name = KeyTextTransform("name", wrapped)

    ids = (
        ProviderProductEntity.objects
        .filter(
            provider_slug="api_football",
            entity_type="player",
            source_endpoint__in=PLAYER_CARD_ENDPOINTS,
            external_id__regex=r"^[1-9][0-9]*$",
        )
        .alias(
            _verified_native_id=Case(
                When(source_endpoint__in=_DIRECT_PLAYER_ENDPOINTS, then=direct_id),
                default=wrapped_id,
                output_field=CharField(),
            ),
            _verified_player_name=Case(
                When(source_endpoint__in=_DIRECT_PLAYER_ENDPOINTS, then=direct_name),
                default=wrapped_name,
                output_field=CharField(),
            ),
        )
        .filter(
            _verified_native_id=F("external_id"),
            _verified_player_name__regex=r"[^[:space:]]",
        )
        .order_by()
        .values_list("external_id", flat=True)
        .distinct()
    )
    return sorted(int(native_id) for native_id in ids)


def _sitemap_player_ids():
    """Read an atomic VPS snapshot; retain legacy DB behavior until prewarmed."""
    snapshot_ids = read_player_ids_snapshot()
    if snapshot_ids is not None:
        return snapshot_ids
    return _published_native_player_ids()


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

    focus = read_focus_snapshot()
    if focus:
        for kind in ("tournaments", "matches", "players"):
            for page in range(1, _page_count(len(focus[kind])) + 1):
                sitemap_urls.append(_absolute(reverse(
                    f"web:sitemap-focus-{kind}", kwargs={"page": page},
                )))

    team_pages = _page_count(
        Team.objects.count()
    )

    match_pages = _page_count(
        Match.objects.count()
    )

    # Player Center only publishes exact provider-native identities that
    # have an accessible /player/<id>/ page (not every source observation).
    player_pages = _page_count(len(_sitemap_player_ids()))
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
        _absolute(reverse("web:pricing")),
        _absolute(reverse("web:terms")),
        _absolute(reverse("web:refund-policy")),
        _absolute(reverse("web:privacy-policy")),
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
    player_ids = _sitemap_player_ids()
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


def sitemap_focus(request, page, kind):
    """Dedicated bounded discovery cohorts, served without database queries."""
    focus = read_focus_snapshot()
    if focus is None or kind not in focus:
        raise Http404
    ids = focus[kind]
    if page < 1 or page > _page_count(len(ids)):
        raise Http404
    start = (page - 1) * SITEMAP_PAGE_SIZE
    urls = []
    for pk in ids[start:start + SITEMAP_PAGE_SIZE]:
        if kind == "players":
            path = player_url(pk)
        elif kind == "tournaments":
            path = reverse("web:tournament-detail", args=[pk])
        else:
            path = reverse("web:match-detail", args=[pk])
        urls.append(_absolute(path))
    return _xml_response(_urlset(urls))
