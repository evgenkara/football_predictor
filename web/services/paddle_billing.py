"""Paddle Sandbox billing: verified, idempotent, fail-closed subscription projection.

No client callback is trusted to grant access. The only way to bind a Paddle
subscription to a user is a cryptographically random, server-created checkout
intent carried through Paddle custom_data in a signed webhook.
"""
from __future__ import annotations

import hashlib
import hmac
import time
import uuid

from django.conf import settings
from django.db import transaction
from django.utils import timezone
from django.utils.dateparse import parse_datetime

from api.models import PaddleBillingEvent, PaddleCheckoutIntent, PaddleSubscription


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


def sandbox_enabled():
    """Sandbox must NEVER be able to sell/grant access on production."""
    return bool(
        settings.DEBUG
        and getattr(settings, "MAGICSCORE_PADDLE_SANDBOX_ENABLED", False)
        and getattr(settings, "MAGICSCORE_PADDLE_SANDBOX_PRICE_ID", "")
    )


def checkout_enabled():
    return bool(
        sandbox_enabled()
        and getattr(settings, "MAGICSCORE_PADDLE_SANDBOX_CLIENT_TOKEN", "")
    )


def paid_pro_subscription(user, *, now=None):
    if not getattr(user, "is_authenticated", False) or not sandbox_enabled():
        return None
    now = now or timezone.now()
    return (
        PaddleSubscription.objects.filter(
            user=user,
            status="active",
            price_id=settings.MAGICSCORE_PADDLE_SANDBOX_PRICE_ID,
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


def process_subscription_event(event):
    """Process a verified Paddle event. Caller must verify HMAC first.

    Older out-of-order events never overwrite newer subscription state.
    Unknown subscriptions require a fresh server-issued intent and the exact
    configured price. Event IDs are unique and written transactionally.
    """
    # Paddle's webhook simulator uses ntfsimevt_ instead of evt_. Treat
    # these as signed connectivity tests only: HTTP 200, never any DB write
    # or subscription grant, even if simulated custom_data matches an intent.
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
    occurred_at = parse_datetime(event.get("occurred_at") or "")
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
        if subscription is None:
            if price_id != settings.MAGICSCORE_PADDLE_SANDBOX_PRICE_ID:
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
                .filter(id=intent_id)
                .first()
            )
            if not intent:
                return "ignored"
            if intent.claimed_subscription_id not in ("", subscription_id):
                return "ignored"
            subscription = PaddleSubscription.objects.create(
                user=intent.user,
                subscription_id=subscription_id,
                price_id=price_id,
            )
            intent.claimed_subscription_id = subscription_id
            intent.save(update_fields=["claimed_subscription_id"])
        if subscription.last_event_at is None or occurred_at >= subscription.last_event_at:
            period = data.get("current_billing_period") or {}
            ends = parse_datetime(period.get("ends_at") or "")
            if ends is not None and timezone.is_naive(ends):
                ends = None
            subscription.status = str(data.get("status") or "unknown")
            subscription.customer_id = str(data.get("customer_id") or "")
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
