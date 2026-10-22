from __future__ import annotations

from dataclasses import dataclass, replace

from django.core.exceptions import ObjectDoesNotExist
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
CAP_OFFICIAL_PICKS = "official_picks"

PLAN_ENTITLEMENTS = {
    FREE: {
        CAP_PREDICTIONS_LIMITED,
        CAP_RESULTS,
        CAP_MATCH_LINK,
        CAP_OFFICIAL_PICKS,
    },
    PLUS: {
        CAP_PREDICTIONS_LIMITED,
        CAP_RESULTS,
        CAP_MATCH_LINK,
        CAP_HIGH_CONFIDENCE,
        CAP_INSTANT_NOTIFICATIONS,
        CAP_MATCH_PAGE_PLUS,
        CAP_OFFICIAL_PICKS,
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
        CAP_OFFICIAL_PICKS,
    },
}

PRODUCT_FEATURES = (
    CAP_OFFICIAL_PICKS,
    CAP_HIGH_CONFIDENCE,
    CAP_INSTANT_NOTIFICATIONS,
    CAP_TOTALS,
    CAP_BTTS,
    CAP_MARKET_ODDS,
    CAP_MARKET_EDGE,
    CAP_VALUE_SIGNALS,
)


@dataclass(frozen=True)
class ProductEntitlement:
    plan: str
    is_trial: bool
    trial_ends_at: object
    subscription_status: str
    renews_at: object
    features: dict[str, bool]
    is_admin: bool

    def as_dict(self):
        return {
            "plan": self.plan.upper(),
            "is_trial": self.is_trial,
            "trial_ends_at": _iso(self.trial_ends_at),
            "subscription_status": self.subscription_status,
            "renews_at": _iso(self.renews_at),
            "features": dict(self.features),
            "is_admin": self.is_admin,
        }


def _iso(value):
    return value.isoformat() if value is not None else None


class ProductEntitlementService:
    """Resolve cross-channel access from the existing Telegram source."""

    @classmethod
    def effective_plan(cls, subscriber, *, now=None):
        now = now or timezone.now()
        if subscriber is None:
            return FREE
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

    @classmethod
    def for_user(cls, user, *, now=None):
        from web.services.paddle_billing import paid_pro_subscription

        try:
            account = user.product_account
        except (AttributeError, ObjectDoesNotExist):
            account = None
        entitlement = cls.for_subscriber(
            account.telegram_subscriber if account else None, now=now,
        )
        paddle_paid = paid_pro_subscription(user, now=now)
        if (account and account.manual_pro_access) or paddle_paid:
            # Explicit internal grant; do not edit billing or Telegram data.
            return replace(
                entitlement,
                plan=PRO,
                is_trial=False,
                trial_ends_at=None,
                subscription_status=(
                    "admin" if entitlement.is_admin else "active"
                ),
                renews_at=(
                    paddle_paid.current_period_ends_at if paddle_paid else None
                ),
                features={
                    feature: feature in PLAN_ENTITLEMENTS[PRO]
                    for feature in PRODUCT_FEATURES
                },
                # Manual PRO access is not a Django/Telegram admin grant.
                is_admin=entitlement.is_admin,
            )
        return entitlement

    @classmethod
    def for_subscriber(cls, subscriber, *, now=None):
        now = now or timezone.now()
        plan = cls.effective_plan(subscriber, now=now)
        is_admin = bool(subscriber and subscriber.is_admin)
        stored_plan = subscriber.plan if subscriber is not None else FREE
        expires_at = (
            subscriber.plan_expires_at if subscriber is not None else None
        )

        subscription = None
        if subscriber is not None:
            try:
                subscription = subscriber.stars_subscription
            except (AttributeError, ObjectDoesNotExist):
                subscription = None
            if subscription is not None and subscription.plan != stored_plan:
                # A PLUS -> PRO one-time upgrade intentionally leaves the
                # canceled PLUS recurring record as payment history.
                subscription = None

        has_payment = bool(
            subscriber is not None
            and subscriber.pk is not None
            and subscriber.stars_payments.exists()
        )
        is_trial = bool(
            not is_admin
            and plan == PLUS
            and expires_at is not None
            and not has_payment
            and subscription is None
        )

        if is_admin:
            status = "admin"
        elif is_trial:
            status = "trial"
        elif (
            plan == FREE
            and stored_plan in {PLUS, PRO}
            and expires_at is not None
            and expires_at <= now
        ):
            status = "expired"
        elif subscription is not None:
            status = subscription.status
        elif plan == FREE:
            status = "free"
        else:
            status = "active"

        renews_at = None
        if (
            subscription is not None
            and subscription.auto_renew
            and subscription.status == "active"
        ):
            renews_at = subscription.current_period_end

        allowed = PLAN_ENTITLEMENTS[plan]
        return ProductEntitlement(
            plan=plan,
            is_trial=is_trial,
            trial_ends_at=expires_at if is_trial else None,
            subscription_status=status,
            renews_at=renews_at,
            features={name: name in allowed for name in PRODUCT_FEATURES},
            is_admin=is_admin,
        )

    @classmethod
    def has_feature(cls, subscriber, feature, *, now=None):
        plan = cls.effective_plan(subscriber, now=now)
        return feature in PLAN_ENTITLEMENTS[plan]
