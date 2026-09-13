import json
import re
import unicodedata

from pathlib import Path
from difflib import SequenceMatcher
from datetime import timedelta

from django.core.management import call_command
from django.core.management.base import BaseCommand, CommandError
from django.db import transaction
from django.utils.dateparse import parse_datetime

from data_collector.api_football.client import (
    ApiFootballClient,
    ApiFootballError,
)

from data_collector.api_football.targets import (
    TARGET_LEAGUES,
    TARGET_SEASON,
)
from data_collector.api_football import archive_policy

from football.models import (
    Team,
    Tournament,
    Season,
    Match,
    RawMatchData,
    MatchStatistics,

    ExternalProvider,
    ExternalTeamId,
    ExternalTournamentId,
    ExternalSeasonId,
    ExternalMatchId,
)


PROVIDER = (
    ExternalProvider.API_FOOTBALL
)


FINISHED_STATUSES = {
    "FT",
    "AET",
    "PEN",
}


# =========================================================
# NORMALIZATION
# =========================================================

def normalize_name(value):

    value = (
        unicodedata
        .normalize(
            "NFKD",
            value or "",
        )
        .encode(
            "ascii",
            "ignore",
        )
        .decode()
        .lower()
    )

    value = re.sub(
        r"\b(fc|cf|afc|ac|rcd|rc|cd|ud|ca|ssc)\b",
        " ",
        value,
    )

    value = re.sub(
        r"[^a-z0-9]+",
        " ",
        value,
    )

    return " ".join(
        value.split()
    )


# =========================================================
# TEAM
# =========================================================

def get_or_create_team(
    api_team,
):

    external_id = str(
        api_team["id"]
    )

    existing = (
        ExternalTeamId.objects
        .filter(
            provider=PROVIDER,
            external_id=external_id,
        )
        .select_related(
            "team"
        )
        .first()
    )

    if existing:
        return existing.team

    api_name = (
        api_team["name"]
    )

    normalized = (
        normalize_name(
            api_name
        )
    )

    # -----------------------------------------------------
    # Conservative existing-team lookup.
    # Exact normalized name only.
    #
    # Missed linkage is safer than a false linkage.
    # -----------------------------------------------------

    candidates = []

    for team in (
        Team.objects
        .all()
        .only(
            "id",
            "name",
        )
    ):

        if (
            normalize_name(
                team.name
            )
            == normalized
        ):
            candidates.append(
                team
            )

    if len(candidates) == 1:

        team = (
            candidates[0]
        )

    else:

        team = Team.objects.create(
            sofascore_id=None,
            name=api_name,
            raw_data={
                "api_football":
                    api_team,
            },
        )

    ExternalTeamId.objects.create(
        team=team,
        provider=PROVIDER,
        external_id=external_id,
    )

    return team


# =========================================================
# TOURNAMENT
# =========================================================

def get_or_create_tournament(
    league_data,
):

    external_id = str(
        league_data["id"]
    )

    link = (
        ExternalTournamentId.objects
        .filter(
            provider=PROVIDER,
            external_id=external_id,
        )
        .select_related(
            "tournament"
        )
        .first()
    )

    if link:
        return link.tournament

    api_name = (
        league_data["name"]
    )

    country = (
        league_data.get(
            "country"
        )
        or ""
    )

    normalized = (
        normalize_name(
            api_name
        )
    )

    candidates = []

    for tournament in (
        Tournament.objects.all()
    ):

        if (
            normalize_name(
                tournament.name
            )
            == normalized
        ):
            candidates.append(
                tournament
            )

    # Use existing only if unambiguous.
    if len(candidates) == 1:

        tournament = (
            candidates[0]
        )

    else:

        tournament = (
            Tournament.objects.create(
                sofascore_id=None,
                name=api_name,
                raw_data={
                    "api_football":
                        league_data,
                },
            )
        )

    ExternalTournamentId.objects.create(
        tournament=tournament,
        provider=PROVIDER,
        external_id=external_id,
    )

    return tournament


