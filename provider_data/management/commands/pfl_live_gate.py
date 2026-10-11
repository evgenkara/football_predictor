from datetime import datetime, date, time, timedelta
from zoneinfo import ZoneInfo

from django.core.management.base import BaseCommand, CommandError
from provider_data.models import ProviderRawSnapshot

KYIV = ZoneInfo("Europe/Kyiv")
ENDPOINTS = (
    "/calendar-json/1",
    "/calendar-json/2a",
    "/calendar-json/2b",
)


class Command(BaseCommand):
    help = "Permit PFL collection during matchday polling windows"

    def handle(self, *args, **kwargs):
        now = datetime.now(KYIV)
        today = now.date()
        today_matches = []

        for endpoint in ENDPOINTS:
            payload = (
                ProviderRawSnapshot.objects
                .filter(
                    provider__slug="pfl_official",
                    endpoint=endpoint,
                )
                .order_by("-fetched_at", "-pk")
                .values_list("payload", flat=True)
                .first()
            )

            if not isinstance(payload, dict):
                raise CommandError(
                    f"Missing calendar: {endpoint}"
                )

            tours = payload.get("tours")
            if not isinstance(tours, list):
                raise CommandError(
                    f"Invalid calendar: {endpoint}"
                )

            for tour in tours:
                if not isinstance(tour, dict):
                    continue

                for match in tour.get("matches") or []:
                    if not isinstance(match, dict):
                        continue

                    try:
                        match_day = date.fromisoformat(
                            str(match.get("date"))
                        )
                    except (TypeError, ValueError):
                        continue

                    if match_day == today:
                        today_matches.append(match)

        if not today_matches:
            self.stdout.write("SKIP: no PFL matches today")
            return

        # Morning and late-evening baseline collection.
        if now.hour == 9 and now.minute < 10:
            self.stdout.write(
                f"ALLOW: morning, matches={len(today_matches)}"
            )
            return

        if now.hour == 23 and 30 <= now.minute < 40:
            self.stdout.write(
                f"ALLOW: evening, matches={len(today_matches)}"
            )
            return

        active = []
        unknown_time = []

        for match in today_matches:
            score = match.get("score") or {}

            if score.get("finished") is True:
                continue

            value = match.get("time")
            if not value:
                unknown_time.append(match)
                continue

            try:
                parts = str(value).split(":")
                clock = time(
                    hour=int(parts[0]),
                    minute=int(parts[1]),
                )
                kickoff = datetime.combine(
                    today, clock, tzinfo=KYIV
                )
            except (ValueError, IndexError, TypeError):
                unknown_time.append(match)
                continue

            if (
                kickoff - timedelta(minutes=15)
                <= now
                <= kickoff + timedelta(minutes=210)
            ):
                active.append(match)

        if active:
            self.stdout.write(
                f"ALLOW: in-play window, matches={len(active)}"
            )
            return

        if (
            unknown_time
            and 11 <= now.hour < 21
            and now.minute in (0, 30)
        ):
            self.stdout.write(
                f"ALLOW: unknown kickoff, matches={len(unknown_time)}"
            )
            return

        self.stdout.write(
            f"SKIP: no active window, "
            f"today={len(today_matches)}, "
            f"unknown={len(unknown_time)}"
        )
        return
