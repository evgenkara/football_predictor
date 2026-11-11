"""Central website/API forecast access policy.

Before verified FINAL: authenticated accounts (including FREE) and explicit
PRO grants can see analysis. Anonymous visitors stay locked. After verified
FINAL: anyone can view the frozen prediction. Never infer FINAL from time.
"""
from __future__ import annotations

from django.utils import timezone

from predictions.services.product_entitlements import ProductEntitlementService

FINAL_STATUSES = frozenset({"FT", "AET", "PEN", "FINISHED"})


def final_verified(match, *, now=None):
    now = now or timezone.now()
    return (
        (match.status or "").strip().upper() in FINAL_STATUSES
        and match.start_timestamp <= now
        and match.home_score is not None
        and match.away_score is not None
    )


def access_state(match, user=None, *, now=None, effective_plan=None):
    """PUBLIC, PRO, REGISTERED or LOCKED. Never infer PUBLIC from scoreboard.

    The provider snapshot also has to be valid for the current kickoff;
    callers MUST use product_prediction_queryset() for old predictions.
    """
    now = now or timezone.now()
    if final_verified(match, now=now):
        return "PUBLIC"
    # The product now grants free analytics to any logged-in account.
    # Keep PRO as the existing unlocked API state for old Android clients.
    if bool(getattr(user, "is_authenticated", False)):
        return "PRO"
    if effective_plan is None:
        effective_plan = ProductEntitlementService.for_user(user, now=now).plan
    if effective_plan == "pro":
        return "PRO"
    # A logged-in FREE account unlocks the same stored pre-match analytics.
    # Anonymous requests remain locked until verified full time.
    if bool(getattr(user, "is_authenticated", False)) and bool(
        getattr(user, "is_active", False)
    ):
        return "REGISTERED"
    return "LOCKED"


def can_view(match, user=None, *, now=None, effective_plan=None):
    return access_state(
        match, user, now=now, effective_plan=effective_plan,
    ) != "LOCKED"
