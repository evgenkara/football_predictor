"""Paddle billing with strict Sandbox/Live isolation and fail-closed grants.

Only signed Paddle subscription webhooks may grant PRO. Browser callbacks,
portal links and unsigned events can never grant access. Live checkout stays
OFF unless explicitly enabled independently of Live webhooks and portal.
"""
from __future__ import annotations

import hashlib
import hmac
import json
import re
import time
import uuid
from urllib.error import HTTPError, URLError
from urllib.parse import urlsplit
from urllib.request import Request, urlopen

from django.conf import settings
from django.db import transaction
from django.utils import timezone
from django.utils.dateparse import parse_datetime

from api.models import PaddleBillingEvent, PaddleCheckoutIntent, PaddleSubscription

SANDBOX = "sandbox"
LIVE = "live"

SUBSCRIPTION_EVENTS = frozenset({
    "subscription.created",
    "subscription.updated",
    "subscription.activated",
    "subscription.canceled",
    "subscription.paused",
    "subscription.past_due",
    "subscription.resumed",
    "subscription.trialing",
})

_CUSTOMER_ID_RE = re.compile(r"^ctm_[a-z0-9]{26}$")
_SUBSCRIPTION_ID_RE = re.compile(r"^sub_[a-z0-9]{26}$")
def sandbox_enabled():
    """Sandbox cannot grant access when DEBUG is False."""
    return bool(
        settings.DEBUG
        and getattr(settings, "MAGICSCORE_PADDLE_SANDBOX_ENABLED", False)
        and getattr(settings, "MAGICSCORE_PADDLE_SANDBOX_PRICE_ID", "")
    )


def live_webhook_enabled():
    """Allows verified Live webhooks independently of the purchase switch."""
    return bool(
        not settings.DEBUG
        and getattr(settings, "MAGICSCORE_PADDLE_LIVE_WEBHOOK_ENABLED", False)
        and getattr(settings, "MAGICSCORE_PADDLE_LIVE_PRICE_ID", "")
        and getattr(settings, "MAGICSCORE_PADDLE_LIVE_WEBHOOK_SECRET", "")
        and getattr(settings, "MAGICSCORE_PADDLE_LIVE_PRICE_ID", "") != getattr(
            settings, "MAGICSCORE_PADDLE_SANDBOX_PRICE_ID", ""
        )
        and getattr(settings, "MAGICSCORE_PADDLE_LIVE_WEBHOOK_SECRET", "") != getattr(
            settings, "MAGICSCORE_PADDLE_SANDBOX_WEBHOOK_SECRET", ""
        )
    )


def live_checkout_enabled():
    return bool(
        live_webhook_enabled()
        and getattr(settings, "MAGICSCORE_PADDLE_LIVE_CHECKOUT_ENABLED", False)
        and str(getattr(settings, "MAGICSCORE_PADDLE_LIVE_CLIENT_TOKEN", "")).startswith("live_")
    )


def checkout_environment():
    if sandbox_enabled() and getattr(
        settings, "MAGICSCORE_PADDLE_SANDBOX_CLIENT_TOKEN", ""
    ):
        return SANDBOX
    if live_checkout_enabled():
        return LIVE
    return None


def checkout_enabled():
    return checkout_environment() is not None


def webhook_enabled(environment):
    if environment == SANDBOX:
        return sandbox_enabled() and bool(
            getattr(settings, "MAGICSCORE_PADDLE_SANDBOX_WEBHOOK_SECRET", "")
        )
    if environment == LIVE:
        return live_webhook_enabled()
    return False


def _configured_price(environment):
    if environment == SANDBOX:
        return getattr(settings, "MAGICSCORE_PADDLE_SANDBOX_PRICE_ID", "")
    if environment == LIVE:
        return getattr(settings, "MAGICSCORE_PADDLE_LIVE_PRICE_ID", "")
    return ""


def _access_environment():
    if sandbox_enabled():
        return SANDBOX
    if live_webhook_enabled():
        return LIVE
    return None


