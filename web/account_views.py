from __future__ import annotations

from django.contrib.auth import get_user_model
from django.contrib.auth import login as auth_login
from django.contrib.auth import logout as auth_logout
from django.contrib.auth.decorators import login_required
from django.contrib.auth.forms import AuthenticationForm, UserCreationForm
from django import forms
from django.http import HttpRequest, HttpResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.views.decorators.http import require_POST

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
        "tagline": "Футбол каждый день",
        "features": (
            "Расписание и результаты",
            "Базовые прогнозы",
            "Official Picks",
            "Страницы матчей",
        ),
    },
    PLUS: {
        "name": "PLUS",
        "tagline": "Больше сильных сигналов",
        "features": (
            "Всё из FREE",
            "High-confidence прогнозы",
            "Мгновенные уведомления",
            "Расширенная страница матча",
        ),
    },
    PRO: {
        "name": "PRO",
        "tagline": "Полный Magicscore Intelligence",
        "features": (
            "Всё из PLUS",
            "Totals и BTTS",
            "Market odds и Market edge",
            "Value signals",
            "Полный PRO Match Center",
        ),
    },
}


def _status_label(entitlement):
    return {
        "admin": "Полный доступ",
        "trial": "Пробный период",
        "active": "Активен",
        "free": "Бесплатный план",
        "expired": "Срок действия истёк",
        "canceled": "Отменён",
        "cancelled": "Отменён",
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

        if next_url and next_url.startswith("/"):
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

    for key in (
        FREE,
        PLUS,
        PRO,
    ):
        presentation = PLAN_PRESENTATION[key]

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
