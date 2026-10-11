from django.core.management.base import BaseCommand
from django.db.models import Q
from django.utils import timezone

from football.models import (
    RawMatchData,
    MatchStatistics,
    ExternalProvider,
    ExternalTeamId,
)


PROVIDER = ExternalProvider.API_FOOTBALL


def to_float(value):

    if value is None:
        return None

    if isinstance(value, str):
        value = value.strip().replace("%", "")

        if not value:
            return None

    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def to_int(value):

    value = to_float(value)

    if value is None:
        return None

    return int(value)


def stat_map(block):

    return {
        item.get("type"):
            item.get("value")
        for item
        in (
            block.get("statistics")
            or []
        )
        if item.get("type")
    }


FIELD_MAP = [
    (
        "home_xg",
        "away_xg",
        "expected_goals",
        to_float,
    ),
    (
        "home_shots",
        "away_shots",
        "Total Shots",
        to_int,
    ),
    (
        "home_shots_on_goal",
        "away_shots_on_goal",
        "Shots on Goal",
        to_int,
    ),
    (
        "home_shots_off_goal",
        "away_shots_off_goal",
        "Shots off Goal",
        to_int,
    ),
    (
        "home_blocked_shots",
        "away_blocked_shots",
        "Blocked Shots",
        to_int,
    ),
    (
        "home_shots_inside_box",
        "away_shots_inside_box",
        "Shots insidebox",
        to_int,
    ),
    (
        "home_shots_outside_box",
        "away_shots_outside_box",
        "Shots outsidebox",
        to_int,
    ),
    (
        "home_possession",
        "away_possession",
        "Ball Possession",
        to_float,
    ),
    (
        "home_corners",
        "away_corners",
        "Corner Kicks",
        to_int,
    ),
    (
        "home_offsides",
        "away_offsides",
        "Offsides",
        to_int,
    ),
    (
        "home_fouls",
        "away_fouls",
        "Fouls",
        to_int,
    ),
    (
        "home_yellow_cards",
        "away_yellow_cards",
        "Yellow Cards",
        to_int,
    ),
    (
        "home_red_cards",
        "away_red_cards",
        "Red Cards",
        to_int,
    ),
    (
        "home_goalkeeper_saves",
        "away_goalkeeper_saves",
        "Goalkeeper Saves",
        to_int,
    ),
    (
        "home_goals_prevented",
        "away_goals_prevented",
        "goals_prevented",
        to_float,
    ),
    (
        "home_passes",
        "away_passes",
        "Total passes",
        to_int,
    ),
    (
        "home_passes_accurate",
        "away_passes_accurate",
        "Passes accurate",
        to_int,
    ),
    (
        "home_passes_pct",
        "away_passes_pct",
        "Passes %",
        to_float,
    ),
]


