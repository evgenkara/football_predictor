from django.core.management.base import BaseCommand
from django.db import transaction

from football.models import (
    RawMatchData,
    MatchStatistics,
    ExternalProvider,
    ExternalSeasonId,
    ExternalTeamId,
)


PROVIDER = (
    ExternalProvider
    .API_FOOTBALL
)


# =========================================================
# VALUE CONVERSION
# =========================================================
def to_count(stats, key):

    if key not in stats:
        return None

    value = stats[key]

    if value is None:
        return 0

    return to_int(value)


def to_float(value):

    if value is None:
        return None

    if isinstance(
        value,
        (int, float),
    ):
        return float(value)

    value = (
        str(value)
        .strip()
        .replace("%", "")
    )

    if not value:
        return None

    try:
        return float(value)

    except (
        TypeError,
        ValueError,
    ):
        return None


def to_int(value):

    number = to_float(
        value
    )

    if number is None:
        return None

    return int(number)


# =========================================================
# API STAT BLOCK
# =========================================================

def statistics_dict(
    block,
):

    return {
        item.get("type"):
            item.get("value")
        for item in block.get(
            "statistics",
            [],
        )
    }


# =========================================================
# NORMALIZATION
# =========================================================

def build_values(
    home,
    away,
):

    return {
        # =============================================
        # xG
        # =============================================

        "home_xg":
            to_float(
                home.get(
                    "expected_goals"
                )
            ),

        "away_xg":
            to_float(
                away.get(
                    "expected_goals"
                )
            ),

        # =============================================
        # SHOTS
        # =============================================

        "home_shots":
            to_int(
                home.get(
                    "Total Shots"
                )
            ),

        "away_shots":
            to_int(
                away.get(
                    "Total Shots"
                )
            ),

        "home_shots_on_goal":
            to_int(
                home.get(
                    "Shots on Goal"
                )
            ),

        "away_shots_on_goal":
            to_int(
                away.get(
                    "Shots on Goal"
                )
            ),

        "home_shots_off_goal":
            to_int(
                home.get(
                    "Shots off Goal"
                )
            ),

        "away_shots_off_goal":
            to_int(
                away.get(
                    "Shots off Goal"
                )
            ),

        "home_blocked_shots":
            to_int(
                home.get(
                    "Blocked Shots"
                )
            ),

        "away_blocked_shots":
            to_int(
                away.get(
                    "Blocked Shots"
                )
            ),

        "home_shots_inside_box":
            to_int(
                home.get(
                    "Shots insidebox"
                )
            ),

        "away_shots_inside_box":
            to_int(
                away.get(
                    "Shots insidebox"
                )
            ),

        "home_shots_outside_box":
            to_int(
                home.get(
                    "Shots outsidebox"
                )
            ),

        "away_shots_outside_box":
            to_int(
                away.get(
                    "Shots outsidebox"
                )
            ),

        # =============================================
        # CONTROL
        # =============================================

        "home_possession":
            to_float(
                home.get(
                    "Ball Possession"
                )
            ),

        "away_possession":
            to_float(
                away.get(
                    "Ball Possession"
                )
            ),

        "home_corners":
            to_int(
                home.get(
                    "Corner Kicks"
                )
            ),

        "away_corners":
            to_int(
                away.get(
                    "Corner Kicks"
                )
            ),

        "home_offsides":
            to_count(
                home,
                "Offsides",
            ),

        "away_offsides":
            to_count(
                away,
                "Offsides",
            ),

        "home_fouls":
            to_int(
                home.get(
                    "Fouls"
                )
            ),

        "away_fouls":
            to_int(
                away.get(
                    "Fouls"
                )
            ),

        # =============================================
        # CARDS
        # =============================================

        "home_yellow_cards":
            to_count(
                home,
                "Yellow Cards",
            ),

        "away_yellow_cards":
            to_count(
                away,
                "Yellow Cards",
            ),

        "home_red_cards":
            to_count(
                home,
                "Red Cards",
            ),

        "away_red_cards":
            to_count(
                away,
                "Red Cards",
            ),

        # =============================================
        # GOALKEEPING
        # =============================================

        "home_goalkeeper_saves":
            to_count(
                home,
                "Goalkeeper Saves",
            ),

        "away_goalkeeper_saves":
            to_count(
                away,
                "Goalkeeper Saves",
            ),

        "home_goals_prevented":
            to_float(
                home.get(
                    "goals_prevented"
                )
            ),

        "away_goals_prevented":
            to_float(
                away.get(
                    "goals_prevented"
                )
            ),

        # =============================================
        # PASSING
        # =============================================

        "home_passes":
            to_int(
                home.get(
                    "Total passes"
                )
            ),

        "away_passes":
            to_int(
                away.get(
                    "Total passes"
                )
            ),

        "home_passes_accurate":
            to_int(
                home.get(
                    "Passes accurate"
                )
            ),

        "away_passes_accurate":
            to_int(
                away.get(
                    "Passes accurate"
                )
            ),

        "home_passes_pct":
            to_float(
                home.get(
                    "Passes %"
                )
            ),

        "away_passes_pct":
            to_float(
                away.get(
                    "Passes %"
                )
            ),
    }


