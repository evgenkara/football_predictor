"""Post-FT public PFL tables for the web DB, not the paid API-Football key.

Use the existing official standings collectors; bounded by a 10-minute
systemd timer and the presence of a *canonical* recent finished match.
Other periods do not generate provider HTTP. No web request fetches PFL.
"""
from __future__ import annotations

from datetime import timedelta

from django.core.management.base import BaseCommand, CommandError
from django.utils import timezone
from football.models import Match
from web.templatetags.entity_names import ukrainian_division


def due_divisions(*, now=None):
    now = now or timezone.now()
    finished = Match.objects.filter(
        season__name__startswith="2026",
        status="finished",
        start_timestamp__gte=now - timedelta(hours=12),
        start_timestamp__lte=now,
        updated_at__gte=now - timedelta(hours=3),
    ).select_related("tournament").only(
        "tournament__name", "tournament__raw_data", "tournament__country_code",
    )
    return {
        division for match in finished
        if (division := ukrainian_division(match.tournament)) in (1, 2)
    }


class Command(BaseCommand):
    help = "Refresh official PFL First/Second standings only after verified FT."

    def add_arguments(self, parser):
        parser.add_argument("--apply", action="store_true")
        parser.add_argument("--timeout", type=int, default=12)

    def handle(self, *args, **options):
        now = timezone.now()
        if not 1 <= options["timeout"] <= 30:
            raise CommandError("Invalid PFL request timeout")
        due = due_divisions(now=now)
        self.stdout.write(f"PFL TABLES: due={sorted(due)}, HTTP=0 until apply")
        if not options["apply"] or not due:
            return
        from web.management.commands.refresh_pfl_first_standings import refresh as first
        from web.management.commands.refresh_pfl_second_standings import refresh as second

        failures = []
        if 1 in due:
            try:
                self.stdout.write("FIRST: " + repr(first(timeout=options["timeout"])))
            except CommandError as exc:
                failures.append("FIRST: " + str(exc))
        if 2 in due:
            try:
                self.stdout.write("SECOND: " + repr(second(timeout=options["timeout"])))
            except CommandError as exc:
                failures.append("SECOND: " + str(exc))
        if failures:
            raise CommandError("; ".join(failures))
