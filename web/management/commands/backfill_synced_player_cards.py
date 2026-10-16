"""Offline materialization of real player cards from existing VPS product data."""
from django.core.management.base import BaseCommand
from web.services.synced_player_cards import backfill_synced_player_cards


class Command(BaseCommand):
    help = "Build real Player Center cards from saved v5 rosters and match XI; HTTP=0."

    def add_arguments(self, parser):
        parser.add_argument("--apply", action="store_true")

    def handle(self, *args, **options):
        result = backfill_synced_player_cards(apply=options["apply"])
        self.stdout.write(
            "SYNCED PLAYER CARDS: "
            + " ".join(f"{key}={value}" for key, value in result.items())
            + (" APPLIED" if options["apply"] else " DRY_RUN")
        )
