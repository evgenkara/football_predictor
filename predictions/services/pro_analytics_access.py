"""PRO Analytics 2.0: one server-side access decision for web and API.

Never infer completed status from a non-null score alone: a live match
already has a score. Access is recomputed for every request.
"""
from __future__ import annotations

from dataclasses import dataclass

from django.utils import timezone

from predictions.services.product_entitlements import (
    PRO, ProductEntitlementService,
)


FINAL_STATUSES = frozenset({"FT", "AET", "PEN", "FINISHED"})


@dataclass(frozen=True)
class ProAnalyticsAccess:
    state: str
    reason: str

    @property
    def allowed(self) -> bool:
        return self.state in {"PRO_ONLY", "PUBLIC"}

    @property
    def public(self) -> bool:
        return self.state == "PUBLIC"

    def as_dict(self) -> dict:
        return {"state": self.state, "reason": self.reason}


def final_result_confirmed(match, *, now=None) -> bool:
    """Only canonical final statuses with actual scores are public.

    A delayed/cancelled/stale live match must remain locked, even if its
    scheduled kickoff passed. A rescheduled snapshot is separately rejected
    by matching snapshot.kickoff to match.start_timestamp.
    """
    now = now or timezone.now()
    if (match.status or "").strip().upper() not in FINAL_STATUSES:
        return False
    if not match.start_timestamp or match.start_timestamp > now:
        return False
    return (
        type(match.home_score) is int and match.home_score >= 0
        and type(match.away_score) is int and match.away_score >= 0
    )


def pro_analytics_access(match, user, *, now=None) -> ProAnalyticsAccess:
    now = now or timezone.now()
    if final_result_confirmed(match, now=now):
        return ProAnalyticsAccess("PUBLIC", "FINAL_RESULT_CONFIRMED")

    if ProductEntitlementService.for_user(user, now=now).plan == PRO:
        return ProAnalyticsAccess("PRO_ONLY", "ACTIVE_PRO_ENTITLEMENT")

    return ProAnalyticsAccess("LOCKED", "PRO_REQUIRED")
