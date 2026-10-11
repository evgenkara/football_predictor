from __future__ import annotations

from collections import Counter

from django.core.management.base import BaseCommand
from django.db import transaction
from django.utils import timezone

from football.models import (
    MatchStatistics,
    RawMatchData,
)


TARGETS = {
    (96, 2023),  # J2
    (96, 2024),
    (96, 2025),
    (87, 2023),  # J3
    (87, 2024),
    (87, 2025),
}


EXCLUDED_DERIVED_FIELDS = {
    "id",
    "created_at",
    "updated_at",
    "match",
    "provider",
    "raw_source",
}


STAT_FIELDS = [
    field.name
    for field in MatchStatistics._meta.fields
    if field.name not in EXCLUDED_DERIVED_FIELDS
]


def payload_is_two_empty_stat_blocks(data):
    if not isinstance(data, dict):
        return False

    response = data.get("response")

    if not isinstance(response, list):
        return False

    if len(response) < 2:
        return False

    blocks = response[:2]

    for block in blocks:
        if not isinstance(block, dict):
            return False

        statistics = block.get(
            "statistics"
        )

        if not isinstance(
            statistics,
            list,
        ):
            return False

        if len(statistics) != 0:
            return False

    return True


def derived_is_fully_empty(obj):
    return all(
        getattr(
            obj,
            field_name,
        ) is None
        for field_name in STAT_FIELDS
    )


class Command(BaseCommand):
    help = (
        "Repair proven API-Football ghost "
        "MatchStatistics rows for J2/J3 "
        "2023-2025."
    )

    def add_arguments(
        self,
        parser,
    ):
        parser.add_argument(
            "--apply",
            action="store_true",
        )

    def handle(
        self,
        *args,
        **options,
    ):
        apply = options["apply"]

        qs = (
            RawMatchData.objects
            .filter(
                provider="api_football",
                data_type="statistics",
                match__tournament_id__in=[
                    87,
                    96,
                ],
                match__start_timestamp__year__in=[
                    2023,
                    2024,
                    2025,
                ],
            )
            .select_related(
                "match",
                "match__tournament",
            )
            .order_by(
                "match__start_timestamp",
                "match_id",
            )
        )

        raw_total = 0
        two_empty_blocks = []
        ghosts = []
        empty_without_derived = []
        conflicts = []

        by_scope = Counter()
        ghost_by_scope = Counter()
        status_before = Counter()

        for raw in qs.iterator(
            chunk_size=1000
        ):
            key = (
                raw.match.tournament_id,
                raw.match.start_timestamp.year,
            )

            if key not in TARGETS:
                continue

            raw_total += 1

            if not (
                payload_is_two_empty_stat_blocks(
                    raw.data
                )
            ):
                continue

            two_empty_blocks.append(
                raw
            )

            by_scope[key] += 1

            status_before[
                raw.normalization_status
            ] += 1

            derived = (
                MatchStatistics.objects
                .filter(
                    raw_source=raw,
                    provider="api_football",
                )
                .first()
            )

            if derived is None:
                empty_without_derived.append(
                    raw
                )
                continue

            if not derived_is_fully_empty(
                derived
            ):
                conflicts.append(
                    (
                        raw,
                        derived,
                    )
                )
                continue

            ghosts.append(
                (
                    raw,
                    derived,
                )
            )

            ghost_by_scope[
                key
            ] += 1

        print("=" * 120)
        print(
            "API-FOOTBALL GHOST STATISTICS REPAIR"
        )
        print("=" * 120)

        print(
            "target raw statistics rows:",
            raw_total,
        )

        print(
            "two-empty-block payloads:",
            len(two_empty_blocks),
        )

        print(
            "proven ghost derived rows:",
            len(ghosts),
        )

        print(
            "empty payloads without derived row:",
            len(
                empty_without_derived
            ),
        )

        print(
            "non-empty derived conflicts:",
            len(conflicts),
        )

        print(
            "status before:",
            dict(status_before),
        )

        print()
        print("PER SCOPE")

        for tournament_id, year in sorted(
            TARGETS
        ):
            league = (
                "J2"
                if tournament_id == 96
                else "J3"
            )

            key = (
                tournament_id,
                year,
            )

            print(
                league,
                year,
                "empty_payloads=",
                by_scope[key],
                "ghost_rows=",
                ghost_by_scope[key],
            )

        if conflicts:
            print()
            print(
                "CONFLICTS — WILL NOT APPLY"
            )

            for raw, derived in (
                conflicts[:20]
            ):
                nonnull = {
                    field_name: getattr(
                        derived,
                        field_name,
                    )
                    for field_name in (
                        STAT_FIELDS
                    )
                    if getattr(
                        derived,
                        field_name,
                    ) is not None
                }

                print(
                    raw.match_id,
                    raw.id,
                    nonnull,
                )

            print()
            print(
                "SAFE_TO_APPLY: False"
            )

            return

        print()
        print(
            "SAFE_TO_APPLY:",
            True,
        )

        if not apply:
            print(
                "READ ONLY — no database writes"
            )
            return

        raw_ids = [
            raw.id
            for raw in two_empty_blocks
        ]

        derived_ids = [
            derived.id
            for _, derived in ghosts
        ]

        with transaction.atomic():
            deleted_expected = len(
                derived_ids
            )

            if derived_ids:
                (
                    MatchStatistics.objects
                    .filter(
                        id__in=derived_ids
                    )
                    .delete()
                )

            now = timezone.now()

            updated_raw = (
                RawMatchData.objects
                .filter(
                    id__in=raw_ids
                )
                .update(
                    normalization_status=(
                        RawMatchData
                        .NormalizationStatus
                        .EMPTY
                    ),
                    normalization_error="",
                    normalized_at=now,
                )
            )

        print()
        print("=" * 120)
        print("WRITE COMPLETE")
        print("=" * 120)

        print(
            "derived ghost rows removed:",
            deleted_expected,
        )

        print(
            "raw rows marked empty:",
            updated_raw,
        )

        remaining_ghosts = 0

        for raw in (
            RawMatchData.objects
            .filter(
                id__in=raw_ids
            )
            .iterator(
                chunk_size=1000
            )
        ):
            derived = (
                MatchStatistics.objects
                .filter(
                    raw_source=raw,
                    provider="api_football",
                )
                .first()
            )

            if (
                derived is not None
                and derived_is_fully_empty(
                    derived
                )
            ):
                remaining_ghosts += 1

        print(
            "remaining ghosts:",
            remaining_ghosts,
        )

        print(
            "REPAIR_OK:",
            remaining_ghosts == 0,
        )
