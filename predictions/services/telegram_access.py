from predictions.services.product_entitlements import (
    CAP_BTTS,
    CAP_HIGH_CONFIDENCE,
    CAP_INSTANT_NOTIFICATIONS,
    CAP_MARKET_EDGE,
    CAP_MARKET_ODDS,
    CAP_MATCH_LINK,
    CAP_MATCH_PAGE_PLUS,
    CAP_MATCH_PAGE_PRO,
    CAP_PREDICTIONS_ALL,
    CAP_PREDICTIONS_LIMITED,
    CAP_RESULTS,
    CAP_TOTALS,
    CAP_VALUE_SIGNALS,
    FREE,
    PLAN_ENTITLEMENTS,
    PLUS,
    PRO,
    ProductEntitlementService,
)


# Product policy. We can change this later without touching notifier code.
FREE_DAILY_PREDICTION_LIMIT = 3
PLUS_DAILY_PREDICTION_LIMIT = 10


def effective_plan(subscriber, now=None):
    return ProductEntitlementService.effective_plan(subscriber, now=now)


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
    return ProductEntitlementService.has_feature(subscriber, capability)


def is_paid(subscriber):
    return effective_plan(subscriber) in {PLUS, PRO}
