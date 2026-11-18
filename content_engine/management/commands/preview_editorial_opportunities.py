"""Safe preview of approved content opportunities: no HTTP, writes or publishing."""

import json
from datetime import timedelta

from django.core.management.base import BaseCommand, CommandError
from django.utils import timezone

from content_engine.services.editorial_selection import (
    approved_tournament_priorities,
    select_editorial_opportunities,
)
from football.models import Match


class Command(BaseCommand):
    help = "Preview the editorial whitelist and ranked upcoming matches, read only."

    def add_arguments(self, parser):
        parser.add_argument("--hours", type=int, default=48)
        parser.add_argument("--limit", type=int, default=20)

    def handle(self, *args, **options):
        hours, limit = options["hours"], options["limit"]
        if not 1 <= hours <= 168 or not 1 <= limit <= 100:
            raise CommandError("--hours must be 1..168 and --limit 1..100.")
        now = timezone.now()
        try:
            priorities = approved_tournament_priorities()
            opportunities = select_editorial_opportunities(
                start_at=now,
                end_at=now + timedelta(hours=hours),
                now=now,
                limit=limit,
            )
        except Exception as exc:
            raise CommandError(
                "Editorial configuration or database selection failed."
            ) from exc
        matches = {
            m.pk: m for m in Match.objects.filter(
                pk__in=[o.match_id for o in opportunities]
            ).select_related("home_team", "away_team", "tournament")
        }
        result = {
            "provider_http": 0,
            "db_writes": 0,
            "allowed_tournament_count": len(priorities),
            "shortlist": [
                {
                    "match_id": o.match_id,
                    "fixture": (
                        f"{matches[o.match_id].home_team.name} - "
                        f"{matches[o.match_id].away_team.name}"
                    ),
                    "tournament": matches[o.match_id].tournament.name,
                    "tournament_id": matches[o.match_id].tournament_id,
                    "type": o.content_type.value,
                    "score": round(o.score, 4),
                    "kickoff": o.kickoff_at.isoformat(),
                }
                for o in opportunities
            ],
        }
        self.stdout.write(json.dumps(result, ensure_ascii=False, indent=2))
