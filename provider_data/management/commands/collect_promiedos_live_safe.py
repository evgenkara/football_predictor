"""Permission-gated, quota-capped second LIVE fixture feed for Match Center.

No requests in preview mode. Production collection requires explicit opt-in,
active canonical fixture windows, enabled provider and a strict 48-call/day cap.
"""
import fcntl
import os
from datetime import datetime, timedelta, timezone as utc_timezone
from pathlib import Path
from zoneinfo import ZoneInfo

from django.conf import settings
from django.core.management import call_command
from django.core.management.base import BaseCommand, CommandError
from django.db.models import Q
from django.utils import timezone

from football.models import Match
from provider_data.models import Provider, ProviderFetchRun


ARGENTINA = ZoneInfo("America/Argentina/Buenos_Aires")
HARD_DAILY_CAP = 48


def plan_live_poll(*, now, active_count, used_today, last_poll, cap=HARD_DAILY_CAP):
    """Deterministic and side-effect-free scheduling decision."""
    if now.utcoffset() is None or type(active_count) is not int:
        raise ValueError("Aware clock and integer match count required")
    if type(used_today) is not int or used_today < 0:
        raise ValueError("Invalid attempt counter")
    if type(cap) is not int or not 1 <= cap <= HARD_DAILY_CAP:
        raise ValueError("Promiedos daily cap must be 1..48")
    if active_count <= 0:
        return "NO_ACTIVE_FIXTURES", 0
    if used_today >= cap:
        return "DAILY_CAP", 0
    interval = 6 if active_count >= 30 else 10 if active_count >= 5 else 20
    if last_poll is not None:
        if last_poll.utcoffset() is None:
            raise ValueError("Last observation is not timezone-aware")
        if now - last_poll < timedelta(minutes=interval):
            return "COOLDOWN", interval
    return "DUE", interval


class Command(BaseCommand):
    help = "Poll Promiedos LIVE board safely (default preview, --collect opt-in)."

    def add_arguments(self, parser):
        parser.add_argument(
            "--collect", action="store_true",
            help="Permit one bounded HTTP call after permission and quota gates.",
        )

    def handle(self, *args, **opts):
        if not opts["collect"]:
            self.stdout.write(
                "PROMIEDOS LIVE: PREVIEW ONLY; --collect and permission are required"
            )
            return
        if os.getenv("MAGICSCORE_PROMIEDOS_LIVE_ENABLED") != "1":
            self.stdout.write("PROMIEDOS LIVE: DISABLED (permission gate)")
            return

        provider = Provider.objects.filter(slug="promiedos", is_enabled=True).first()
        if provider is None:
            self.stdout.write("PROMIEDOS LIVE: provider disabled or unregistered")
            return

        cap_str = os.getenv("MAGICSCORE_PROMIEDOS_LIVE_DAILY_CAP", "48")
        try:
            cap = int(cap_str)
        except ValueError as exc:
            raise CommandError("Invalid Promiedos daily cap") from exc
        if not 1 <= cap <= HARD_DAILY_CAP:
            raise CommandError("Promiedos daily cap must be 1..48")

        base = Path(settings.BASE_DIR) / "logs"
        base.mkdir(parents=True, exist_ok=True)
        with (base / "promiedos_live_collection.lock").open("a") as lock:
            try:
                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                self.stdout.write("PROMIEDOS LIVE: another collector running")
                return

            now = timezone.now()
            window = (
                Match.objects
                .filter(
                    start_timestamp__gte=now - timedelta(hours=4),
                    start_timestamp__lte=now + timedelta(minutes=40),
                )
                .filter(
                    Q(status__iexact="live")
                    | Q(start_timestamp__gte=now - timedelta(minutes=10))
                )
                .exclude(status__in=(
                    "finished", "cancelled", "postponed", "abandoned",
                    "awarded", "walkover", "interrupted", "suspended",
                ))
                .values_list("start_timestamp", flat=True)
            )
            kickoffs = list(window[:1000])
            if not kickoffs:
                self.stdout.write("PROMIEDOS LIVE: no scheduled/LIVE fixtures")
                return

            # A provider-calendar day may differ from UTC and Kyiv dates.
            today = min(kickoffs).astimezone(ARGENTINA).date()
            utc_now = now.astimezone(utc_timezone.utc)
            midnight = datetime(
                utc_now.year, utc_now.month, utc_now.day,
                tzinfo=utc_timezone.utc,
            )
            attempts = ProviderFetchRun.objects.filter(
                provider=provider,
                capability="fixtures",
                started_at__gte=midnight,
                started_at__lte=now,
            )
            used = attempts.count()
            last = (
                ProviderFetchRun.objects.filter(
                    provider=provider,
                    capability="fixtures",
                    scope_key=f"date:{today.isoformat()}",
                )
                .order_by("-started_at", "-pk")
                .values_list("started_at", flat=True)
                .first()
            )
            decision, interval = plan_live_poll(
                now=now, active_count=len(kickoffs), used_today=used,
                last_poll=last, cap=cap,
            )
            if decision != "DUE":
                self.stdout.write(
                    "PROMIEDOS LIVE: %s active=%d used=%d/%d interval=%dm" % (
                        decision, len(kickoffs), used, cap, interval,
                    )
                )
                return
            self.stdout.write(
                "PROMIEDOS LIVE: POLL date=%s active=%d used=%d/%d interval=%dm" % (
                    today.isoformat(), len(kickoffs), used, cap, interval,
                )
            )
            # Existing collector records a ProviderFetchRun before HTTP,
            # preserves provider-native IDs, and stores full canonical RAW.
            call_command(
                "collect_promiedos",
                date=today.isoformat(),
                append_observations=True,
            )
