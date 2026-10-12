"""Best-effort Telegram product events and read-only customer reporting."""
import logging
import re
from datetime import datetime, time, timedelta

from django.db.models import Count, Exists, OuterRef, Q
from django.utils import timezone

from predictions.models import (
    MagicscoreTelegramPayment, MagicscoreTelegramSubscriber,
    MagicscoreTelegramSubscription, MagicscoreTelegramUserEvent,
)

logger = logging.getLogger(__name__)
ACTIVITY_EVENTS = {"bot_started", "predictions_opened", "prediction_opened", "upgrade_opened", "news_channel_clicked"}
FUNNEL = ("bot_started", "onboarding_completed", "predictions_opened", "trial_started", "subscription_started")


def parse_start_parameter(text):
    """Telegram payloads are short opaque identifiers; keep one generic token."""
    parts = (text or "").split()
    if len(parts) != 2 or not re.fullmatch(r"/start(?:@[A-Za-z0-9_]+)?", parts[0], re.I):
        return ""
    return parts[1] if re.fullmatch(r"[A-Za-z0-9_-]{1,64}", parts[1]) else ""


def split_attribution(parameter):
    """Optional source--campaign payload; plain identifiers are sources."""
    if "--" in parameter:
        return tuple(parameter.split("--", 1))
    return parameter, ""


def record_event(subscriber, event_type, *, source="", campaign="", metadata=None):
    if subscriber is None or subscriber.pk == 2 or subscriber.is_admin:
        return
    try:
        MagicscoreTelegramUserEvent.objects.create(
            subscriber=subscriber, event_type=event_type,
            source=source or subscriber.acquisition_source,
            campaign=campaign or subscriber.acquisition_campaign,
            metadata=metadata or {},
        )
    except Exception:
        logger.warning("Telegram analytics event persistence failed")


def mark_subscriber_reachable(subscriber):
    _set_reachability(subscriber, True)


def mark_subscriber_unreachable(subscriber):
    _set_reachability(subscriber, False)


def _set_reachability(subscriber, reachable):
    if subscriber is None or subscriber.is_reachable is reachable:
        return
    previous = subscriber.is_reachable
    try:
        changed = MagicscoreTelegramSubscriber.objects.filter(pk=subscriber.pk).exclude(
            is_reachable=reachable,
        ).update(is_reachable=reachable)
        if changed:
            subscriber.is_reachable = reachable
            if reachable and previous is False:
                record_event(subscriber, "bot_unblocked")
            elif not reachable:
                record_event(subscriber, "bot_blocked")
    except Exception:
        logger.warning("Telegram reachability persistence failed")


def is_definitive_unreachable(error):
    """Only Telegram's explicit private-chat forbidden responses are definitive."""
    value = str(error).lower()
    return "403" in value and any(reason in value for reason in (
        "bot was blocked by the user", "user is deactivated",
        "bot can't initiate conversation with a user",
    ))


def customers():
    return MagicscoreTelegramSubscriber.objects.exclude(pk=2).filter(is_admin=False)


def _now(now=None):
    return now or timezone.now()


def _day_start(now):
    return timezone.make_aware(datetime.combine(timezone.localtime(now).date(), time.min))


def _active_ids(since):
    return MagicscoreTelegramUserEvent.objects.filter(
        event_type__in=ACTIVITY_EVENTS, created_at__gte=since,
    ).values("subscriber_id")


def _plans(qs, now):
    paid = MagicscoreTelegramPayment.objects.filter(subscriber_id=OuterRef("pk"))
    rows = qs.annotate(has_payment=Exists(paid))
    valid = Q(plan_expires_at__isnull=True) | Q(plan_expires_at__gt=now)
    plus = rows.filter(plan="plus").filter(valid)
    pro = rows.filter(plan="pro").filter(valid)
    trial = plus.filter(has_payment=False, plan_expires_at__isnull=False).count()
    plus_paid = plus.count() - trial
    pro_count = pro.count()
    return {"FREE": qs.count() - trial - plus_paid - pro_count,
            "PLUS trial/promo": trial, "PLUS": plus_paid, "PRO": pro_count}


def stats(now=None):
    now = _now(now)
    qs = customers()
    today = _day_start(now)
    events = MagicscoreTelegramUserEvent.objects.filter(subscriber__in=qs)
    active = lambda since: events.filter(event_type__in=ACTIVITY_EVENTS, created_at__gte=since).values("subscriber_id").distinct().count()
    plans = _plans(qs, now)
    paid = qs.filter(stars_payments__isnull=False).distinct().count()
    return ("📊 Magicscore users\n"
            f"USERS  total {qs.count()} · reachable {qs.filter(is_reachable=True).count()} · blocked {qs.filter(is_reachable=False).count()} · unknown {qs.filter(is_reachable__isnull=True).count()}\n"
            f"GROWTH  today {qs.filter(subscribed_at__gte=today).count()} · 7d {qs.filter(subscribed_at__gte=today-timedelta(days=6)).count()} · 30d {qs.filter(subscribed_at__gte=today-timedelta(days=29)).count()}\n"
            f"ACTIVITY  DAU {active(today)} · WAU {active(now-timedelta(days=7))} · MAU {active(now-timedelta(days=30))}\n"
            f"PLANS  FREE {plans['FREE']} · PLUS trial/promo {plans['PLUS trial/promo']} · PLUS {plans['PLUS']} · PRO {plans['PRO']}\n"
            f"CONVERSION  ever paid {paid}/{qs.count()} ({_pct(paid, qs.count())}) · start→prediction N/A")


