"""Central server-side PRO Analytics access policy shared by website and APIs.

Only explicit verified FINAL unlocks the *original* prediction to everyone.
Neither a guessed final score nor the fact kickoff is in the past is enough.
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
    """PUBLIC, PRO, or LOCKED. Never infer PUBLIC from current scoreboard.

    The provider snapshot also has to be valid for the current kickoff;
    callers MUST use product_prediction_queryset() for old predictions.
    """
    now = now or timezone.now()
    if final_verified(match, now=now):
        return "PUBLIC"
    # Retain legacy unlocked API state "PRO" for existing clients.
    if (getattr(user, "is_authenticated", False)
            and getattr(user, "is_active", True)):
        return "PRO"
    if effective_plan is None:
        effective_plan = ProductEntitlementService.for_user(user, now=now).plan
    if effective_plan == "pro":
        return "PRO"
    return "LOCKED"


def can_view(match, user=None, *, now=None, effective_plan=None):
    return access_state(
        match, user, now=now, effective_plan=effective_plan,
    ) != "LOCKED"