class Command(BaseCommand):

    help = (
        "Normalize all pending API-Football "
        "statistics globally."
    )

    def add_arguments(
        self,
        parser,
    ):

        parser.add_argument(
            "--limit",
            type=int,
            default=200000,
        )

        parser.add_argument(
            "--match-id",
            type=int,
            action="append",
            default=None,
        )

    def handle(
        self,
        *args,
        **options,
    ):

        limit = options["limit"]

        qs = (
            RawMatchData.objects
            .filter(
                provider=PROVIDER,
                data_type=(
                    RawMatchData
                    .DataType
                    .STATISTICS
                ),
            )
            .filter(
                Q(
                    normalization_status=(
                        RawMatchData
                        .NormalizationStatus
                        .PENDING
                    )
                )
                |
                Q(
                    normalization_status=(
                        RawMatchData
                        .NormalizationStatus
                        .ERROR
                    ),
                    normalization_attempts__lt=3,
                )
            )
            .select_related(
                "match",
                "match__home_team",
                "match__away_team",
            )
            .order_by("id")
        )

        if options["match_id"]:
            qs = qs.filter(match_id__in=options["match_id"])

        raw_ids = list(
            qs.values_list(
                "id",
                flat=True,
            )[:limit]
        )

        self.stdout.write(
            f"Pending selected: "
            f"{len(raw_ids)}"
        )

        created = 0
        updated = 0
        empty = 0
        failed = 0
        missing_xg = 0

        batch_size = 1000

        for offset in range(
            0,
            len(raw_ids),
            batch_size,
        ):

            ids = raw_ids[
                offset:
                offset + batch_size
            ]

            raws = list(
                RawMatchData.objects
                .filter(id__in=ids)
                .select_related(
                    "match",
                    "match__home_team",
                    "match__away_team",
                )
                .order_by("id")
            )

            team_ids = set()

            for raw in raws:
                team_ids.add(
                    raw.match.home_team_id
                )
                team_ids.add(
                    raw.match.away_team_id
                )

            external_team_map = {
                row.team_id:
                    str(row.external_id)
                for row in (
                    ExternalTeamId.objects
                    .filter(
                        provider=PROVIDER,
                        team_id__in=team_ids,
                    )
                )
            }

            for raw in raws:

                raw.normalization_attempts += 1

                try:

                    response = (
                        raw.data.get(
                            "response"
                        )
                        or []
                    )

                    if len(response) < 2:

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
                                "normalization_attempts",
                                "normalization_error",
                                "normalized_at",
                                "updated_at",
                            ]
                        )

                        empty += 1
                        continue

                    match = raw.match

                    home_external = (
                        external_team_map.get(
                            match.home_team_id
                        )
                    )

                    away_external = (
                        external_team_map.get(
                            match.away_team_id
                        )
                    )

                    if (
                        home_external is None
                        or away_external is None
                    ):
                        raise RuntimeError(
                            "API-Football team mapping "
                            "missing"
                        )

                    blocks = {}

                    for block in response:

                        team_id = (
                            block.get(
                                "team",
                                {}
                            ).get("id")
                        )

                        if team_id is not None:
                            blocks[
                                str(team_id)
                            ] = block

                    home_block = (
                        blocks.get(
                            home_external
                        )
                    )

                    away_block = (
                        blocks.get(
                            away_external
                        )
                    )

                    if (
                        home_block is None
                        or away_block is None
                    ):
                        raise RuntimeError(
                            "Could not map statistics "
                            "blocks to home/away teams"
                        )

                    home_stats = (
                        stat_map(
                            home_block
                        )
                    )

                    away_stats = (
                        stat_map(
                            away_block
                        )
                    )

                    home_has_values = any(
                        value not in (None, "")
                        for value in home_stats.values()
                    )

                    away_has_values = any(
                        value not in (None, "")
                        for value in away_stats.values()
                    )

                    if (
                        not home_has_values
                        and not away_has_values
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
                                "normalization_attempts",
                                "normalization_error",
                                "normalized_at",
                                "updated_at",
                            ]
                        )

                        empty += 1
                        continue

                    defaults = {
                        "raw_source":
                            raw,
                    }

                    for (
                        home_field,
                        away_field,
                        api_name,
                        caster,
                    ) in FIELD_MAP:

                        defaults[
                            home_field
                        ] = caster(
                            home_stats.get(
                                api_name
                            )
                        )

                        defaults[
                            away_field
                        ] = caster(
                            away_stats.get(
                                api_name
                            )
                        )

                    obj, was_created = (
                        MatchStatistics.objects
                        .update_or_create(
                            match=match,
                            provider=PROVIDER,
                            defaults=defaults,
                        )
                    )

                    if was_created:
                        created += 1
                    else:
                        updated += 1

                    if (
                        obj.home_xg is None
                        or obj.away_xg is None
                    ):
                        missing_xg += 1

                    raw.normalization_status = (
                        RawMatchData
                        .NormalizationStatus
                        .SUCCESS
                    )

                    raw.normalized_at = (
                        timezone.now()
                    )

                    raw.normalization_error = ""

                    raw.save(
                        update_fields=[
                            "normalization_status",
                            "normalization_attempts",
                            "normalization_error",
                            "normalized_at",
                            "updated_at",
                        ]
                    )

                except Exception as exc:

                    raw.normalization_status = (
                        RawMatchData
                        .NormalizationStatus
                        .ERROR
                    )

                    raw.normalization_error = (
                        f"{type(exc).__name__}: "
                        f"{exc}"
                    )[:2000]

                    raw.save(
                        update_fields=[
                            "normalization_status",
                            "normalization_attempts",
                            "normalization_error",
                            "updated_at",
                        ]
                    )

                    failed += 1

            self.stdout.write(
                f"Processed: "
                f"{min(offset + batch_size, len(raw_ids))}"
                f"/{len(raw_ids)}"
            )

        total = (
            MatchStatistics.objects
            .filter(
                provider=PROVIDER
            )
            .count()
        )

        self.stdout.write("")
        self.stdout.write(
            "=" * 100
        )
        self.stdout.write("NORMALIZATION RESULT")
        self.stdout.write(
            "=" * 100
        )

        self.stdout.write(
            f"Created:          {created}"
        )
        self.stdout.write(
            f"Updated:          {updated}"
        )
        self.stdout.write(
            f"Empty statistics: {empty}"
        )
        self.stdout.write(
            f"Failed:           {failed}"
        )
        self.stdout.write(
            f"Missing xG:       {missing_xg}"
        )
        self.stdout.write(
            f"Normalized total: {total}"
        )
