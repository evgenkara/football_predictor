"""Refresh the public player sitemap snapshot from VPS product data.

HTTP=0, API quotas=0, DB writes=0. Only the snapshot file is replaced.
"""
from django.core.management.base import BaseCommand, CommandError

from web.seo_views import _published_native_player_ids
from web.services.sitemap_players_snapshot import write_player_ids_snapshot


class Command(BaseCommand):
    help = "Build an atomic published-player sitemap snapshot on this host."

    def add_arguments(self, parser):
        parser.add_argument(
            "--output", default=None,
            help="Override the stable shared snapshot path.",
        )

    def handle(self, *args, **options):
        ids = _published_native_player_ids()
        try:
            path = write_player_ids_snapshot(ids, path=options["output"])
        except (OSError, ValueError) as exc:
            raise CommandError(str(exc)) from exc
        self.stdout.write(
            self.style.SUCCESS(
                f"SITEMAP_SNAPSHOT=OK PLAYER_IDS={len(ids)} PATH={path} "
                "HTTP=0 DB_WRITE=0"
            )
        )