def paid_pro_subscription(user, *, now=None):
    if not getattr(user, "is_authenticated", False):
        return None
    environment = _access_environment()
    if environment is None:
        return None
    now = now or timezone.now()
    return (
        PaddleSubscription.objects.filter(
            user=user,
            environment=environment,
            status="active",
            price_id=_configured_price(environment),
            current_period_ends_at__gt=now,
        )
        .order_by("-current_period_ends_at")
        .first()
    )


def verify_signature(raw_body: bytes, signature: str, secret: str, *, now=None):
    if not signature or not secret:
        return False
    segments = [part.split("=", 1) for part in signature.split(";")]
    fields = {}
    signatures = []
    for segment in segments:
        if len(segment) != 2:
            return False
        key, value = (part.strip() for part in segment)
        if key == "ts":
            fields[key] = value
        elif key == "h1":
            signatures.append(value)
    try:
        ts = int(fields["ts"])
    except (KeyError, ValueError, TypeError):
        return False
    now = int(time.time() if now is None else now)
    if abs(now - ts) > 300 or not signatures:
        return False
    digest = hmac.new(
        secret.encode("utf-8"),
        str(ts).encode("ascii") + b":" + raw_body,
        hashlib.sha256,
    ).hexdigest()
    return any(hmac.compare_digest(digest, sig) for sig in signatures)


def _price_id(data):
    for item in data.get("items") or []:
        if not isinstance(item, dict):
            continue
        price = item.get("price") or {}
        if isinstance(price, dict) and price.get("id"):
            return str(price["id"])
    return ""


def process_subscription_event(event, *, environment=SANDBOX):
    """Process an already authenticated event; no browser-supplied user IDs.

    Existing records are never moved between billing environments. Event
    replays are idempotent; stale events never overwrite later state.
    """
    if not webhook_enabled(environment):
        return "disabled"
    event_id = event.get("event_id")
    if isinstance(event_id, str) and event_id.startswith("ntfsimevt_"):
        return "simulated"
    if event.get("event_type") not in SUBSCRIPTION_EVENTS:
        return "ignored"
    data = event.get("data")
    if not isinstance(data, dict):
        return "invalid"
    subscription_id = str(data.get("id") or "")
    event_id = str(event.get("event_id") or "")
    try:
        occurred_at = parse_datetime(event.get("occurred_at") or "")
    except (ValueError, TypeError):
        return "invalid"
    if not (
        subscription_id.startswith("sub_")
        and event_id.startswith("evt_")
        and occurred_at is not None
        and timezone.is_aware(occurred_at)
    ):
        return "invalid"
    price_id = _price_id(data)
    with transaction.atomic():
        if PaddleBillingEvent.objects.filter(event_id=event_id).exists():
            return "duplicate"
        subscription = (
            PaddleSubscription.objects.select_for_update()
            .filter(subscription_id=subscription_id)
            .first()
        )
        if subscription is not None and subscription.environment != environment:
            return "ignored"
        if subscription is None:
            if price_id != _configured_price(environment):
                return "ignored"
            custom_data = data.get("custom_data") or {}
            if not isinstance(custom_data, dict):
                return "ignored"
            intent_value = custom_data.get("magicscore_checkout_intent")
            try:
                intent_id = uuid.UUID(str(intent_value))
            except (ValueError, AttributeError, TypeError):
                return "ignored"
            intent = (
                PaddleCheckoutIntent.objects.select_for_update()
                .filter(id=intent_id, environment=environment)
                .first()
            )
            if not intent:
                return "ignored"
            if intent.claimed_subscription_id not in ("", subscription_id):
                return "ignored"
            subscription = PaddleSubscription.objects.create(
                user=intent.user,
                environment=environment,
                subscription_id=subscription_id,
                price_id=price_id,
            )
            intent.claimed_subscription_id = subscription_id
            intent.save(update_fields=["claimed_subscription_id"])
        customer_id = str(data.get("customer_id") or "")
        if (
            subscription.customer_id
            and customer_id
            and customer_id != subscription.customer_id
        ):
            return "ignored"
        if subscription.last_event_at is None or occurred_at >= subscription.last_event_at:
            period = data.get("current_billing_period") or {}
            if not isinstance(period, dict):
                period = {}
            try:
                ends = parse_datetime(period.get("ends_at") or "")
            except (ValueError, TypeError):
                ends = None
            if ends is not None and timezone.is_naive(ends):
                ends = None
            subscription.status = str(data.get("status") or "unknown")
            subscription.customer_id = customer_id or subscription.customer_id
            subscription.price_id = price_id
            subscription.current_period_ends_at = ends
            subscription.last_event_at = occurred_at
            subscription.save(update_fields=[
                "status", "customer_id", "price_id",
                "current_period_ends_at", "last_event_at", "updated_at",
            ])
        PaddleBillingEvent.objects.create(
            event_id=event_id,
            subscription=subscription,
            event_type=event["event_type"],
        )
    return "processed"


