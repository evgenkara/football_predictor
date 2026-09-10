from datetime import timedelta

from data_collector.api_football.quota import QuotaPaused

from django.core.management.base import (
    BaseCommand,
)

from django.utils import timezone

from data_collector.api_football.client import (
    ApiFootballClient,
)

from football.models import (
    ExternalProvider,
    ExternalMatchId,
    ExternalSeasonId,
)

from predictions.models import (
    ApiFootballPredictionSnapshot,
)


PROVIDER = ExternalProvider.API_FOOTBALL

SNAPSHOT_LABEL = (
    ApiFootballPredictionSnapshot
    .SnapshotLabel
    .T24
)


def percent_to_float(
    value,
):
    if value is None:
        return None

    if isinstance(value, str):
        value = (
            value
            .replace("%", "")
            .strip()
        )

    if value == "":
        return None

    try:
        return float(value) / 100.0
    except (TypeError, ValueError):
        return None


def number_to_float(
    value,
):
    if value is None:
        return None

    if isinstance(value, str):
        value = value.strip()

    if value == "":
        return None

    try:
        return float(value)
    except (TypeError, ValueError):
        return None


class Command(BaseCommand):

    help = (
        "Capture prospective API-Football "
        "prediction snapshots around T-24h."
    )

    def add_arguments(
        self,
        parser,
    ):

        parser.add_argument(
            "--hours-min",
            type=float,
            default=6.0,
        )

        parser.add_argument(
            "--hours-max",
            type=float,
            default=30.0,
        )

        parser.add_argument(
            "--max-requests",
            type=int,
            default=1000,
        )

        parser.add_argument(
            "--request-interval",
            type=float,
            default=0.25,
        )

        parser.add_argument(
            "--daily-reserve",
            type=int,
            default=500,
        )

    def handle(
        self,
        *args,
        **options,
    ):

        now = timezone.now()

        min_time = (
            now
            + timedelta(
                hours=options["hours_min"]
            )
        )

        max_time = (
            now
            + timedelta(
                hours=options["hours_max"]
            )
        )

        max_requests = (
            options["max_requests"]
        )

        daily_reserve = (
            options["daily_reserve"]
        )

        client = ApiFootballClient(
            min_request_interval=(
                options["request_interval"]
            )
        )

        client.daily_reserve = daily_reserve
        remaining = None
        created = 0
        available = 0
        empty = 0
        skipped_existing = 0
        skipped_coverage = 0
        failed = 0

        try:

            # ==================================================
            # 1. Coverage inventory
            #
            # One API request gives us all league/season
            # prediction coverage, preventing thousands of
            # pointless /predictions calls.
            # ==================================================

            leagues_data = client.get(
                "leagues",
                {},
                use_cache=False,
            )

            prediction_coverage = set()

            for item in (
                leagues_data.get(
                    "response"
                )
                or []
            ):

                league = (
                    item.get("league")
                    or {}
                )

                league_id = (
                    league.get("id")
                )

                if league_id is None:
                    continue

                for season in (
                    item.get("seasons")
                    or []
                ):

                    coverage = (
                        season.get("coverage")
                        or {}
                    )

                    if not coverage.get(
                        "predictions",
                        False,
                    ):
                        continue

                    year = (
                        season.get("year")
                    )

                    if year is None:
                        continue

                    prediction_coverage.add(
                        (
                            str(league_id),
                            str(year),
                        )
                    )

            self.stdout.write(
                "Prediction-enabled "
                "league/seasons: "
                f"{len(prediction_coverage)}"
            )

            # ==================================================
            # 2. Upcoming API-Football fixtures
            # ==================================================

            links = (
                ExternalMatchId.objects
                .filter(
                    provider=PROVIDER,

                    match__start_timestamp__gte=(
                        min_time
                    ),

                    match__start_timestamp__lte=(
                        max_time
                    ),
                )
                .select_related(
                    "match",
                    "match__season",
                    "match__home_team",
                    "match__away_team",
                    "match__tournament",
                )
                .order_by(
                    "match__start_timestamp"
                )
            )

            self.stdout.write(
                f"T-24 candidates: "
                f"{links.count()}"
            )

            for link in links:

                # ----------------------------------------------
                # Request budget
                # ----------------------------------------------

                if (
                    client.request_count
                    >= max_requests
                ):
                    self.stdout.write(
                        "Prediction request "
                        "budget reached."
                    )
                    break

                remaining = getattr(
                    client,
                    "daily_remaining",
                    None,
                )

                if (
                    remaining is not None
                    and remaining
                    <= daily_reserve
                ):
                    self.stdout.write(
                        "Daily reserve reached: "
                        f"{remaining}"
                    )
                    break

                match = link.match

                # ----------------------------------------------
                # Snapshot already captured
                # ----------------------------------------------

                if (
                    ApiFootballPredictionSnapshot
                    .objects
                    .filter(
                        match=match,
                        snapshot_label=(
                            SNAPSHOT_LABEL
                        ),
                    )
                    .exists()
                ):

                    skipped_existing += 1
                    continue

                # ----------------------------------------------
                # Map canonical season -> API league/year
                # ----------------------------------------------

                season_link = (
                    ExternalSeasonId.objects
                    .filter(
                        provider=PROVIDER,
                        season=match.season,
                    )
                    .first()
                )

                if season_link is None:
                    skipped_coverage += 1
                    continue

                try:
                    (
                        league_id,
                        season_year,
                    ) = (
                        season_link
                        .external_id
                        .split(":", 1)
                    )
                except ValueError:
                    skipped_coverage += 1
                    continue

                if (
                    (
                        league_id,
                        season_year,
                    )
                    not in
                    prediction_coverage
                ):

                    skipped_coverage += 1
                    continue

                fixture_id = str(
                    link.external_id
                )

                hours_to_kickoff = (
                    (
                        match.start_timestamp
                        - now
                    ).total_seconds()
                    / 3600.0
                )

                try:

                    data = client.get(
                        "predictions",
                        {
                            "fixture":
                                fixture_id,
                        },
                        use_cache=False,
                    )

                    response = (
                        data.get("response")
                        or []
                    )

                    # ------------------------------------------
                    # Coverage said yes, but individual fixture
                    # may still have no prediction.
                    # Save EMPTY snapshot so we do not retry
                    # forever.
                    # ------------------------------------------

                    if not response:

                        (
                            ApiFootballPredictionSnapshot
                            .objects
                            .create(
                                match=match,

                                fixture_id=(
                                    fixture_id
                                ),

                                snapshot_label=(
                                    SNAPSHOT_LABEL
                                ),

                                kickoff=(
                                    match.start_timestamp
                                ),

                                hours_to_kickoff=(
                                    hours_to_kickoff
                                ),

                                available=False,

                                raw_data=data,
                            )
                        )

                        created += 1
                        empty += 1

                        continue

                    row = (
                        response[0]
                        or {}
                    )

                    prediction = (
                        row.get("predictions")
                        or {}
                    )

                    percent = (
                        prediction.get("percent")
                        or {}
                    )

                    winner = (
                        prediction.get("winner")
                        or {}
                    )

                    goals = (
                        prediction.get("goals")
                        or {}
                    )

                    snapshot = (
                        ApiFootballPredictionSnapshot
                        .objects
                        .create(
                            match=match,

                            fixture_id=(
                                fixture_id
                            ),

                            snapshot_label=(
                                SNAPSHOT_LABEL
                            ),

                            kickoff=(
                                match.start_timestamp
                            ),

                            hours_to_kickoff=(
                                hours_to_kickoff
                            ),

                            available=True,

                            home_probability=(
                                percent_to_float(
                                    percent.get("home")
                                )
                            ),

                            draw_probability=(
                                percent_to_float(
                                    percent.get("draw")
                                )
                            ),

                            away_probability=(
                                percent_to_float(
                                    percent.get("away")
                                )
                            ),

                            winner_team_id=(
                                str(
                                    winner.get("id")
                                    or ""
                                )
                            ),

                            winner_name=(
                                winner.get("name")
                                or ""
                            ),

                            winner_comment=(
                                winner.get("comment")
                                or ""
                            ),

                            win_or_draw=(
                                prediction.get(
                                    "win_or_draw"
                                )
                            ),

                            under_over=(
                                prediction.get(
                                    "under_over"
                                )
                                or ""
                            ),

                            home_goals_line=(
                                str(
                                    goals.get("home")
                                    or ""
                                )
                            ),

                            away_goals_line=(
                                str(
                                    goals.get("away")
                                    or ""
                                )
                            ),

                            advice=(
                                prediction.get(
                                    "advice"
                                )
                                or ""
                            ),

                            raw_data=data,
                        )
                    )

                    created += 1

                    if snapshot.available:
                        available += 1

                except QuotaPaused:
                    raise

                except Exception as exc:

                    failed += 1

                    self.stderr.write(
                        "Prediction failed "
                        f"fixture={fixture_id}: "
                        f"{type(exc).__name__}: "
                        f"{exc}"
                    )

            remaining = getattr(
                client,
                "daily_remaining",
                None,
            )

        except QuotaPaused as exc:
            remaining = client.daily_remaining
            self.stdout.write(f"Quota stop: {exc.reason}")

        finally:

            requests = (
                client.request_count
            )

            client.close()

        total = (
            ApiFootballPredictionSnapshot
            .objects
            .count()
        )

        total_available = (
            ApiFootballPredictionSnapshot
            .objects
            .filter(
                available=True
            )
            .count()
        )

        self.stdout.write("")
        self.stdout.write(
            "=" * 100
        )

        self.stdout.write(
            "API-FOOTBALL PREDICTION RESULT"
        )

        self.stdout.write(
            "=" * 100
        )

        self.stdout.write(
            f"Created:             {created}"
        )

        self.stdout.write(
            f"Available:           {available}"
        )

        self.stdout.write(
            f"Empty:               {empty}"
        )

        self.stdout.write(
            f"Existing skipped:    {skipped_existing}"
        )

        self.stdout.write(
            f"Coverage skipped:    {skipped_coverage}"
        )

        self.stdout.write(
            f"Failed:              {failed}"
        )

        self.stdout.write(
            f"API requests:        {requests}"
        )

        self.stdout.write(
            f"Daily remaining:     {remaining}"
        )

        self.stdout.write(
            f"Snapshots total:     {total}"
        )

        self.stdout.write(
            f"Available total:     {total_available}"
        )
