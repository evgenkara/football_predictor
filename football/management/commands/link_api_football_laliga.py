import re
import unicodedata

from difflib import SequenceMatcher

from django.core.management.base import BaseCommand
from django.db import transaction
from django.utils.dateparse import parse_datetime

from football.models import (
    Match,
    Season,
    ExternalProvider,
    ExternalTeamId,
    ExternalTournamentId,
    ExternalSeasonId,
    ExternalMatchId,
)

from data_collector.api_football.client import (
    ApiFootballClient,
)


API_LEAGUE_ID = 140
API_SEASON = 2024

SOFASCORE_SEASON_ID = 61643


# =========================================================
# NAME NORMALIZATION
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

    replacements = {
        "athletic club":
            "athletic bilbao",

        "deportivo alaves":
            "alaves",

        "rcd espanyol":
            "espanyol",

        "espanyol barcelona":
            "espanyol",
    }

    if value in replacements:
        value = replacements[value]

    value = re.sub(
        r"\b(fc|cf|rcd|rc|cd|ud|ca)\b",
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


def similarity(
    left,
    right,
):

    return SequenceMatcher(
        None,
        normalize_name(left),
        normalize_name(right),
    ).ratio()


# =========================================================
# MATCH FINDER
# =========================================================

def find_local_match(
    api_row,
    local_matches,
):

    fixture = api_row["fixture"]
    teams = api_row["teams"]

    kickoff = parse_datetime(
        fixture["date"]
    )

    api_home = (
        teams["home"]["name"]
    )

    api_away = (
        teams["away"]["name"]
    )

    # -----------------------------------------------------
    # PASS 1 — normal matching, <= 15 minutes
    # -----------------------------------------------------

    candidates = []

    method = "normal"

    for match in local_matches:

        diff = abs(
            (
                match.start_timestamp
                - kickoff
            ).total_seconds()
        )

        if diff > 900:
            continue

        home_score = similarity(
            api_home,
            match.home_team.name,
        )

        away_score = similarity(
            api_away,
            match.away_team.name,
        )

        if (
            home_score < 0.45
            or
            away_score < 0.45
        ):
            continue

        score = (
            home_score
            + away_score
            + (
                1
                - diff / 900
            )
        )

        candidates.append(
            (
                score,
                diff,
                home_score,
                away_score,
                match,
            )
        )

    # -----------------------------------------------------
    # PASS 2 — known DST/timezone anomaly
    # -----------------------------------------------------

    if not candidates:

        method = "dst_1h"

        for match in local_matches:

            diff = abs(
                (
                    match.start_timestamp
                    - kickoff
                ).total_seconds()
            )

            if not (
                3300
                <= diff
                <= 3900
            ):
                continue

            if (
                match.start_timestamp.date()
                != kickoff.date()
            ):
                continue

            home_score = similarity(
                api_home,
                match.home_team.name,
            )

            away_score = similarity(
                api_away,
                match.away_team.name,
            )

            if (
                home_score < 0.90
                or
                away_score < 0.90
            ):
                continue

            score = (
                home_score
                + away_score
            )

            candidates.append(
                (
                    score,
                    diff,
                    home_score,
                    away_score,
                    match,
                )
            )

    if not candidates:
        return None

    candidates.sort(
        key=lambda item:
            item[0],
        reverse=True,
    )

    best = candidates[0]

    if (
        len(candidates) > 1
        and (
            best[0]
            - candidates[1][0]
        ) < 0.20
    ):
        raise RuntimeError(
            "Ambiguous match: "
            f"{api_home} - {api_away}"
        )

    return {
        "match":
            best[4],

        "method":
            method,

        "time_diff":
            best[1],

        "home_score":
            best[2],

        "away_score":
            best[3],
    }


# =========================================================
# EXTERNAL ID HELPERS
# =========================================================

def validate_external_mapping(
    model,
    object_field,
    obj,
    provider,
    external_id,
):

    external_id = str(
        external_id
    )

    # Same external provider ID cannot point
    # to another canonical object.
    by_external = (
        model.objects
        .filter(
            provider=provider,
            external_id=external_id,
        )
        .first()
    )

    if by_external is not None:

        linked_object = getattr(
            by_external,
            object_field,
        )

        if linked_object.pk != obj.pk:

            raise RuntimeError(
                f"{model.__name__}: "
                f"{provider}:{external_id} "
                f"already belongs to "
                f"{linked_object}"
            )

    # For Team/Tournament/Season we currently expect
    # one ID per provider.
    by_object = (
        model.objects
        .filter(
            **{
                object_field:
                    obj,

                "provider":
                    provider,
            }
        )
        .first()
    )

    if (
        by_object is not None
        and
        by_object.external_id
        != external_id
    ):

        raise RuntimeError(
            f"{model.__name__}: "
            f"{obj} already has "
            f"{provider}:"
            f"{by_object.external_id}, "
            f"new={external_id}"
        )


def create_external_mapping(
    model,
    object_field,
    obj,
    provider,
    external_id,
):

    external_id = str(
        external_id
    )

    _, created = (
        model.objects
        .get_or_create(
            provider=provider,
            external_id=external_id,
            defaults={
                object_field:
                    obj,
            },
        )
    )

    return created


# =========================================================
# COMMAND
# =========================================================

class Command(BaseCommand):

    help = (
        "Link API-Football LaLiga 2024/25 "
        "fixtures to existing canonical matches"
    )

    def add_arguments(
        self,
        parser,
    ):

        parser.add_argument(
            "--apply",
            action="store_true",
            help=(
                "Actually write mappings "
                "to database"
            ),
        )

    def handle(
        self,
        *args,
        **options,
    ):

        apply_changes = (
            options["apply"]
        )

        provider = (
            ExternalProvider
            .API_FOOTBALL
        )

        season = (
            Season.objects
            .select_related(
                "tournament"
            )
            .get(
                sofascore_id=(
                    SOFASCORE_SEASON_ID
                )
            )
        )

        tournament = (
            season.tournament
        )

        local_matches = list(
            Match.objects
            .filter(
                season=season,
                status="finished",
            )
            .select_related(
                "home_team",
                "away_team",
            )
        )

        self.stdout.write("")
        self.stdout.write(
            "=" * 100
        )

        self.stdout.write(
            "API-FOOTBALL → CANONICAL LINKING"
        )

        self.stdout.write(
            "=" * 100
        )

        self.stdout.write(
            f"Mode: "
            f"{'APPLY' if apply_changes else 'DRY RUN'}"
        )

        self.stdout.write(
            f"Local finished matches: "
            f"{len(local_matches)}"
        )

        # -------------------------------------------------
        # API
        # -------------------------------------------------

        client = (
            ApiFootballClient()
        )

        try:

            data = (
                client.get_fixtures(
                    league_id=(
                        API_LEAGUE_ID
                    ),
                    season=(
                        API_SEASON
                    ),
                )
            )

        finally:

            client.close()

        api_matches = (
            data.get(
                "response",
                [],
            )
        )

        self.stdout.write(
            f"API fixtures: "
            f"{len(api_matches)}"
        )

        # -------------------------------------------------
        # BUILD COMPLETE MATCHING FIRST
        # -------------------------------------------------

        mappings = []

        used_local_ids = set()

        team_mapping = {}

        dst_count = 0

        for api_row in api_matches:

            fixture = (
                api_row["fixture"]
            )

            teams = (
                api_row["teams"]
            )

            result = (
                find_local_match(
                    api_row,
                    local_matches,
                )
            )

            if result is None:

                raise RuntimeError(
                    "Unmatched API fixture "
                    f"{fixture['id']}: "
                    f"{teams['home']['name']} - "
                    f"{teams['away']['name']}"
                )

            match = (
                result["match"]
            )

            if (
                match.pk
                in used_local_ids
            ):

                raise RuntimeError(
                    "Canonical match used twice: "
                    f"{match}"
                )

            used_local_ids.add(
                match.pk
            )

            if (
                result["method"]
                == "dst_1h"
            ):
                dst_count += 1

            mappings.append({
                "fixture_id":
                    str(
                        fixture["id"]
                    ),

                "match":
                    match,

                "method":
                    result["method"],
            })

            # ---------------------------------------------
            # TEAM MAPPING
            # ---------------------------------------------

            pairs = [
                (
                    match.home_team,
                    teams["home"],
                ),
                (
                    match.away_team,
                    teams["away"],
                ),
            ]

            for (
                local_team,
                api_team,
            ) in pairs:

                api_team_id = str(
                    api_team["id"]
                )

                key = (
                    local_team.pk
                )

                previous = (
                    team_mapping.get(
                        key
                    )
                )

                if (
                    previous is not None
                    and
                    previous["external_id"]
                    != api_team_id
                ):

                    raise RuntimeError(
                        "Conflicting API team IDs "
                        f"for {local_team}: "
                        f"{previous['external_id']} "
                        f"vs {api_team_id}"
                    )

                team_mapping[key] = {
                    "team":
                        local_team,

                    "external_id":
                        api_team_id,

                    "api_name":
                        api_team["name"],
                }

        # -------------------------------------------------
        # HARD SAFETY CONDITIONS
        # -------------------------------------------------

        if len(api_matches) != 380:

            raise RuntimeError(
                "Expected exactly 380 "
                f"API fixtures, got "
                f"{len(api_matches)}"
            )

        if len(mappings) != 380:

            raise RuntimeError(
                "Expected exactly 380 "
                f"mapped fixtures, got "
                f"{len(mappings)}"
            )

        if len(used_local_ids) != 380:

            raise RuntimeError(
                "Expected 380 unique "
                "canonical matches"
            )

        self.stdout.write("")
        self.stdout.write(
            "VALIDATION"
        )

        self.stdout.write(
            "-" * 100
        )

        self.stdout.write(
            f"Matched fixtures:  "
            f"{len(mappings)}"
        )

        self.stdout.write(
            f"Unique matches:    "
            f"{len(used_local_ids)}"
        )

        self.stdout.write(
            f"Unique teams:      "
            f"{len(team_mapping)}"
        )

        self.stdout.write(
            f"DST fallbacks:     "
            f"{dst_count}"
        )

        self.stdout.write(
            f"Tournament:        "
            f"{tournament}"
        )

        self.stdout.write(
            f"Season:            "
            f"{season}"
        )

        # -------------------------------------------------
        # VALIDATE AGAINST EXISTING DATABASE MAPPINGS
        # -------------------------------------------------

        validate_external_mapping(
            ExternalTournamentId,
            "tournament",
            tournament,
            provider,
            str(
                API_LEAGUE_ID
            ),
        )

        validate_external_mapping(
            ExternalSeasonId,
            "season",
            season,
            provider,
            (
                f"{API_LEAGUE_ID}:"
                f"{API_SEASON}"
            ),
        )

        for value in (
            team_mapping.values()
        ):

            validate_external_mapping(
                ExternalTeamId,
                "team",
                value["team"],
                provider,
                value["external_id"],
            )

        for value in mappings:

            # ExternalMatchId intentionally allows
            # multiple IDs from the same provider
            # for one canonical match.
            existing = (
                ExternalMatchId.objects
                .filter(
                    provider=provider,
                    external_id=(
                        value[
                            "fixture_id"
                        ]
                    ),
                )
                .first()
            )

            if (
                existing is not None
                and
                existing.match_id
                != value["match"].pk
            ):

                raise RuntimeError(
                    "API fixture "
                    f"{value['fixture_id']} "
                    "already belongs to "
                    f"{existing.match}"
                )

        self.stdout.write(
            "Existing mapping conflicts: 0"
        )

        # -------------------------------------------------
        # DRY RUN STOPS HERE
        # -------------------------------------------------

        if not apply_changes:

            self.stdout.write("")
            self.stdout.write(
                self.style.WARNING(
                    "DRY RUN ONLY — "
                    "database was NOT changed."
                )
            )

            self.stdout.write(
                "Run with --apply "
                "to save mappings."
            )

            return

        # -------------------------------------------------
        # WRITE EVERYTHING ATOMICALLY
        # -------------------------------------------------

        created_counts = {
            "tournament": 0,
            "season": 0,
            "teams": 0,
            "matches": 0,
        }

        with transaction.atomic():

            created_counts[
                "tournament"
            ] += int(
                create_external_mapping(
                    ExternalTournamentId,
                    "tournament",
                    tournament,
                    provider,
                    str(
                        API_LEAGUE_ID
                    ),
                )
            )

            created_counts[
                "season"
            ] += int(
                create_external_mapping(
                    ExternalSeasonId,
                    "season",
                    season,
                    provider,
                    (
                        f"{API_LEAGUE_ID}:"
                        f"{API_SEASON}"
                    ),
                )
            )

            for value in (
                team_mapping.values()
            ):

                created_counts[
                    "teams"
                ] += int(
                    create_external_mapping(
                        ExternalTeamId,
                        "team",
                        value["team"],
                        provider,
                        value[
                            "external_id"
                        ],
                    )
                )

            for value in mappings:

                created_counts[
                    "matches"
                ] += int(
                    create_external_mapping(
                        ExternalMatchId,
                        "match",
                        value["match"],
                        provider,
                        value[
                            "fixture_id"
                        ],
                    )
                )

        self.stdout.write("")
        self.stdout.write(
            "=" * 100
        )

        self.stdout.write(
            self.style.SUCCESS(
                "LINKING COMPLETE"
            )
        )

        self.stdout.write(
            "=" * 100
        )

        self.stdout.write(
            f"Tournament IDs created: "
            f"{created_counts['tournament']}"
        )

        self.stdout.write(
            f"Season IDs created:     "
            f"{created_counts['season']}"
        )

        self.stdout.write(
            f"Team IDs created:       "
            f"{created_counts['teams']}"
        )

        self.stdout.write(
            f"Match IDs created:      "
            f"{created_counts['matches']}"
        )
