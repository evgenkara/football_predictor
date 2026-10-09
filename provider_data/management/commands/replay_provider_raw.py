import json

from django.core.management.base import BaseCommand, CommandError

from provider_data.models import ProviderCapabilityCode
from provider_data.services.replay import RawReplayService


class Command(BaseCommand):
    help = "Replay stored provider RAW through a versioned normalizer; no HTTP."

    def add_arguments(self, parser):
        parser.add_argument("--provider", required=True)
        parser.add_argument("--capability", required=True, choices=ProviderCapabilityCode.values)
        parser.add_argument("--version")
        parser.add_argument("--after-id", type=int, default=0)
        parser.add_argument("--limit", type=int)
        parser.add_argument("--chunk-size", type=int, default=500)
        parser.add_argument("--commit", action="store_true")

    def handle(self, *args, **options):
        if options["chunk_size"] < 1 or options["chunk_size"] > 10000:
            raise CommandError("--chunk-size must be between 1 and 10000")
        try:
            result = RawReplayService().replay(
                provider_slug=options["provider"],
                capability=options["capability"],
                version=options["version"],
                after_id=options["after_id"],
                limit=options["limit"],
                chunk_size=options["chunk_size"],
                commit=options["commit"],
            )
        except KeyError as exc:
            raise CommandError(str(exc)) from exc
        self.stdout.write(json.dumps({
            "dry_run": not options["commit"],
            "scanned": result.scanned,
            "accepted_snapshots": result.accepted,
            "rejected_snapshots": result.rejected,
            "skipped_snapshots": result.skipped,
            "errors": result.errors,
            "checkpoint": result.last_snapshot_id,
        }, indent=2))
