from datetime import datetime, timedelta, timezone as utc_timezone

from django.core.management.base import BaseCommand, CommandError
from django.utils import timezone

from predictions.services.product_sync import (
    build_live_delta_payload,
    write_product_payload,
)


class Command(BaseCommand):
    help = "Export bounded schema-5 Live Delta for existing Product Sync importer."

    def add_arguments(self, parser):
        parser.add_argument("--output", required=True)
        parser.add_argument("--since", help="ISO8601 UTC checkpoint, inclusive")
        parser.add_argument("--since-minutes", type=int, default=30)
        parser.add_argument("--match-ids", help="Explicit comma-separated IDs for repair")
        parser.add_argument("--past-hours", type=int, default=12)
        parser.add_argument("--future-hours", type=int, default=6)
        parser.add_argument("--max-matches", type=int, default=2000)

    def handle(self, *args, **options):
        now = timezone.now()
        if options["since"]:
            try:
                parsed = datetime.fromisoformat(options["since"].replace("Z", "+00:00"))
                if parsed.tzinfo is None:
                    raise ValueError("missing UTC offset")
                since = parsed.astimezone(utc_timezone.utc)
            except ValueError as exc:
                raise CommandError(f"Invalid --since: {exc}") from exc
        else:
            minutes = options["since_minutes"]
            if minutes <= 0:
                raise CommandError("--since-minutes must be positive")
            since = now - timedelta(minutes=minutes)
        explicit = None
        if options["match_ids"]:
            try:
                explicit = [int(x.strip()) for x in options["match_ids"].split(",")]
                if len(explicit) != len(set(explicit)):
                    raise ValueError("duplicate match IDs")
            except ValueError as exc:
                raise CommandError(f"Invalid --match-ids: {exc}") from exc
        payload = build_live_delta_payload(
            since=since,
            now=now,
            explicit_match_ids=explicit,
            past_hours=options["past_hours"],
            future_hours=options["future_hours"],
            max_matches=options["max_matches"],
        )
        write_product_payload(payload, options["output"])
        counts = {key: len(section["rows"]) for key, section in payload["sections"].items()}
        self.stdout.write(
            f"LIVE DELTA EXPORT: matches={counts['football.Match']} "
            f"raw={counts['football.RawMatchData']} "
            f"teams={counts['football.Team']} "
            f"generated_at={now.isoformat()}"
        )
