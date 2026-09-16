import os
from datetime import datetime, timezone as dt_timezone

from django.utils import timezone

from predictions.models import (
    MagicscoreTelegramPayment,
    MagicscoreTelegramSubscriber,
    MagicscoreTelegramSubscription,
)


SUBSCRIPTION_PERIOD = 30 * 24 * 60 * 60
PAYLOAD_PREFIX = "magicscore-sub-v1"


def plan_price(plan):
    mapping = {
        MagicscoreTelegramSubscriber.Plan.PLUS: int(
            os.getenv("MAGICSCORE_PLUS_STARS", "0")
        ),
        MagicscoreTelegramSubscriber.Plan.PRO: int(
            os.getenv("MAGICSCORE_PRO_STARS", "0")
        ),
    }

    return mapping.get(plan, 0)


def make_payload(subscriber, plan, amount):
    return (
        f"{PAYLOAD_PREFIX}:"
        f"{subscriber.pk}:"
        f"{plan}:"
        f"{amount}"
    )


def parse_payload(payload):
    parts = (payload or "").split(":")

    if len(parts) != 4:
        return None

    prefix, subscriber_id, plan, amount = parts

    if prefix != PAYLOAD_PREFIX:
        return None

    if plan not in {
        MagicscoreTelegramSubscriber.Plan.PLUS,
        MagicscoreTelegramSubscriber.Plan.PRO,
    }:
        return None

    try:
        subscriber_id = int(subscriber_id)
        amount = int(amount)
    except (TypeError, ValueError):
        return None

    return {
        "subscriber_id": subscriber_id,
        "plan": plan,
        "amount": amount,
    }


def unix_to_datetime(value):
    if not value:
        return None

    return datetime.fromtimestamp(
        int(value),
        tz=dt_timezone.utc,
    )


def activate_payment(subscriber, payment):
    parsed = parse_payload(
        payment.get("invoice_payload")
    )

    if parsed is None:
        raise ValueError("Invalid Magicscore invoice payload")

    if parsed["subscriber_id"] != subscriber.pk:
        raise ValueError("Payment subscriber mismatch")

    if payment.get("currency") != "XTR":
        raise ValueError("Unexpected payment currency")

    if int(payment.get("total_amount", 0)) != parsed["amount"]:
        raise ValueError("Payment amount mismatch")

    expiration = unix_to_datetime(
        payment.get("subscription_expiration_date")
    )

    charge_id = payment["telegram_payment_charge_id"]

    MagicscoreTelegramPayment.objects.get_or_create(
        telegram_payment_charge_id=charge_id,
        defaults={
            "subscriber": subscriber,
            "plan": parsed["plan"],
            "stars_amount": parsed["amount"],
            "currency": "XTR",
            "invoice_payload": payment["invoice_payload"],
            "subscription_expiration_date": expiration,
            "is_recurring": bool(
                payment.get("is_recurring")
            ),
            "is_first_recurring": bool(
                payment.get("is_first_recurring")
            ),
        },
    )

    subscription, _ = (
        MagicscoreTelegramSubscription.objects
        .get_or_create(
            subscriber=subscriber,
            defaults={
                "plan": parsed["plan"],
                "stars_amount": parsed["amount"],
                "invoice_payload": payment["invoice_payload"],
            },
        )
    )

    subscription.plan = parsed["plan"]
    subscription.status = (
        MagicscoreTelegramSubscription.Status.ACTIVE
    )
    subscription.stars_amount = parsed["amount"]
    subscription.invoice_payload = payment["invoice_payload"]
    subscription.latest_charge_id = charge_id
    subscription.current_period_end = expiration
    subscription.auto_renew = True

    if (
        payment.get("is_first_recurring")
        or not subscription.initial_charge_id
    ):
        subscription.initial_charge_id = charge_id

    subscription.save()

    subscriber.plan = parsed["plan"]
    subscriber.plan_expires_at = expiration
    subscriber.save(
        update_fields=[
            "plan",
            "plan_expires_at",
            "last_seen_at",
        ]
    )

    return parsed["plan"], expiration