# =========================================================
# SEASON
# =========================================================

def get_or_create_season(
    tournament,
    league_id,
    season_year,
):

    external_id = (
        f"{league_id}:"
        f"{season_year}"
    )

    link = (
        ExternalSeasonId.objects
        .filter(
            provider=PROVIDER,
            external_id=external_id,
        )
        .select_related(
            "season"
        )
        .first()
    )

    if link:
        return link.season

    short_form = (
        f"{season_year % 100:02d}/"
        f"{(season_year + 1) % 100:02d}"
    )

    # Try to reuse a SofaScore season when safe.
    candidates = []

    for season in (
        Season.objects
        .filter(
            tournament=tournament
        )
    ):

        name = (
            season.name
            .lower()
        )

        if (
            str(season_year)
            in name
            or
            short_form in name
        ):
            candidates.append(
                season
            )

    if len(candidates) == 1:

        season = (
            candidates[0]
        )

    else:

        season = (
            Season.objects.create(
                sofascore_id=None,
                tournament=tournament,
                name=str(
                    season_year
                ),
                raw_data={
                    "api_football": {
                        "league_id":
                            league_id,

                        "season":
                            season_year,
                    }
                },
            )
        )

    ExternalSeasonId.objects.create(
        season=season,
        provider=PROVIDER,
        external_id=external_id,
    )

    return season


# =========================================================
# MATCH
# =========================================================

def find_existing_match(
    home_team,
    away_team,
    kickoff,
):

    lower = (
        kickoff
        - timedelta(
            minutes=15
        )
    )

    upper = (
        kickoff
        + timedelta(
            minutes=15
        )
    )

    match = (
        Match.objects
        .filter(
            home_team=home_team,
            away_team=away_team,
            start_timestamp__gte=lower,
            start_timestamp__lte=upper,
        )
        .order_by(
            "start_timestamp"
        )
        .first()
    )

    if match:
        return match

    # Known API-Football DST anomaly:
    # exact teams + approximately one hour.
    lower = (
        kickoff
        - timedelta(
            minutes=65
        )
    )

    upper = (
        kickoff
        + timedelta(
            minutes=65
        )
    )

    candidates = (
        Match.objects
        .filter(
            home_team=home_team,
            away_team=away_team,
            start_timestamp__gte=lower,
            start_timestamp__lte=upper,
        )
    )

    for candidate in candidates:

        diff = abs(
            (
                candidate.start_timestamp
                - kickoff
            ).total_seconds()
        )

        if (
            3300
            <= diff
            <= 3900
        ):
            return candidate

    return None


def link_fixture(
    row,
    tournament,
    season,
):

    fixture = (
        row["fixture"]
    )

    teams = (
        row["teams"]
    )

    fixture_id = str(
        fixture["id"]
    )

    existing_link = (
        ExternalMatchId.objects
        .filter(
            provider=PROVIDER,
            external_id=fixture_id,
        )
        .select_related(
            "match"
        )
        .first()
    )

    if existing_link:

        return (
            existing_link.match,
            False,
        )

    home_team = (
        get_or_create_team(
            teams["home"]
        )
    )

    away_team = (
        get_or_create_team(
            teams["away"]
        )
    )

    kickoff = parse_datetime(
        fixture["date"]
    )

    existing_match = (
        find_existing_match(
            home_team,
            away_team,
            kickoff,
        )
    )

    if existing_match:

        match = (
            existing_match
        )

        created = False

    else:

        goals = (
            row.get(
                "goals",
                {}
            )
        )

        match = (
            Match.objects.create(
                sofascore_id=None,

                home_team=home_team,
                away_team=away_team,

                tournament=tournament,
                season=season,

                start_timestamp=kickoff,

                status="finished",

                home_score=(
                    goals.get(
                        "home"
                    )
                ),

                away_score=(
                    goals.get(
                        "away"
                    )
                ),

                raw_data={
                    "api_football":
                        row,
                },
            )
        )

        created = True

    ExternalMatchId.objects.create(
        match=match,
        provider=PROVIDER,
        external_id=fixture_id,
    )

    return (
        match,
        created,
    )


