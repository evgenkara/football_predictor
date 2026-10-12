"""Read-only UTC capacity planner for the existing API-Football LIVE quota.

No external requests, no writes and no changes to per-consumer limits.
Forecasts use canonical linked kickoff times and a conservative 130-minute
match window. Real LIVE status overrides the forecast for active decisions.
"""
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from math import ceil

from django.db.models import Q

from football.models import ExternalMatchId, ExternalProvider

SLOT_MINUTES = 2
MATCH_WINDOW_MINUTES = 130
TERMINAL = frozenset({
    "finished", "cancelled", "postponed", "abandoned",
    "awarded", "walkover",
})


@dataclass(frozen=True)
class DayLoad:
    day: str
    fixtures: int
    peak_simultaneous: int
    busy_slots: int


@dataclass(frozen=True)
class CapacityPlan:
    today: DayLoad
    tomorrow: DayLoad
    projected_remaining_busy_slots: int
    remaining_calls: int
    heartbeat_minutes: int
    reserved_heartbeats: int
    details_allowed: bool


def _utc(value):
    if not isinstance(value, datetime) or value.utcoffset() is None:
        raise ValueError("Expected aware datetime")
    return value.astimezone(timezone.utc)


def _active_intervals(rows):
    for kickoff, status in rows:
        if kickoff is None or str(status or "").lower() in TERMINAL:
            continue
        start = _utc(kickoff)
        yield start, start + timedelta(minutes=MATCH_WINDOW_MINUTES)


def forecast_day(rows, day):
    """Count 2-minute slots with >=1 match and daily maximum concurrency."""
    midnight = datetime(day.year, day.month, day.day, tzinfo=timezone.utc)
    end = midnight + timedelta(days=1)
    window = timedelta(minutes=SLOT_MINUTES)
    slots = int(24 * 60 // SLOT_MINUTES)
    deltas = [0] * (slots + 1)
    fixtures = 0
    for start, finish in _active_intervals(rows):
        if start >= end or finish <= midnight:
            continue
        fixtures += int(midnight <= start < end)
        lo = max(0, int((max(start, midnight) - midnight).total_seconds() // window.total_seconds()))
        hi = min(slots, ceil((min(finish, end) - midnight).total_seconds() / window.total_seconds()))
        if lo < hi:
            deltas[lo] += 1
            deltas[hi] -= 1
    concurrent = 0
    peak = 0
    busy = 0
    for delta in deltas[:-1]:
        concurrent += delta
        peak = max(peak, concurrent)
        busy += int(concurrent > 0)
    return DayLoad(day.isoformat(), fixtures, peak, busy)


def _remaining_busy_slots(rows, now):
    """Projected 2-minute slots with at least one game before next UTC reset."""
    utc_now = _utc(now)
    midnight = datetime(
        utc_now.year, utc_now.month, utc_now.day, tzinfo=timezone.utc
    ) + timedelta(days=1)
    slot = timedelta(minutes=SLOT_MINUTES)
    count = ceil((midnight - utc_now).total_seconds() / slot.total_seconds())
    deltas = [0] * (count + 1)
    for start, finish in _active_intervals(rows):
        if start >= midnight or finish <= utc_now:
            continue
        lo = max(0, int((max(start, utc_now) - utc_now).total_seconds() // slot.total_seconds()))
        hi = min(count, ceil((min(finish, midnight) - utc_now).total_seconds() / slot.total_seconds()))
        if lo < hi:
            deltas[lo] += 1
            deltas[hi] -= 1
    busy = 0
    concurrent = 0
    for d in deltas[:-1]:
        concurrent += d
        busy += int(concurrent > 0)
    return busy


def plan_capacity(rows, *, now, used, daily_cap, live_now=0):
    """Reserve upcoming LIVE heartbeats before spending calls on details.

    If today's match windows will not fit in the fixed 650-call quota at a
    2-minute heartbeat, throttle the quiet period instead of consuming the
    future peak allowance. All decisions are bounded by the ledger separately.
    """
    utc_now = _utc(now)
    if type(used) is not int or type(daily_cap) is not int or used < 0 or daily_cap <= 0:
        raise ValueError("Invalid quota accounting")
    rows = tuple(rows)
    today = forecast_day(rows, utc_now.date())
    tomorrow = forecast_day(rows, utc_now.date() + timedelta(days=1))
    future = _remaining_busy_slots(rows, utc_now)
    # Protect still-LIVE matches whose kickoff was too old to appear in
    # today's bounded calendar query (extra time, provider delays).
    if live_now:
        future = max(future, 45)
    remaining = max(0, daily_cap - used)

    # Keep enough capacity for high-concurrency LIVE windows; lower activity
    # stretches can refresh at 4 or 6 minutes. Actual live=all remains one call.
    if remaining >= future + 12:
        interval = 2
    elif remaining >= ceil(future / 2) + 12:
        interval = 2 if live_now >= 20 else 4
    else:
        interval = 4 if live_now >= 20 else 6

    reserve = min(remaining, ceil(future * SLOT_MINUTES / interval))
    # Leave a small reconciliation buffer; never let detailed data exhaust
    # the projected main-score heartbeat allowance.
    details = remaining > reserve + 10
    return CapacityPlan(
        today=today,
        tomorrow=tomorrow,
        projected_remaining_busy_slots=future,
        remaining_calls=remaining,
        heartbeat_minutes=interval,
        reserved_heartbeats=reserve,
        details_allowed=details,
    )


def linked_fixture_rows(now):
    """One bounded local PostgreSQL read; includes today's and tomorrow's starts."""
    utc_now = _utc(now)
    today = utc_now.replace(hour=0, minute=0, second=0, microsecond=0)
    end = today + timedelta(days=2)
    return list(
        ExternalMatchId.objects.filter(
            provider=ExternalProvider.API_FOOTBALL,
            match__start_timestamp__gte=today - timedelta(hours=3),
            match__start_timestamp__lt=end,
        )
        .exclude(match__status__in=TERMINAL)
        .values_list("match__start_timestamp", "match__status")
    )
