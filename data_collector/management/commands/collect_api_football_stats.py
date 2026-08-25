from django.core.management.base import BaseCommand
from django.db import transaction

from data_collector.api_football.client import (
    ApiFootballClient,
    ApiFootballError,
)

from football.models import (
    Match,
    RawMatchData,
    ExternalMatchId,
    ExternalProvider,
)


class Command(BaseCommand):

    help = (
        "Collect API-Football fixture "
        "statistics for linked matches"
    )

    def add_arguments(
        self,
        parser,
    ):

        parser.add_argument(
            "--limit",
            type=int,
            default=40,
            help=(
                "Maximum number of API requests "
                "during this run"
            ),
        )

        parser.add_argument(
            "--season",
            default="140:2024",
            help=(
                "External API-Football "
                "season ID"
            ),
        )

    def handle(
        self,
        *args,
        **options,
    ):

        limit = options["limit"]

        season_external_id = (
            options["season"]
        )

        # ==========================================
        # FIND CANONICAL SEASON
        # ==========================================

        from football.models import (
            ExternalSeasonId,
        )

        external_season = (
            ExternalSeasonId.objects
            .select_related(
                "season"
            )
            .get(
                provider=(
                    ExternalProvider
                    .API_FOOTBALL
                ),
                external_id=(
                    season_external_id
                ),
            )
        )

        season = (
            external_season.season
        )

        # ==========================================
        # MATCHES LINKED TO API-FOOTBALL
        # ==========================================

        links = (
            ExternalMatchId.objects
            .filter(
                provider=(
                    ExternalProvider
                    .API_FOOTBALL
                ),
                match__season=season,
                match__status="finished",
            )
            .select_related(
                "match",
                "match__home_team",
                "match__away_team",
            )
            .order_by(
                "match__start_timestamp"
            )
        )

        total_linked = (
            links.count()
        )

        collected_ids = set(
            RawMatchData.objects
            .filter(
                provider=(
                    ExternalProvider
                    .API_FOOTBALL
                ),
                data_type=(
                    RawMatchData
                    .DataType
                    .STATISTICS
                ),
                match__season=season,
            )
            .values_list(
                "match_id",
                flat=True,
            )
        )

        pending = [
            link
            for link in links
            if (
                link.match_id
                not in collected_ids
            )
        ]

        self.stdout.write("")
        self.stdout.write(
            "=" * 90
        )

        self.stdout.write(
            "API-FOOTBALL STATISTICS COLLECTION"
        )

        self.stdout.write(
            "=" * 90
        )

        self.stdout.write(
            f"Season:        {season}"
        )

        self.stdout.write(
            f"Linked:        {total_linked}"
        )

        self.stdout.write(
            f"Already saved: {len(collected_ids)}"
        )

        self.stdout.write(
            f"Pending:       {len(pending)}"
        )

        self.stdout.write(
            f"Run limit:     {limit}"
        )

        if not pending:
            self.stdout.write(
                self.style.SUCCESS(
                    "Nothing to collect."
                )
            )
            return

        client = (
            ApiFootballClient()
        )

        saved = 0
        empty = 0
        failed = 0

        try:

            for link in pending[:limit]:

                match = (
                    link.match
                )

                fixture_id = (
                    link.external_id
                )

                self.stdout.write("")
                self.stdout.write(
                    f"{saved + empty + failed + 1:03d} | "
                    f"{fixture_id} | "
                    f"{match.home_team.name} - "
                    f"{match.away_team.name}"
                )

                try:

                    response = (
                        client
                        .get_fixture_statistics(
                            fixture_id
                        )
                    )

                except ApiFootballError as exc:

                    failed += 1

                    self.stdout.write(
                        self.style.ERROR(
                            f"  FAILED: {exc}"
                        )
                    )

                    continue

                blocks = (
                    response.get(
                        "response",
                        [],
                    )
                )

                if not blocks:

                    empty += 1

                    self.stdout.write(
                        self.style.WARNING(
                            "  EMPTY statistics"
                        )
                    )

                    continue

                # ----------------------------------
                # Atomic save
                # ----------------------------------

                with transaction.atomic():

                    obj, created = (
                        RawMatchData.objects
                        .update_or_create(
                            match=match,
                            provider=(
                                ExternalProvider
                                .API_FOOTBALL
                            ),
                            data_type=(
                                RawMatchData
                                .DataType
                                .STATISTICS
                            ),
                            defaults={
                                "data":
                                    response,
                            },
                        )
                    )

                saved += 1

                # ----------------------------------
                # Small xG diagnostic
                # ----------------------------------

                xg_values = []

                for block in blocks:

                    team_name = (
                        block
                        .get(
                            "team",
                            {},
                        )
                        .get("name")
                    )

                    stats = {
                        item.get("type"):
                            item.get("value")
                        for item
                        in block.get(
                            "statistics",
                            [],
                        )
                    }

                    xg_values.append(
                        (
                            team_name,
                            stats.get(
                                "expected_goals"
                            ),
                        )
                    )

                self.stdout.write(
                    self.style.SUCCESS(
                        f"  SAVED | "
                        f"xG={xg_values}"
                    )
                )

        finally:

            client.close()

        total_now = (
            RawMatchData.objects
            .filter(
                provider=(
                    ExternalProvider
                    .API_FOOTBALL
                ),
                data_type=(
                    RawMatchData
                    .DataType
                    .STATISTICS
                ),
                match__season=season,
            )
            .count()
        )

        self.stdout.write("")
        self.stdout.write(
            "=" * 90
        )

        self.stdout.write(
            "RESULT"
        )

        self.stdout.write(
            "=" * 90
        )

        self.stdout.write(
            f"Saved this run: {saved}"
        )

        self.stdout.write(
            f"Empty:          {empty}"
        )

        self.stdout.write(
            f"Failed:         {failed}"
        )

        self.stdout.write(
            f"Network calls:  "
            f"{client.request_count}"
        )

        self.stdout.write(
            f"Cache hits:     "
            f"{client.cache_hits}"
        )

        self.stdout.write(
            f"Total stored:   "
            f"{total_now}/{total_linked}"
        )
