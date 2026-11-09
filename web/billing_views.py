"""Paddle Sandbox/Live billing endpoints; no payment access from browser callbacks."""
from __future__ import annotations

import json

from django.conf import settings
from django.contrib.auth.decorators import login_required
from django.http import HttpResponse, HttpResponseNotAllowed, JsonResponse
from django.shortcuts import redirect, render
from django.views.decorators.cache import never_cache
from django.views.decorators.csrf import csrf_exempt
from django.views.decorators.http import require_POST

from api.models import PaddleCheckoutIntent
from predictions.services.product_entitlements import PRO, ProductEntitlementService
from web.services.paddle_billing import (
    LIVE, SANDBOX, PortalUnavailable, checkout_environment,
    create_portal_url, portal_subscription, process_subscription_event,
    verify_signature, webhook_enabled,
)


@login_required(login_url="/account/login/")
@never_cache
def paddle_checkout(request):
    # Existing legacy flags cannot restart sales without explicit opt-in.
    if not getattr(settings, "MAGICSCORE_PUBLIC_CHECKOUT_ENABLED", False):
        return HttpResponse(status=404)
    environment = checkout_environment()
    if environment is None:
        return HttpResponse(status=404)
    if request.method != "GET":
        return HttpResponseNotAllowed(["GET"])
    if ProductEntitlementService.for_user(request.user).plan == PRO:
        return redirect("web:account")
    intent = PaddleCheckoutIntent.objects.create(
        user=request.user, environment=environment
    )
    prefix = "MAGICSCORE_PADDLE_LIVE_" if environment == LIVE else "MAGICSCORE_PADDLE_SANDBOX_"
    return render(request, "web/paddle_checkout.html", {
        "checkout_environment": environment,
        "checkout_config": {
            "environment": environment,
            "token": getattr(settings, prefix + "CLIENT_TOKEN"),
            "priceId": getattr(settings, prefix + "PRICE_ID"),
            "intent": str(intent.pk),
            "email": request.user.email or "",
        },
    })


def _signed_webhook(request, environment):
    if not webhook_enabled(environment):
        return HttpResponse(status=404)
    if len(request.body) > 262144:
        return HttpResponse(status=413)
    secret_name = (
        "MAGICSCORE_PADDLE_LIVE_WEBHOOK_SECRET" if environment == LIVE
        else "MAGICSCORE_PADDLE_SANDBOX_WEBHOOK_SECRET"
    )
    if not verify_signature(
        request.body, request.headers.get("Paddle-Signature", ""),
        getattr(settings, secret_name, ""),
    ):
        return HttpResponse(status=401)
    try:
        event = json.loads(request.body)
    except (ValueError, UnicodeDecodeError):
        return HttpResponse(status=400)
    if not isinstance(event, dict):
        return HttpResponse(status=400)
    result = process_subscription_event(event, environment=environment)
    if result == "invalid":
        return HttpResponse(status=400)
    if result == "disabled":
        return HttpResponse(status=404)
    return JsonResponse({"ok": True, "result": result})


@csrf_exempt
@require_POST
def paddle_webhook(request):
    """Existing Sandbox URL retained for backwards compatibility."""
    return _signed_webhook(request, SANDBOX)


@csrf_exempt
@require_POST
def paddle_live_webhook(request):
    """Separate Paddle Live destination and signing secret."""
    return _signed_webhook(request, LIVE)


@login_required(login_url="/account/login/")
@require_POST
@never_cache
def paddle_customer_portal(request):
    """POST+CSRF; only subscriptions belonging to authenticated user."""
    subscription = portal_subscription(request.user)
    if subscription is None:
        return HttpResponse(status=404)
    try:
        url = create_portal_url(subscription)
    except PortalUnavailable:
        return HttpResponse("Billing portal temporarily unavailable", status=503)
    response = redirect(url)
    response["Cache-Control"] = "no-store"
    return response
