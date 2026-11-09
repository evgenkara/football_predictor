from __future__ import annotations

import json
import os

from django import template
from django.templatetags.static import static
from django.urls import reverse
from django.utils.safestring import mark_safe
from django.utils.translation import gettext_lazy as _

from web.services.team_center import team_url
from web.templatetags.entity_names import localize_entity_name


register = template.Library()


DEFAULT_BASE_URL = "https://magicscore.pro"

DEFAULT_TITLE = (
    "Magicscore — Football Intelligence"
)

DEFAULT_DESCRIPTION = _(
    "Футбольные матчи, прогнозы, вероятности исходов, "
    "статистика и аналитика Magicscore."
)


def _base_url():
    return (
        os.getenv(
            "MAGICSCORE_PUBLIC_BASE_URL",
            DEFAULT_BASE_URL,
        )
        .strip()
        .rstrip("/")
    )


def _absolute(path):
    if not path.startswith("/"):
        path = f"/{path}"

    return f"{_base_url()}{path}"


def _route_name(request):
    resolver_match = getattr(
        request,
        "resolver_match",
        None,
    )

    if resolver_match is None:
        return None

    return resolver_match.url_name


def _canonical_for(context, request, route_name):
    # Google considers each server-rendered pagination page a distinct URL.
    # Never canonicalize page>1 back to the homepage or hide later fixtures.
    if route_name in {"home", "live-matches"}:
        pagination = context.get("home_pagination") or {}
        if pagination.get("number", 1) > 1:
            return _absolute(pagination["current_url"])

    if route_name == "home":
        return _absolute(
            reverse("web:home")
        )

    if route_name == "match-detail":
        match = context.get("match")

        if match is not None:
            return _absolute(
                reverse(
                    "web:match-detail",
                    args=[match.pk],
                )
            )

    if route_name == "team-detail":
        team = context.get("team")

        if team is not None:
            return _absolute(team_url(team))

    path = getattr(
        request,
        "path",
        "/",
    )

    return _absolute(path)


@register.simple_tag(takes_context=True)
def seo_meta(context):
    request = context.get("request")
    route_name = (
        _route_name(request)
        if request is not None
        else None
    )

    title = DEFAULT_TITLE
    description = DEFAULT_DESCRIPTION
    robots = (
        "index,follow,"
        "max-image-preview:large,"
        "max-snippet:-1,"
        "max-video-preview:-1"
    )
    og_type = "website"

    if route_name == "control-center":
        title = "Центр управления | Magicscore"
        description = "Закрытая операционная панель Magicscore."
        robots = "noindex,nofollow"

    elif route_name == "live-matches":
        title = _("LIVE футбол: матчи в прямом эфире | Magicscore")
        description = _(
            "Текущие футбольные матчи LIVE: счёт, минута игры "
            "и переход к статистике встречи на Magicscore."
        )

    elif route_name == "home":
        title = _(
            "Футбол сегодня: матчи, прогнозы "
            "и вероятности | Magicscore"
        )
        description = _(
            "Матчи на сегодня, результаты, "
            "вероятности 1X2 и футбольная "
            "аналитика Magicscore."
        )

    elif route_name == "tournament-detail":
        tournament = context.get("selected_tournament_obj")
        if tournament is not None:
            name = localize_entity_name(tournament, "tournament")
            country = getattr(tournament, "web_region_name", "")
            title = f"{name}: матчи, календарь и результаты | Magicscore"
            description = (
                f"{country} — {name}. Расписание и результаты матчей "
                "по датам, статистика и футбольная аналитика Magicscore."
            )

    elif route_name == "match-detail":
        match = context.get("match")

        if match is not None:
            home = localize_entity_name(match.home_team, "team")
            away = localize_entity_name(match.away_team, "team")

            title = _(
                "%(home)s — %(away)s: прогноз, "
                "вероятности и статистика | Magicscore"
            ) % {
                "home": home,
                "away": away,
            }

            description = _(
                "%(home)s — %(away)s. "
                "Вероятности исходов, статистика, "
                "форма команд и аналитика матча "
                "Magicscore."
            ) % {
                "home": home,
                "away": away,
            }

            og_type = "article"

    elif route_name == "team-detail":
        team = context.get("team")

        if team is not None:
            title = _(
                "%(team)s: матчи, результаты "
                "и статистика | Magicscore"
            ) % {
                "team": localize_entity_name(team, "team"),
            }

            description = _(
                "%(team)s: ближайшие матчи, "
                "результаты и футбольная аналитика "
                "Magicscore."
            ) % {
                "team": localize_entity_name(team, "team"),
            }

    elif route_name == "native-player":
        player = context.get("player") or {}
        name = str(player.get("name") or "").strip()[:160] if isinstance(player, dict) else ""
        if name:
            title = f"{name} — {_('Профиль игрока')} | Magicscore"
            description = (
                f"{name}: {_('Статистика по сезонам')}, "
                f"{_('История переходов')}, "
                f"{_('Зарегистрированные травмы')} | Magicscore"
            )

    elif route_name == "privacy-policy":
        title = _(
            "Политика конфиденциальности "
            "| Magicscore"
        )
        description = _(
            "Политика конфиденциальности "
            "футбольной платформы Magicscore."
        )

    elif route_name == "cookie-policy":
        title = _(
            "Политика Cookies | Magicscore"
        )
        description = _(
            "Информация об использовании "
            "Cookies и Google Analytics "
            "на Magicscore."
        )

    elif route_name == "account-login":
        title = _("Вход | Magicscore")
        description = _(
            "Вход в аккаунт Magicscore."
        )
        robots = "noindex,nofollow"

    elif route_name == "account-register":
        title = _("Регистрация | Magicscore")
        description = _(
            "Создание аккаунта Magicscore."
        )
        robots = "noindex,nofollow"

    elif route_name == "account":
        title = _("Профиль | Magicscore")
        description = _(
            "Управление аккаунтом Magicscore."
        )
        robots = "noindex,nofollow"

    elif route_name in {
        "account-logout",
        "account-favorite-delete",
    }:
        robots = "noindex,nofollow"

    canonical = (
        _canonical_for(
            context,
            request,
            route_name,
        )
        if request is not None
        else f"{_base_url()}/"
    )

    return {
        "title": title,
        "description": description,
        "robots": robots,
        "canonical": canonical,
        "og_type": og_type,
    }


