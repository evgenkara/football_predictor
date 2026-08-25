import json

from pathlib import Path

from django.core.management.base import BaseCommand

from football.models import (
    RawMatchData,
    ExternalMatchId,
    ExternalSeasonId,
    ExternalProvider,
)


class Command(BaseCommand):

    help = (
        "Import previously cached API-Football "
        "fixture statistics into RawMatchData"
    )

    def add_arguments(
        self,
        parser,
    ):

        parser.add_argument(
            "--cache-dir",
            default="cache/api_football",
        )

        parser.add_argument(
            "--season",
            default="140:2024",
        )

    def handle(
        self,
        *args,
        **options,
    ):

        cache_dir = Path(
            options["cache_dir"]
        )

        season_external_id = (
            options["season"]
        )

        provider = (
            ExternalProvider
            .API_FOOTBALL
        )

        external_season = (
            ExternalSeasonId.objects
            .select_related(
                "season"
            )
            .get(
                provider=provider,
                external_id=(
                    season_external_id
                ),
            )
        )

        season = (
            external_season.season
        )

        if not cache_dir.exists():

            raise RuntimeError(
                f"Cache directory "
                f"does not exist: "
                f"{cache_dir}"
            )

        scanned = 0
        statistics_files = 0
        linked = 0
        created = 0
        already_exists = 0
        empty = 0
        invalid = 0
        unlinked = 0

        for path in sorted(
            cache_dir.glob("*.json")
        ):

            scanned += 1

            try:

                with path.open(
                    "r",
                    encoding="utf-8",
                ) as file:

                    data = json.load(
                        file
                    )

            except (
                json.JSONDecodeError,
                OSError,
            ):

                invalid += 1
                continue

            # Audit cache stores the complete
            # API-Football response directly.
            endpoint = (
                data.get("get")
            )

            if endpoint != (
                "fixtures/statistics"
            ):
                continue

            statistics_files += 1

            parameters = (
                data.get(
                    "parameters",
                    {}
                )
            )

            fixture_id = (
                parameters.get(
                    "fixture"
                )
            )

            if fixture_id is None:

                invalid += 1
                continue

            fixture_id = str(
                fixture_id
            )

            response = (
                data.get(
                    "response",
                    []
                )
            )

            if not response:

                empty += 1
                continue

            link = (
                ExternalMatchId.objects
                .filter(
                    provider=provider,
                    external_id=fixture_id,
                    match__season=season,
                )
                .select_related(
                    "match"
                )
                .first()
            )

            # This is expected for the PL,
            # Serie A, Bundesliga and Ligue 1
            # audit files because those leagues
            # are not linked yet.
            if link is None:

                unlinked += 1
                continue

            linked += 1

            obj, was_created = (
                RawMatchData.objects
                .get_or_create(
                    match=link.match,
                    provider=provider,
                    data_type=(
                        RawMatchData
                        .DataType
                        .STATISTICS
                    ),
                    defaults={
                        "data":
                            data,
                    },
                )
            )

            if was_created:
                created += 1

                self.stdout.write(
                    self.style.SUCCESS(
                        f"IMPORTED "
                        f"{fixture_id} | "
                        f"{link.match}"
                    )
                )

            else:
                already_exists += 1

        total = (
            RawMatchData.objects
            .filter(
                provider=provider,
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
            "=" * 80
        )

        self.stdout.write(
            "AUDIT CACHE IMPORT"
        )

        self.stdout.write(
            "=" * 80
        )

        self.stdout.write(
            f"Files scanned:       {scanned}"
        )

        self.stdout.write(
            f"Statistics files:    "
            f"{statistics_files}"
        )

        self.stdout.write(
            f"Linked to LaLiga:    {linked}"
        )

        self.stdout.write(
            f"Created:             {created}"
        )

        self.stdout.write(
            f"Already existed:     "
            f"{already_exists}"
        )

        self.stdout.write(
            f"Unlinked other leagues: "
            f"{unlinked}"
        )

        self.stdout.write(
            f"Empty:               {empty}"
        )

        self.stdout.write(
            f"Invalid:             {invalid}"
        )

        self.stdout.write("")
        self.stdout.write(
            f"TOTAL STORED:        "
            f"{total}/380"
        )