# =========================================================
# OLD AUDIT CACHE
# =========================================================

def build_audit_cache_index():

    result = {}

    cache_dir = Path(
        "cache/api_football"
    )

    if not cache_dir.exists():
        return result

    for path in (
        cache_dir.glob(
            "*.json"
        )
    ):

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
            continue

        if (
            data.get("get")
            != "fixtures/statistics"
        ):
            continue

        fixture_id = (
            data.get(
                "parameters",
                {}
            )
            .get("fixture")
        )

        if fixture_id is None:
            continue

        if not (
            data.get(
                "response"
            )
        ):
            continue

        result[
            str(fixture_id)
        ] = data

    return result


def import_cached_statistics(
    match,
    fixture_id,
    cache_index,
):

    existing = (
        RawMatchData.objects
        .filter(
            match=match,
            provider=PROVIDER,
            data_type=(
                RawMatchData
                .DataType
                .STATISTICS
            ),
        )
        .exists()
    )

    if existing:
        return False

    data = (
        cache_index.get(
            str(fixture_id)
        )
    )

    if data is None:
        return False

    RawMatchData.objects.create(
        match=match,
        provider=PROVIDER,
        data_type=(
            RawMatchData
            .DataType
            .STATISTICS
        ),
        data=data,
    )

    return True


# =========================================================
# DETAIL STORAGE
# =========================================================

def store_fixture_detail(
    match,
    fixture_id,
    data,
):

    rows = (
        data.get(
            "response",
            []
        )
    )

    if not rows:
        return False

    row = rows[0]

    statistics = (
        row.get(
            "statistics"
        )
        or []
    )

    # -----------------------------------------------------
    # Complete API response:
    # fixture + events + lineups + statistics + players.
    # -----------------------------------------------------

    RawMatchData.objects.update_or_create(
        match=match,
        provider=PROVIDER,
        data_type=(
            RawMatchData
            .DataType
            .EVENT
        ),
        defaults={
            "data":
                data,
        },
    )

    # Keep statistics in the exact structure expected by
    # normalize_api_football_stats.
    stats_data = {
        "get":
            "fixtures/statistics",

        "parameters": {
            "fixture":
                str(fixture_id),
        },

        "errors": [],

        "results":
            len(statistics),

        "response":
            statistics,
    }

    RawMatchData.objects.update_or_create(
        match=match,
        provider=PROVIDER,
        data_type=(
            RawMatchData
            .DataType
            .STATISTICS
        ),
        defaults={
            "data":
                stats_data,
        },
    )

    return True


# =========================================================
# COMMAND
# =========================================================