@register.simple_tag
def ga_measurement_id():
    value = os.getenv(
        "GA_MEASUREMENT_ID",
        "",
    )

    return value.strip()


def _safe_json(data):
    encoded = json.dumps(
        data,
        ensure_ascii=False,
        separators=(",", ":"),
    )

    # Prevent accidental </script> termination.
    encoded = encoded.replace(
        "</",
        "<\\/",
    )

    return mark_safe(encoded)



@register.simple_tag(takes_context=True)
def analytics_page_event(context):
    request = context.get("request")

    if request is None:
        return ""

    route_name = _route_name(request)

    event_name = None
    params = {
        "surface": "web",
    }

    if route_name == "home":
        event_name = "home_view"

    elif route_name == "match-detail":
        match = context.get("match")

        if match is not None:
            event_name = "match_open"
            params["match_id"] = match.pk

    elif route_name == "tournament-detail":
        tournament = context.get("selected_tournament_obj")
        if tournament is not None:
            event_name = "tournament_open"
            params["tournament_id"] = tournament.pk

    elif route_name == "team-detail":
        team = context.get("team")

        if team is not None:
            event_name = "team_open"
            params["team_id"] = team.pk

    elif route_name == "account":
        event_name = "account_open"

    elif route_name == "account-login":
        event_name = "login_view"

    elif route_name == "account-register":
        event_name = "sign_up_view"

    if event_name is None:
        return ""

    return _safe_json(
        {
            "name": event_name,
            "params": params,
        }
    )


@register.simple_tag
def organization_json_ld():
    base = _base_url()

    data = {
        "@context": "https://schema.org",
        "@type": "Organization",
        "name": "Magicscore",
        "url": f"{base}/",
        "logo": _absolute(
            static(
                "web/branding/"
                "magicscore-icon-192.png"
            )
        ),
    }

    return _safe_json(data)


@register.simple_tag(takes_context=True)
def breadcrumb_json_ld(context):
    request = context.get("request")

    if request is None:
        return ""

    route_name = _route_name(request)

    items = [
        {
            "@type": "ListItem",
            "position": 1,
            "name": "Magicscore",
            "item": _absolute(
                reverse("web:home")
            ),
        }
    ]

    if route_name == "match-detail":
        match = context.get("match")

        if match is None:
            return ""

        items.append(
            {
                "@type": "ListItem",
                "position": 2,
                "name": (
                    f"{match.home_team.name} — "
                    f"{match.away_team.name}"
                ),
                "item": _absolute(
                    reverse(
                        "web:match-detail",
                        args=[match.pk],
                    )
                ),
            }
        )

    elif route_name == "tournament-detail":
        tournament = context.get("selected_tournament_obj")
        if tournament is None:
            return ""
        items.append({
            "@type": "ListItem",
            "position": 2,
            "name": tournament.name,
            "item": _absolute(reverse("web:tournament-detail", args=[tournament.pk])),
        })

    elif route_name == "team-detail":
        team = context.get("team")

        if team is None:
            return ""

        items.append(
            {
                "@type": "ListItem",
                "position": 2,
                "name": team.name,
                "item": _absolute(team_url(team)),
            }
        )

    else:
        return ""

    return _safe_json(
        {
            "@context": "https://schema.org",
            "@type": "BreadcrumbList",
            "itemListElement": items,
        }
    )