def portal_environment():
    if (
        sandbox_enabled()
        and getattr(settings, "MAGICSCORE_PADDLE_SANDBOX_PORTAL_ENABLED", False)
        and getattr(settings, "MAGICSCORE_PADDLE_SANDBOX_API_KEY", "")
    ):
        return SANDBOX
    if (
        live_webhook_enabled()
        and getattr(settings, "MAGICSCORE_PADDLE_LIVE_PORTAL_ENABLED", False)
        and getattr(settings, "MAGICSCORE_PADDLE_LIVE_API_KEY", "")
    ):
        return LIVE
    return None


def portal_subscription(user):
    environment = portal_environment()
    if not environment or not getattr(user, "is_authenticated", False):
        return None
    for subscription in PaddleSubscription.objects.filter(
        user=user, environment=environment
    ).order_by("-updated_at"):
        if (
            _CUSTOMER_ID_RE.fullmatch(subscription.customer_id or "")
            and _SUBSCRIPTION_ID_RE.fullmatch(subscription.subscription_id or "")
        ):
            return subscription
    return None


class PortalUnavailable(Exception):
    """Do not expose Paddle API credentials or raw provider errors."""


def create_portal_url(subscription):
    """Create a short-lived portal session; never cache or persist the URL."""
    environment = portal_environment()
    if environment is None or subscription.environment != environment:
        raise PortalUnavailable
    api_key = getattr(
        settings,
        "MAGICSCORE_PADDLE_LIVE_API_KEY" if environment == LIVE
        else "MAGICSCORE_PADDLE_SANDBOX_API_KEY",
        "",
    )
    if not (
        api_key
        and _CUSTOMER_ID_RE.fullmatch(subscription.customer_id or "")
        and _SUBSCRIPTION_ID_RE.fullmatch(subscription.subscription_id or "")
    ):
        raise PortalUnavailable

    base = "https://api.paddle.com" if environment == LIVE else "https://sandbox-api.paddle.com"
    body = json.dumps({"subscription_ids": [subscription.subscription_id]}).encode("utf-8")
    req = Request(
        base + "/customers/" + subscription.customer_id + "/portal-sessions",
        data=body,
        headers={
            "Authorization": "Bearer " + api_key,
            "Content-Type": "application/json",
            "Accept": "application/json",
        },
        method="POST",
    )
    try:
        with urlopen(req, timeout=8) as response:
            if response.status != 201:
                raise PortalUnavailable
            result = json.loads(response.read(65536))
    except (HTTPError, URLError, ValueError, TimeoutError, OSError) as exc:
        raise PortalUnavailable from exc
    try:
        url = result["data"]["urls"]["general"]["overview"]
        parts = urlsplit(url)
        if (
            parts.scheme != "https"
            or parts.hostname != (
                "customer-portal.paddle.com" if environment == LIVE
                else "sandbox-customer-portal.paddle.com"
            )
            or parts.username is not None
            or parts.password is not None
            or parts.port not in (None, 443)
            or not parts.path.startswith("/cpl_")
        ):
            raise PortalUnavailable
    except (KeyError, TypeError, ValueError, AttributeError) as exc:
        raise PortalUnavailable from exc
    return url
