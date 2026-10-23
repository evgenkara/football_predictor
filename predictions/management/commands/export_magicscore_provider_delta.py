"""Export one idempotent HTTP-free provider archive delta via Product Sync v6."""
from django.core.management.base import BaseCommand, CommandError

from predictions.services.product_sync import (
    build_provider_archive_delta_payload,
    write_product_payload,
)
from provider_data.product_delivery import SECTION


class Command(BaseCommand):
    help = "Export bounded source-native provider JSON entities, no API HTTP."

    def add_arguments(self, parser):
        parser.add_argument("--output", required=True)
        parser.add_argument("--after-id", type=int, required=True)
        selector = parser.add_mutually_exclusive_group()
        selector.add_argument(
            "--player-only", action="store_true",
            help="Independent priority cursor for API-Football player history",
        )
        selector.add_argument(
            "--career-only", action="store_true",
            help="Dedicated cursor for saved pre-2025 player seasons and memberships",
        )
        selector.add_argument(
            "--provider", choices=(
                "api_football", "bsd_football", "goal_api",
                "jleague_official", "promiedos", "pfl_official",
                "beton_altenar", "the_odds_api", "propline",
            ), help="M2: independent fair-delivery cursor for one source",
        )

    def handle(self, *args, **options):
        if options["after_id"] < 0:
            raise CommandError("--after-id must be nonnegative")
        payload = build_provider_archive_delta_payload(
            after_id=options["after_id"],
            player_only=options["player_only"],
            career_only=options["career_only"],
            provider_slug=options["provider"],
        )
        write_product_payload(payload, options["output"])
        section = payload["sections"][SECTION]
        self.stdout.write(
            f"PROVIDER PRODUCT EXPORT: count={len(section['rows'])} "
            f"after={section['after_id']} through={section['through_id']} "
            f"has_more={int(section['has_more'])} HTTP=0"
        )
