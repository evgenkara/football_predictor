from __future__ import annotations

from django.contrib.auth import get_user_model
from django.contrib.auth import login as auth_login
from django.contrib.auth import logout as auth_logout
from django.contrib.auth.decorators import login_required
from django.contrib.auth.forms import AuthenticationForm, UserCreationForm
from django.db import IntegrityError, transaction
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
from web.services.paddle_billing import checkout_enabled, live_checkout_enabled, portal_subscription



User = get_user_model()


class ProductRegistrationForm(UserCreationForm):
    email = forms.EmailField(
        required=True,
        label="Email",
    )

    def clean_email(self):
        email = self.cleaned_data["email"].strip().lower()
        if User.objects.filter(email__iexact=email).exists():
            raise forms.ValidationError(
                _("Этот email уже зарегистрирован.")
            )
        return email

    class Meta:
        model = User
        fields = (
            "username",
            "email",
        )


PLAN_PRESENTATION = {
    FREE: {
        "name": "FREE",
        "tagline": _("Футбол в прямом эфире — бесплатно"),
        "features": (
            _("Расписание, результаты и LIVE"),
            _("Составы, события и статистика матчей"),
            _("Команды, игроки, таблицы и форма"),
            _("Краткая информация перед матчем"),
        ),
    },
    PRO: {
        "name": "PRO",
        "tagline": _("Полная AI-аналитика до матча"),
        "features": (
            _("Все футбольные данные из FREE"),
            _("Прогнозы 1X2 и вероятности исходов"),
            _("ОЗ, общие и индивидуальные тоталы — после проверки качества"),
            _("Точный счёт — после проверки качества"),
            _("Карточки, угловые и дополнительный анализ — по мере готовности моделей"),
            _("Текстовый разбор и расширенная аналитика матча"),
            _("После завершения матча аналитика открывается всем"),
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
        try:
            with transaction.atomic():
                user = form.save()
        except IntegrityError:
            form.add_error("email", _("Этот email уже зарегистрирован."))
            return render(request, "web/account_register.html", {"form": form})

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

    current_plan = entitlement.plan if entitlement.plan != PLUS else FREE

    plans = []

    for key in (FREE, PRO):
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
            "status_label": (
                _("Бесплатный план")
                if entitlement.plan == PLUS
                else _status_label(entitlement)
            ),
            "plans": plans,
            "display_plan": current_plan,
            "favorites": favorites,
            "paddle_checkout_available": checkout_enabled(),
            "paddle_checkout_live": live_checkout_enabled(),
            "paddle_portal_available": portal_subscription(request.user) is not None,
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
