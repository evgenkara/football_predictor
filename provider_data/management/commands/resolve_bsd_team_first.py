"""Seed BSD club identity from saved BSD catalog and API-Football team IDs.

Preview by default, HTTP=0. --apply verifies all proof again under row
locking and updates ONLY BSD ProviderEntityLink(team), not matches, LIVE,
models, raw receipts, quotas or VPS Product Sync.
"""
from django.core.management.base import BaseCommand, CommandError

from provider_data.services.bsd_team_first_identity import (
    apply_team_first,
    team_first_candidates,
)


class Command(BaseCommand):
    help = "Team-first BSD/API-Football identity; HTTP=0; preview by default"

    def add_arguments(self, parser):
        parser.add_argument("--after-id", type=int, default=0)
        parser.add_argument("--limit", type=int, default=2000)
        parser.add_argument("--apply", action="store_true")

    def handle(self, *args, **options):
        try:
            counts, proposals = team_first_candidates(
                after_id=options["after_id"], limit=options["limit"],
            )
        except ValueError as exc:
            raise CommandError(str(exc)) from exc
        self.stdout.write("BSD TEAM FIRST: " + " ".join(
            f"{k}={v}" for k, v in sorted(counts.items())
        ))
        for row in proposals[:12]:
            self.stdout.write(
                "CANDIDATE: BSD=%s (%s) API=%s canonical=%s country=%s tournament=%s"
                % (
                    row["bsd_team_id"], row["bsd_name"],
                    row["api_football_team_id"], row["canonical_team_id"],
                    row["country"] or "-", row["canonical_tournament_id"] or "-",
                )
            )
        if not options["apply"]:
            self.stdout.write("PREVIEW=PASS HTTP=0 DB_WRITES=0")
            return
        result = apply_team_first(proposals)
        self.stdout.write("BSD TEAM FIRST APPLY: " + " ".join(
            f"{k}={v}" for k, v in sorted(result.items())
        ) + " HTTP_TO_PROVIDERS=0")
