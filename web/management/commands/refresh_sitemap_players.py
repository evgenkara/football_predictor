"""Refresh the public player sitemap snapshot from VPS product data.

HTTP=0, API quotas=0, DB writes=0. Only the snapshot file is replaced.
"""
from django.core.management.base import BaseCommand, CommandError

from web.seo_views import _published_native_player_ids
from web.services.sitemap_players_snapshot import write_player_ids_snapshot
from web.services.sitemap_focus import build_focus_cohorts
from web.services.sitemap_focus_snapshot import write_focus_snapshot


class Command(BaseCommand):
    help = "Build an atomic published-player sitemap snapshot on this host."

    def add_arguments(self, parser):
        parser.add_argument(
            "--focus-output", default=None,
            help="Override the focus snapshot path (default: shared VPS path).",
        )
        parser.add_argument(
            "--players-only", action="store_true",
            help="Refresh the complete player snapshot without focus cohorts.",
        )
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

        # Keep custom player-only verification calls backwards compatible.
        # An explicit focus path is required with a custom player output.
        if options["players_only"] or (options["output"] and not options["focus_output"]):
            return
        try:
            cohorts = build_focus_cohorts(ids)
            focus_path = write_focus_snapshot(cohorts, path=options["focus_output"])
        except (OSError, ValueError) as exc:
            raise CommandError(str(exc)) from exc
        self.stdout.write(self.style.SUCCESS(
            "FOCUS_SITEMAP=OK " + " ".join(
                f"{kind.upper()}={len(values)}" for kind, values in cohorts.items()
            ) + f" PATH={focus_path} HTTP=0 DB_WRITE=0"
        ))
