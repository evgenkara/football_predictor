from django.utils import timezone


FREE = "free"
PLUS = "plus"
PRO = "pro"


CAP_PREDICTIONS_LIMITED = "predictions_limited"
CAP_PREDICTIONS_ALL = "predictions_all"
CAP_RESULTS = "results"
CAP_MATCH_LINK = "match_link"

CAP_HIGH_CONFIDENCE = "high_confidence"
CAP_INSTANT_NOTIFICATIONS = "instant_notifications"
CAP_MATCH_PAGE_PLUS = "match_page_plus"

CAP_TOTALS = "totals"
CAP_BTTS = "btts"
CAP_MARKET_ODDS = "market_odds"
CAP_MARKET_EDGE = "market_edge"
CAP_VALUE_SIGNALS = "value_signals"
CAP_MATCH_PAGE_PRO = "match_page_pro"


PLAN_ENTITLEMENTS = {
    FREE: {
        CAP_PREDICTIONS_LIMITED,
        CAP_RESULTS,
        CAP_MATCH_LINK,
    },

    PLUS: {
        CAP_PREDICTIONS_LIMITED,
        CAP_RESULTS,
        CAP_MATCH_LINK,
        CAP_HIGH_CONFIDENCE,
        CAP_INSTANT_NOTIFICATIONS,
        CAP_MATCH_PAGE_PLUS,
    },

    PRO: {
        CAP_PREDICTIONS_LIMITED,
        CAP_PREDICTIONS_ALL,
        CAP_RESULTS,
        CAP_MATCH_LINK,
        CAP_HIGH_CONFIDENCE,
        CAP_INSTANT_NOTIFICATIONS,
        CAP_MATCH_PAGE_PLUS,
        CAP_TOTALS,
        CAP_BTTS,
        CAP_MARKET_ODDS,
        CAP_MARKET_EDGE,
        CAP_VALUE_SIGNALS,
        CAP_MATCH_PAGE_PRO,
    },
}


# Product policy. We can change this later without touching notifier code.
FREE_DAILY_PREDICTION_LIMIT = 3
PLUS_DAILY_PREDICTION_LIMIT = 10


def effective_plan(subscriber, now=None):
    """
    Return the subscriber's currently effective plan.

    An expired paid subscription automatically falls back to Free.
    A null expiration means no automatic expiration, useful for beta/promo
    access and manual testing.
    """
    now = now or timezone.now()

    if getattr(subscriber, "is_admin", False):
        return PRO

    plan = subscriber.plan or FREE

    if plan not in PLAN_ENTITLEMENTS:
        return FREE

    if (
        plan != FREE
        and subscriber.plan_expires_at is not None
        and subscriber.plan_expires_at <= now
    ):
        return FREE

    return plan


def daily_prediction_limit(subscriber, now=None):
    """
    Official Pick daily publication limit.

    FREE: 3/day
    PLUS: 10/day
    PRO/admin: unlimited
    """
    plan = effective_plan(
        subscriber,
        now=now,
    )

    if plan == FREE:
        return FREE_DAILY_PREDICTION_LIMIT

    if plan == PLUS:
        return PLUS_DAILY_PREDICTION_LIMIT

    return None


def entitlements_for(subscriber):
    return PLAN_ENTITLEMENTS[effective_plan(subscriber)]


def has_entitlement(subscriber, capability):
    return capability in entitlements_for(subscriber)


def is_paid(subscriber):
    return effective_plan(subscriber) in {PLUS, PRO}
