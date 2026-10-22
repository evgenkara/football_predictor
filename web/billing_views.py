"""Sandbox-only Checkout and signed Paddle webhook."""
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
    checkout_enabled,
    process_subscription_event,
    sandbox_enabled,
    verify_signature,
)


@login_required(login_url="/account/login/")
@never_cache
def paddle_checkout(request):
    if not checkout_enabled():
        return HttpResponse(status=404)
    if ProductEntitlementService.for_user(request.user).plan == PRO:
        return redirect("web:account")
    if request.method != "GET":
        return HttpResponseNotAllowed(["GET"])
    intent = PaddleCheckoutIntent.objects.create(user=request.user)
    return render(request, "web/paddle_checkout.html", {
        "checkout_config": {
            "token": settings.MAGICSCORE_PADDLE_SANDBOX_CLIENT_TOKEN,
            "priceId": settings.MAGICSCORE_PADDLE_SANDBOX_PRICE_ID,
            "intent": str(intent.pk),
            "email": request.user.email or "",
        },
    })


@csrf_exempt
@require_POST
def paddle_webhook(request):
    # Sandbox webhooks disabled by default, even if the URL is public.
    if not sandbox_enabled():
        return HttpResponse(status=404)
    if len(request.body) > 262144:
        return HttpResponse(status=413)
    secret = getattr(settings, "MAGICSCORE_PADDLE_SANDBOX_WEBHOOK_SECRET", "")
    if not verify_signature(
        request.body, request.headers.get("Paddle-Signature", ""), secret,
    ):
        return HttpResponse(status=401)
    try:
        event = json.loads(request.body)
    except (ValueError, UnicodeDecodeError):
        return HttpResponse(status=400)
    if not isinstance(event, dict):
        return HttpResponse(status=400)
    result = process_subscription_event(event)
    if result == "invalid":
        return HttpResponse(status=400)
    return JsonResponse({"ok": True, "result": result})
