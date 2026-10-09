import json

from django.core.management.base import BaseCommand, CommandError

from provider_data.services.coverage_audit import audit_replay_coverage


class Command(BaseCommand):
    help = "Read-only streaming estimate from stored RAW; never performs HTTP."

    def add_arguments(self, parser):
        parser.add_argument("--provider", required=True)
        parser.add_argument(
            "--capability",
            required=True,
            choices=("team_match_stats", "lineups", "events"),
        )
        parser.add_argument("--chunk-size", type=int, default=100)

    def handle(self, *args, **options):
        if options["chunk_size"] < 1 or options["chunk_size"] > 2000:
            raise CommandError("--chunk-size must be between 1 and 2000")
        try:
            result = audit_replay_coverage(
                provider_slug=options["provider"],
                capability=options["capability"],
                chunk_size=options["chunk_size"],
            )
        except KeyError as exc:
            raise CommandError(str(exc)) from exc
        self.stdout.write(json.dumps(result.as_dict(), indent=2))
