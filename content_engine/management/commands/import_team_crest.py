from django.core.management.base import BaseCommand, CommandError

from content_engine.assets.service import CrestIngestionError, register_team_crest
from football.models import Team


class Command(BaseCommand):
    help = "Register one licensed local raster crest for a canonical Team ID."

    def add_arguments(self, parser):
        parser.add_argument("--team-id", type=int, required=True)
        parser.add_argument("--file", required=True)
        parser.add_argument("--source-name", required=True)
        parser.add_argument("--source-reference", default="")
        parser.add_argument("--usage-approved", action="store_true")
        parser.add_argument("--replace", action="store_true")

    def handle(self, *args, **options):
        try:
            team = Team.objects.get(pk=options["team_id"])
        except Team.DoesNotExist as exc:
            raise CommandError("Canonical Team ID does not exist.") from exc
        try:
            asset = register_team_crest(
                team=team,
                source_path=options["file"],
                source_name=options["source_name"],
                source_reference=options["source_reference"],
                usage_approved=options["usage_approved"],
                replace=options["replace"],
            )
        except CrestIngestionError as exc:
            raise CommandError(str(exc)) from exc
        self.stdout.write(
            self.style.SUCCESS(
                f"Registered crest for canonical Team {team.pk}: {asset.artifact_sha256}"
            )
        )
