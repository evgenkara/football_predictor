from django.core.management.base import BaseCommand

from football.models import (
    Team,
    Tournament,
    Season,
    Match,
    ExternalProvider,
    ExternalTeamId,
    ExternalTournamentId,
    ExternalSeasonId,
    ExternalMatchId,
)


class Command(BaseCommand):

    help = (
        "Backfill existing SofaScore IDs "
        "into provider-independent ID tables"
    )

    def handle(
        self,
        *args,
        **options,
    ):

        counters = {
            "teams": 0,
            "tournaments": 0,
            "seasons": 0,
            "matches": 0,
        }

        # ==========================================
        # TEAMS
        # ==========================================

        for obj in (
            Team.objects
            .exclude(
                sofascore_id__isnull=True
            )
            .iterator()
        ):

            _, created = (
                ExternalTeamId.objects
                .get_or_create(
                    team=obj,
                    provider=(
                        ExternalProvider
                        .SOFASCORE
                    ),
                    defaults={
                        "external_id":
                            str(
                                obj.sofascore_id
                            ),
                    },
                )
            )

            counters["teams"] += int(
                created
            )

        # ==========================================
        # TOURNAMENTS
        # ==========================================

        for obj in (
            Tournament.objects
            .exclude(
                sofascore_id__isnull=True
            )
            .iterator()
        ):

            _, created = (
                ExternalTournamentId.objects
                .get_or_create(
                    tournament=obj,
                    provider=(
                        ExternalProvider
                        .SOFASCORE
                    ),
                    defaults={
                        "external_id":
                            str(
                                obj.sofascore_id
                            ),
                    },
                )
            )

            counters[
                "tournaments"
            ] += int(created)

        # ==========================================
        # SEASONS
        # ==========================================

        for obj in (
            Season.objects
            .exclude(
                sofascore_id__isnull=True
            )
            .iterator()
        ):

            _, created = (
                ExternalSeasonId.objects
                .get_or_create(
                    season=obj,
                    provider=(
                        ExternalProvider
                        .SOFASCORE
                    ),
                    defaults={
                        "external_id":
                            str(
                                obj.sofascore_id
                            ),
                    },
                )
            )

            counters[
                "seasons"
            ] += int(created)

        # ==========================================
        # MATCHES
        # ==========================================

        for obj in (
            Match.objects
            .exclude(
                sofascore_id__isnull=True
            )
            .iterator(
                chunk_size=1000
            )
        ):

            _, created = (
                ExternalMatchId.objects
                .get_or_create(
                    match=obj,
                    provider=(
                        ExternalProvider
                        .SOFASCORE
                    ),
                    defaults={
                        "external_id":
                            str(
                                obj.sofascore_id
                            ),
                    },
                )
            )

            counters[
                "matches"
            ] += int(created)

        self.stdout.write("")
        self.stdout.write(
            "=" * 70
        )

        self.stdout.write(
            "EXTERNAL ID BACKFILL"
        )

        self.stdout.write(
            "=" * 70
        )

        for key, value in (
            counters.items()
        ):
            self.stdout.write(
                f"{key:15s} "
                f"created: {value}"
            )

        self.stdout.write("")
        self.stdout.write(
            "Done."
        )
