from __future__ import annotations

from django.conf import settings
from django.contrib.auth import get_user_model
from django.contrib.auth import login as auth_login
from django.contrib.auth import logout as auth_logout
from django.contrib.auth.decorators import login_required
from django.contrib.auth.forms import AuthenticationForm, UserCreationForm
from django import forms
from django.http import HttpRequest, HttpResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.utils.http import url_has_allowed_host_and_scheme
from django.views.decorators.http import require_POST
from django.utils.translation import gettext_lazy as _

from api.models import UserFavoriteTeam
from predictions.services.product_entitlements import (
    FREE,
    PLUS,
    PRO,
    ProductEntitlementService,
)
from web.services.team_center import team_url



User = get_user_model()


class ProductRegistrationForm(UserCreationForm):
    email = forms.EmailField(
        required=False,
        label="Email",
    )

    class Meta:
        model = User
        fields = (
            "username",
            "email",
        )


PLAN_PRESENTATION = {
    FREE: {
        "name": "FREE",
        "tagline": _("Футбол каждый день"),
        "features": (
            _("Расписание и результаты"),
            _("Базовые прогнозы"),
            "Official Picks",
            _("Страницы матчей"),
        ),
    },
    PLUS: {
        "name": "PLUS",
        "tagline": _("Больше сильных сигналов"),
        "features": (
            _("Всё из FREE"),
            _("High-confidence прогнозы"),
            _("Мгновенные уведомления"),
            _("Расширенная страница матча"),
        ),
    },
    PRO: {
        "name": "PRO",
        "tagline": _("Полный Magicscore Intelligence"),
        "features": (
            _("Всё из PLUS"),
            _("Totals и BTTS"),
            _("Market odds и Market edge"),
            "Value signals",
            _("Полный PRO Match Center"),
        ),
    },
}


def _status_label(entitlement):
    return {
        "admin": _("Полный доступ"),
        "trial": _("Пробный период"),
        "active": _("Активен"),
        "free": _("Бесплатный план"),
        "expired": _("Срок действия истёк"),
        "canceled": _("Отменён"),
        "cancelled": _("Отменён"),
    }.get(
        entitlement.subscription_status,
        entitlement.subscription_status.replace("_", " ").title(),
    )


def _product_account(user):
    try:
        return user.product_account
    except Exception:
        return None



def account_register(request: HttpRequest) -> HttpResponse:
    if request.user.is_authenticated:
        return redirect("web:account")

    form = ProductRegistrationForm(
        request.POST or None
    )

    if request.method == "POST" and form.is_valid():
        user = form.save()

        auth_login(
            request,
            user,
        )

        return redirect(
            "web:account"
        )

    return render(
        request,
        "web/account_register.html",
        {
            "form": form,
        },
    )


def account_login(request: HttpRequest) -> HttpResponse:
    if request.user.is_authenticated:
        return redirect("web:account")

    form = AuthenticationForm(
        request=request,
        data=request.POST or None,
    )

    if request.method == "POST" and form.is_valid():
        auth_login(request, form.get_user())

        next_url = request.POST.get("next") or request.GET.get("next")

        if next_url and url_has_allowed_host_and_scheme(
            url=next_url,
            allowed_hosts={request.get_host()},
            require_https=request.is_secure(),
        ):
            return redirect(next_url)

        return redirect("web:account")

    return render(
        request,
        "web/account_login.html",
        {
            "form": form,
            "next": request.GET.get("next", ""),
        },
    )


@require_POST
def account_logout(request: HttpRequest) -> HttpResponse:
    auth_logout(request)
    return redirect("web:home")


@login_required(login_url="/account/login/")
def account_center(request: HttpRequest) -> HttpResponse:
    entitlement = ProductEntitlementService.for_user(
        request.user
    )

    account = _product_account(
        request.user
    )

    favorites = list(
        UserFavoriteTeam.objects
        .filter(user=request.user)
        .select_related("team")
        .order_by(
            "team__name",
            "pk",
        )
    )

    for favorite in favorites:
        favorite.web_team_url = team_url(
            favorite.team
        )

    current_plan = entitlement.plan

    plans = []

    # PRO 2.0 has one paid plan. Existing PLUS trials remain in the
    # entitlement ledger for backward compatibility, but are not sold.
    visible_plans = (
        (FREE, PRO)
        if settings.MAGICSCORE_PRO_ANALYTICS_V2_ENABLED
        else (FREE, PLUS, PRO)
    )
    for key in visible_plans:
        presentation = PLAN_PRESENTATION[key]
        if settings.MAGICSCORE_PRO_ANALYTICS_V2_ENABLED and key == FREE:
            presentation = {
                **presentation,
                "features": (
                    _("Матчи, составы, статистика и LIVE"),
                    _("Базовая форма команд"),
                    _("Архив PRO-прогнозов после матчей"),
                ),
            }
        elif settings.MAGICSCORE_PRO_ANALYTICS_V2_ENABLED and key == PRO:
            presentation = {
                **presentation,
                "features": (
                    _("Полная предматчевая PRO-аналитика"),
                    _("Исходы, ОЗ, общие и индивидуальные тоталы"),
                    _("Вероятный счёт и расширенные объяснения"),
                    _("Дополнительные рынки по мере проверки моделей"),
                ),
            }

        plans.append(
            {
                "key": key,
                **presentation,
                "is_current": key == current_plan,
            }
        )

    return render(
        request,
        "web/account.html",
        {
            "entitlement": entitlement,
            "status_label": _status_label(
                entitlement
            ),
            "plans": plans,
            "favorites": favorites,
            "telegram_linked": bool(
                account
                and account.telegram_subscriber_id
            ),
        },
    )


@login_required(login_url="/account/login/")
@require_POST
def account_favorite_delete(
    request: HttpRequest,
    favorite_id: int,
) -> HttpResponse:
    favorite = get_object_or_404(
        UserFavoriteTeam,
        pk=favorite_id,
        user=request.user,
    )

    favorite.delete()

    return redirect(
        "web:account"
    )