class Command(BaseCommand):

    help = (
        "Mass API-Football historical "
        "backfill with a daily request budget"
    )

    def add_arguments(
        self,
        parser,
    ):

        parser.add_argument(
            "--budget",
            type=int,
            default=95,
        )

        parser.add_argument(
            "--season",
            type=int,
            default=(
                TARGET_SEASON
            ),
        )

    def handle(
        self,
        *args,
        **options,
    ):

        if archive_policy.BUDGET_MODE == 'LIVE_RESEARCH':
            raise CommandError(
                'Legacy mass backfill disabled in LIVE/RESEARCH; '
                'use repair_api_football_archive for explicit known gaps'
            )

        budget = (
            options["budget"]
        )

        season_year = (
            options["season"]
        )

        client = (
            ApiFootballClient()
        )

        cache_index = (
            build_audit_cache_index()
        )

        touched_seasons = set()

        total_created_matches = 0
        total_cached = 0
        total_details = 0
        total_empty = 0

        self.stdout.write("")
        self.stdout.write(
            "=" * 110
        )

        self.stdout.write(
            "API-FOOTBALL MASS BACKFILL"
        )

        self.stdout.write(
            "=" * 110
        )

        self.stdout.write(
            f"Season:  {season_year}"
        )

        self.stdout.write(
            f"Budget:  {budget}"
        )

        self.stdout.write(
            f"Legacy cached stats: "
            f"{len(cache_index)}"
        )

        try:

            for config in (
                TARGET_LEAGUES
            ):

                league_id = (
                    config["id"]
                )

                expected_name = (
                    config["name"]
                )

                external_season_id = (
                    f"{league_id}:"
                    f"{season_year}"
                )

                self.stdout.write("")
                self.stdout.write(
                    "#" * 110
                )

                self.stdout.write(
                    f"{config['country']} | "
                    f"{expected_name} | "
                    f"{external_season_id}"
                )

                self.stdout.write(
                    "#" * 110
                )

                # =====================================
                # EXISTING SEASON?
                # =====================================

                season_link = (
                    ExternalSeasonId.objects
                    .filter(
                        provider=PROVIDER,
                        external_id=(
                            external_season_id
                        ),
                    )
                    .select_related(
                        "season",
                        "season__tournament",
                    )
                    .first()
                )

                linked_count = 0

                if season_link:

                    season = (
                        season_link.season
                    )

                    tournament = (
                        season.tournament
                    )

                    linked_count = (
                        ExternalMatchId.objects
                        .filter(
                            provider=PROVIDER,
                            match__season=season,
                            match__status="finished",
                        )
                        .count()
                    )

                # =====================================
                # IMPORT SCHEDULE IF NEEDED
                # =====================================

                if (
                    season_link is None
                    or linked_count == 0
                ):

                    if (
                        client.request_count
                        >= budget
                    ):
                        break

                    self.stdout.write(
                        "Importing season schedule..."
                    )

                    schedule_data = (
                        client.get_fixtures(
                            league_id=league_id,
                            season=season_year,
                        )
                    )

                    rows = (
                        schedule_data.get(
                            "response",
                            []
                        )
                    )

                    finished_rows = [
                        row
                        for row in rows
                        if (
                            row
                            .get(
                                "fixture",
                                {}
                            )
                            .get(
                                "status",
                                {}
                            )
                            .get("short")
                            in FINISHED_STATUSES
                        )
                    ]

                    if not finished_rows:

                        self.stdout.write(
                            self.style.WARNING(
                                "No finished fixtures. "
                                "Skipping."
                            )
                        )

                        continue

                    first_league = (
                        finished_rows[0][
                            "league"
                        ]
                    )

                    actual_name = (
                        first_league[
                            "name"
                        ]
                    )

                    if (
                        normalize_name(
                            actual_name
                        )
                        !=
                        normalize_name(
                            expected_name
                        )
                    ):

                        self.stdout.write(
                            self.style.ERROR(
                                "LEAGUE CONFIG "
                                "MISMATCH: "
                                f"expected="
                                f"{expected_name}, "
                                f"API={actual_name}"
                            )
                        )

                        continue

                    with transaction.atomic():

                        tournament = (
                            get_or_create_tournament(
                                first_league
                            )
                        )

                        season = (
                            get_or_create_season(
                                tournament=(
                                    tournament
                                ),
                                league_id=(
                                    league_id
                                ),
                                season_year=(
                                    season_year
                                ),
                            )
                        )

                        created_matches = 0

                        for row in (
                            finished_rows
                        ):

                            match, created = (
                                link_fixture(
                                    row,
                                    tournament,
                                    season,
                                )
                            )

                            created_matches += (
                                int(created)
                            )

                    total_created_matches += (
                        created_matches
                    )

                    self.stdout.write(
                        f"Schedule: "
                        f"{len(finished_rows)} "
                        f"finished fixtures"
                    )

                    self.stdout.write(
                        f"Canonical matches created: "
                        f"{created_matches}"
                    )

                # =====================================
                # IMPORT FREE OLD AUDIT CACHE
                # =====================================

                links = list(
                    ExternalMatchId.objects
                    .filter(
                        provider=PROVIDER,
                        match__season=season,
                        match__status="finished",
                    )
                    .select_related(
                        "match"
                    )
                    .order_by(
                        "match__start_timestamp"
                    )
                )

                cached_here = 0

                for link in links:

                    if import_cached_statistics(
                        link.match,
                        link.external_id,
                        cache_index,
                    ):

                        cached_here += 1

                total_cached += (
                    cached_here
                )

                if cached_here:

                    self.stdout.write(
                        f"Imported from old cache: "
                        f"{cached_here}"
                    )

                # =====================================
                # PENDING DETAILS
                # =====================================

                stats_match_ids = set(
                    RawMatchData.objects
                    .filter(
                        provider=PROVIDER,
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
                        not in stats_match_ids
                    )
                ]

                completed = (
                    len(links)
                    - len(pending)
                )

                self.stdout.write(
                    f"Progress: "
                    f"{completed}/"
                    f"{len(links)}"
                )

                if not pending:

                    self.stdout.write(
                        self.style.SUCCESS(
                            "COMPLETE"
                        )
                    )

                    continue

                touched_seasons.add(
                    external_season_id
                )

                # =====================================
                # DETAILED FIXTURES
                # =====================================

                for link in pending:

                    if (
                        client.request_count
                        >= budget
                    ):
                        break

                    match = (
                        link.match
                    )

                    fixture_id = (
                        link.external_id
                    )

                    try:

                        detail = (
                            client.get(
                                "fixtures",
                                {
                                    "id":
                                        fixture_id,
                                },
                            )
                        )

                    except ApiFootballError as exc:

                        self.stdout.write(
                            self.style.ERROR(
                                f"FAILED "
                                f"{fixture_id}: "
                                f"{exc}"
                            )
                        )

                        continue

                    saved = (
                        store_fixture_detail(
                            match,
                            fixture_id,
                            detail,
                        )
                    )

                    if saved:

                        total_details += 1

                        row = (
                            detail[
                                "response"
                            ][0]
                        )

                        stats = (
                            row.get(
                                "statistics"
                            )
                            or []
                        )

                        xg = []

                        for block in stats:

                            stat_map = {
                                item.get("type"):
                                    item.get("value")
                                for item
                                in block.get(
                                    "statistics",
                                    []
                                )
                            }

                            xg.append(
                                stat_map.get(
                                    "expected_goals"
                                )
                            )

                        self.stdout.write(
                            f"{client.request_count:03d}/"
                            f"{budget} | "
                            f"{fixture_id} | "
                            f"{match} | "
                            f"xG={xg}"
                        )

                    else:

                        total_empty += 1

                if (
                    client.request_count
                    >= budget
                ):
                    break

        finally:

            client.close()

        # =================================================
        # NORMALIZE ALL TOUCHED SEASONS
        # =================================================

        self.stdout.write("")
        self.stdout.write(
            "=" * 110
        )

        self.stdout.write(
            "NORMALIZATION"
        )

        self.stdout.write(
            "=" * 110
        )

        for external_season_id in sorted(
            touched_seasons
        ):

            self.stdout.write(
                f"Normalize: "
                f"{external_season_id}"
            )

            call_command(
                "normalize_api_football_stats",
                season=external_season_id,
            )

        self.stdout.write("")
        self.stdout.write(
            "=" * 110
        )

        self.stdout.write(
            "BACKFILL RESULT"
        )

        self.stdout.write(
            "=" * 110
        )

        self.stdout.write(
            f"Network requests: "
            f"{client.request_count}/"
            f"{budget}"
        )

        self.stdout.write(
            f"Cache hits: "
            f"{client.cache_hits}"
        )

        self.stdout.write(
            f"Canonical matches created: "
            f"{total_created_matches}"
        )

        self.stdout.write(
            f"Old cached stats imported: "
            f"{total_cached}"
        )

        self.stdout.write(
            f"Detailed fixtures saved: "
            f"{total_details}"
        )

        self.stdout.write(
            f"Empty responses: "
            f"{total_empty}"
        )