class Command(BaseCommand):

    help = (
        "Normalize stored API-Football "
        "RawMatchData statistics"
    )

    def add_arguments(
        self,
        parser,
    ):

        parser.add_argument(
            "--season",
            default="140:2024",
        )

    def handle(
        self,
        *args,
        **options,
    ):

        season_external_id = (
            options["season"]
        )

        ext_season = (
            ExternalSeasonId.objects
            .select_related(
                "season"
            )
            .get(
                provider=PROVIDER,
                external_id=(
                    season_external_id
                ),
            )
        )

        season = (
            ext_season.season
        )

        # =============================================
        # TEAM ID MAP
        #
        # local Team PK -> API-Football team ID
        # =============================================

        team_external_ids = dict(
            ExternalTeamId.objects
            .filter(
                provider=PROVIDER
            )
            .values_list(
                "team_id",
                "external_id",
            )
        )

        raws = (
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
            .select_related(
                "match",
                "match__home_team",
                "match__away_team",
            )
            .order_by(
                "match__start_timestamp"
            )
        )

        total_raw = (
            raws.count()
        )

        self.stdout.write("")
        self.stdout.write(
            "=" * 100
        )

        self.stdout.write(
            "API-FOOTBALL STATISTICS NORMALIZATION"
        )

        self.stdout.write(
            "=" * 100
        )

        self.stdout.write(
            f"Season:     {season}"
        )

        self.stdout.write(
            f"Raw rows:   {total_raw}"
        )

        created = 0
        updated = 0
        failed = 0
        missing_xg = 0

        for number, raw in enumerate(
            raws,
            start=1,
        ):

            match = (
                raw.match
            )

            data = (
                raw.data or {}
            )

            response = (
                data.get(
                    "response",
                    []
                )
            )

            if len(response) < 2:

                failed += 1

                self.stdout.write(
                    self.style.ERROR(
                        f"{number:03d} | "
                        f"{match} | "
                        "less than 2 team blocks"
                    )
                )

                continue

            home_external_id = (
                team_external_ids.get(
                    match.home_team_id
                )
            )

            away_external_id = (
                team_external_ids.get(
                    match.away_team_id
                )
            )

            if (
                home_external_id is None
                or
                away_external_id is None
            ):

                failed += 1

                self.stdout.write(
                    self.style.ERROR(
                        f"{number:03d} | "
                        f"{match} | "
                        "missing ExternalTeamId"
                    )
                )

                continue

            home_external_id = str(
                home_external_id
            )

            away_external_id = str(
                away_external_id
            )

            # =========================================
            # DO NOT trust response block order.
            # Match by API-Football team ID.
            # =========================================

            blocks = {}

            for block in response:

                api_team_id = (
                    block
                    .get(
                        "team",
                        {}
                    )
                    .get("id")
                )

                if api_team_id is None:
                    continue

                blocks[
                    str(api_team_id)
                ] = block

            home_block = (
                blocks.get(
                    home_external_id
                )
            )

            away_block = (
                blocks.get(
                    away_external_id
                )
            )

            if (
                home_block is None
                or
                away_block is None
            ):

                failed += 1

                api_ids = sorted(
                    blocks.keys()
                )

                self.stdout.write(
                    self.style.ERROR(
                        f"{number:03d} | "
                        f"{match} | "
                        f"team ID mismatch | "
                        f"expected="
                        f"{home_external_id},"
                        f"{away_external_id} | "
                        f"received={api_ids}"
                    )
                )

                continue

            home_stats = (
                statistics_dict(
                    home_block
                )
            )

            away_stats = (
                statistics_dict(
                    away_block
                )
            )

            values = build_values(
                home_stats,
                away_stats,
            )

            if not any(
                value is not None
                for value in values.values()
            ):
                raw.normalization_status = (
                    RawMatchData
                    .NormalizationStatus
                    .EMPTY
                )

                raw.normalized_at = (
                    timezone.now()
                )

                raw.normalization_error = ""

                raw.save(
                    update_fields=[
                        "normalization_status",
                        "normalization_error",
                        "normalized_at",
                        "updated_at",
                    ]
                )

                self.stdout.write(
                    f"{number:03d} | "
                    f"{match} | "
                    "EMPTY statistics"
                )

                continue

            if (
                values["home_xg"]
                is None
                or
                values["away_xg"]
                is None
            ):
                missing_xg += 1

            with transaction.atomic():

                obj, was_created = (
                    MatchStatistics.objects
                    .update_or_create(
                        match=match,
                        provider=PROVIDER,
                        defaults={
                            "raw_source":
                                raw,
                            **values,
                        },
                    )
                )

            if was_created:
                created += 1
            else:
                updated += 1

            self.stdout.write(
                f"{number:03d} | "
                f"{match} | "
                f"xG "
                f"{values['home_xg']} - "
                f"{values['away_xg']} | "
                f"shots "
                f"{values['home_shots']} - "
                f"{values['away_shots']}"
            )

        total_normalized = (
            MatchStatistics.objects
            .filter(
                provider=PROVIDER,
                match__season=season,
            )
            .count()
        )

        self.stdout.write("")
        self.stdout.write(
            "=" * 100
        )

        self.stdout.write(
            "RESULT"
        )

        self.stdout.write(
            "=" * 100
        )

        self.stdout.write(
            f"Raw:              "
            f"{total_raw}"
        )

        self.stdout.write(
            f"Created:          "
            f"{created}"
        )

        self.stdout.write(
            f"Updated:          "
            f"{updated}"
        )

        self.stdout.write(
            f"Failed:           "
            f"{failed}"
        )

        self.stdout.write(
            f"Missing xG:       "
            f"{missing_xg}"
        )

        self.stdout.write(
            f"Normalized total: "
            f"{total_normalized}"
        )