def _pct(n, d):
    return f"{n / d * 100:.1f}%" if d else "N/A"


def growth(now=None):
    now = _now(now)
    day = _day_start(now)
    qs = customers()
    count = lambda start, end: qs.filter(subscribed_at__gte=start, subscribed_at__lt=end).count()
    today = count(day, day + timedelta(days=1))
    yesterday = count(day-timedelta(days=1), day)
    recent = count(day-timedelta(days=6), day+timedelta(days=1))
    previous = count(day-timedelta(days=13), day-timedelta(days=6))
    thirty = count(day-timedelta(days=29), day+timedelta(days=1))
    change = lambda a, b: f"{(a-b)/b*100:+.1f}%" if b else "N/A"
    return (f"📈 Growth\nToday {today} · yesterday {yesterday} ({change(today, yesterday)})\n"
            f"7 days {recent} · previous 7 days {previous} ({change(recent, previous)})\n30 days {thirty}")


def plans(now=None):
    now = _now(now)
    qs = customers()
    rows = _plans(qs, now)
    expired = qs.filter(plan__in=["plus", "pro"], plan_expires_at__lte=now).count()
    expired_stars = MagicscoreTelegramSubscription.objects.filter(subscriber__in=qs, status="expired").count()
    return ("💎 Plans\n" + "\n".join(f"{k}: {v}" for k, v in rows.items())
            + f"\nExpired access: {expired}\nExpired Stars subscriptions: {expired_stars}")


def activity(now=None):
    now = _now(now)
    qs = customers()
    events = MagicscoreTelegramUserEvent.objects.filter(subscriber__in=qs, event_type__in=ACTIVITY_EVENTS)
    count = lambda since: events.filter(created_at__gte=since).values("subscriber_id").distinct().count()
    return (f"⚡ Activity\nDAU (local calendar day): {count(_day_start(now))}\n"
            f"WAU (rolling 7d): {count(now-timedelta(days=7))}\n"
            f"MAU (rolling 30d): {count(now-timedelta(days=30))}")


def funnel():
    qs = customers()
    events = MagicscoreTelegramUserEvent.objects.filter(subscriber__in=qs)
    instrumented = {"bot_started", "trial_started", "subscription_started"}
    counts = {name: events.filter(event_type=name).values("subscriber_id").distinct().count() for name in instrumented}
    first = counts[FUNNEL[0]]
    lines = ["🔽 Funnel (unique users with each event; since tracking began)"]
    previous = None
    for name in FUNNEL:
        if name not in instrumented:
            lines.append(f"{name}: N/A · previous N/A · start N/A")
            previous = None
            continue
        count = counts[name]
        lines.append(f"{name}: {count} · previous {_pct(count, previous) if previous is not None else 'N/A'} · start {_pct(count, first)}")
        previous = count
    lines.append("Stages are event totals, not a strict ordered cohort. Missing historic events are not inferred.")
    return "\n".join(lines)


def sources(now=None):
    now = _now(now)
    qs = customers().annotate(
        active_7d=Exists(MagicscoreTelegramUserEvent.objects.filter(
            subscriber_id=OuterRef("pk"), event_type__in=ACTIVITY_EVENTS,
            created_at__gte=now-timedelta(days=7))),
        has_payment=Exists(MagicscoreTelegramPayment.objects.filter(subscriber_id=OuterRef("pk"))),
    )
    buckets = {}
    for row in qs.values("acquisition_source", "active_7d", "has_payment", "plan", "plan_expires_at"):
        name = row["acquisition_source"] or "organic/unknown"
        item = buckets.setdefault(name, {"users": 0, "active": 0, "trial": 0, "paid": 0})
        item["users"] += 1
        item["active"] += int(row["active_7d"])
        item["paid"] += int(row["has_payment"])
        item["trial"] += int(row["plan"] == "plus" and not row["has_payment"] and row["plan_expires_at"] is not None and row["plan_expires_at"] > now)
    lines = ["🔗 Sources", "source | starts/users | active_7d | trial/promo | paid"]
    for name, values in sorted(buckets.items(), key=lambda pair: (-pair[1]["users"], pair[0])):
        lines.append(f"{name} | {values['users']} | {values['active']} | {values['trial']} | {values['paid']}")
    return "\n".join(lines)
