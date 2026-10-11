from __future__ import annotations

from collections import Counter

from django.core.management.base import BaseCommand
from django.db import transaction
from django.utils import timezone

from provider_data.models import (
    Provider,
    ProviderEntityLink,
    ProviderEntityType,
    ProviderLineupPlayerObservation,
    ProviderMatchLineupObservation,
    ProviderMatchLink,
    ProviderMatchStatisticsObservation,
    ProviderRawSnapshot,
    ProviderSnapshotProcessing,
)
from provider_data.normalizers.goal_api import (
    LINEUP_NORMALIZATION_VERSION,
    STATISTICS_NORMALIZATION_VERSION,
    normalize_lineup_payload,
    normalize_statistics_payload,
)


class Command(BaseCommand):
    help = (
        "Normalize stored GOAL API statistics and lineups. "
        "No provider requests are made."
    )

    def add_arguments(self, parser):
        parser.add_argument(
            "--all-safe",
            action="store_true",
            help=(
                "Normalize every safe GOAL link. "
                "Default: rescue targets only."
            ),
        )

        parser.add_argument(
            "--dry-run",
            action="store_true",
        )

        parser.add_argument(
            "--force",
            action="store_true",
        )

    def handle(self, *args, **options):
        provider = Provider.objects.get(
            slug="goal_api"
        )

        links = ProviderMatchLink.objects.filter(
            provider=provider,
            is_safe=True,
        )

        if not options["all_safe"]:
            links = links.filter(
                evidence__rescue_target=True,
            )

        links = list(
            links.select_related(
                "match",
            ).order_by(
                "source_kickoff",
                "external_match_id",
            )
        )

        counters = Counter()

        for link in links:
            stats_snapshot = (
                ProviderRawSnapshot.objects
                .filter(
                    provider=provider,
                    external_match_id=(
                        link.external_match_id
                    ),
                    capability="team_match_stats",
                    semantic_status="success",
                )
                .order_by("-id")
                .first()
            )

            lineup_snapshot = (
                ProviderRawSnapshot.objects
                .filter(
                    provider=provider,
                    external_match_id=(
                        link.external_match_id
                    ),
                    capability="lineups",
                    semantic_status="success",
                )
                .order_by("-id")
                .first()
            )

            if stats_snapshot:
                self.normalize_stats(
                    provider,
                    link,
                    stats_snapshot,
                    counters,
                    dry_run=options[
                        "dry_run"
                    ],
                    force=options[
                        "force"
                    ],
                )
            else:
                counters[
                    "stats_missing"
                ] += 1

            if lineup_snapshot:
                self.normalize_lineup(
                    provider,
                    link,
                    lineup_snapshot,
                    counters,
                    dry_run=options[
                        "dry_run"
                    ],
                    force=options[
                        "force"
                    ],
                )
            else:
                counters[
                    "lineup_missing"
                ] += 1

        print("=" * 100)
        print("GOAL NORMALIZATION")
        print("=" * 100)

        print(
            "scope:",
            (
                "all-safe"
                if options["all_safe"]
                else "rescue-only"
            ),
        )

        print(
            "links:",
            len(links),
        )

        for key in sorted(counters):
            print(
                f"{key:35} "
                f"{counters[key]}"
            )

    def normalize_stats(
        self,
        provider,
        link,
        snapshot,
        counters,
        *,
        dry_run,
        force,
    ):
        result = normalize_statistics_payload(
            snapshot.payload
        )

        counters[
            "stats_seen"
        ] += 1

        counters[
            "stats_conflicts"
        ] += result[
            "conflict_count"
        ]

        if result["is_complete"]:
            counters[
                "stats_complete"
            ] += 1
        else:
            counters[
                "stats_partial"
            ] += 1

        if dry_run:
            return

        existing = (
            ProviderMatchStatisticsObservation.objects
            .filter(
                snapshot=snapshot
            )
            .first()
        )

        if (
            existing
            and not force
            and existing.normalization_version
            == STATISTICS_NORMALIZATION_VERSION
        ):
            counters[
                "stats_cached"
            ] += 1
            return

        with transaction.atomic():
            ProviderMatchStatisticsObservation.objects.update_or_create(
                snapshot=snapshot,
                defaults={
                    "provider": provider,
                    "match": link.match,
                    "external_match_id": (
                        link.external_match_id
                    ),
                    "normalization_version": (
                        STATISTICS_NORMALIZATION_VERSION
                    ),
                    "stats": result[
                        "stats"
                    ],
                    "conflicts": result[
                        "conflicts"
                    ],
                    "source_types": result[
                        "source_types"
                    ],
                    "available_pair_count": (
                        result[
                            "available_pair_count"
                        ]
                    ),
                    "conflict_count": (
                        result[
                            "conflict_count"
                        ]
                    ),
                    "is_complete": result[
                        "is_complete"
                    ],
                    "metadata": {
                        "resolved_types": (
                            result[
                                "resolved_types"
                            ]
                        ),
                        "missing_core_types": (
                            result[
                                "missing_core_types"
                            ]
                        ),
                    },
                },
            )

            self.mark_processed(
                snapshot,
                metadata={
                    "normalizer": (
                        STATISTICS_NORMALIZATION_VERSION
                    ),
                    "conflict_count": (
                        result[
                            "conflict_count"
                        ]
                    ),
                },
            )

        counters[
            "stats_written"
        ] += 1

    def normalize_lineup(
        self,
        provider,
        link,
        snapshot,
        counters,
        *,
        dry_run,
        force,
    ):
        result = normalize_lineup_payload(
            snapshot.payload
        )

        counters[
            "lineups_seen"
        ] += 1

        if result["is_complete"]:
            counters[
                "lineups_complete"
            ] += 1
        else:
            counters[
                "lineups_partial"
            ] += 1

        counters[
            "lineup_player_rows"
        ] += len(
            result["players"]
        )

        if dry_run:
            return

        existing = (
            ProviderMatchLineupObservation.objects
            .filter(
                snapshot=snapshot
            )
            .first()
        )

        if (
            existing
            and not force
            and existing.normalization_version
            == LINEUP_NORMALIZATION_VERSION
        ):
            counters[
                "lineups_cached"
            ] += 1
            return

        player_ids = {
            row[
                "external_player_id"
            ]
            for row in result[
                "players"
            ]
            if row[
                "external_player_id"
            ]
        }

        entity_links = {
            x.external_id: x
            for x in (
                ProviderEntityLink.objects
                .filter(
                    provider=provider,
                    entity_type=(
                        ProviderEntityType.PLAYER
                    ),
                    external_id__in=player_ids,
                )
            )
        }

        with transaction.atomic():
            lineup, _ = (
                ProviderMatchLineupObservation.objects
                .update_or_create(
                    snapshot=snapshot,
                    defaults={
                        "provider": provider,
                        "match": link.match,
                        "external_match_id": (
                            link.external_match_id
                        ),
                        "normalization_version": (
                            LINEUP_NORMALIZATION_VERSION
                        ),
                        "home_formation": result[
                            "home_formation"
                        ],
                        "away_formation": result[
                            "away_formation"
                        ],
                        "home_starter_count": (
                            result[
                                "home_starter_count"
                            ]
                        ),
                        "away_starter_count": (
                            result[
                                "away_starter_count"
                            ]
                        ),
                        "home_squad_count": (
                            result[
                                "home_squad_count"
                            ]
                        ),
                        "away_squad_count": (
                            result[
                                "away_squad_count"
                            ]
                        ),
                        "is_complete": result[
                            "is_complete"
                        ],
                        "metadata": {},
                    },
                )
            )

            lineup.players.all().delete()

            objects = []

            for row in result["players"]:
                side = row["side"]

                external_team_id = (
                    link.external_home_team_id
                    if side == "home"
                    else link.external_away_team_id
                )

                objects.append(
                    ProviderLineupPlayerObservation(
                        lineup=lineup,
                        provider=provider,
                        match=link.match,
                        player_entity_link=(
                            entity_links.get(
                                row[
                                    "external_player_id"
                                ]
                            )
                        ),
                        external_match_id=(
                            link.external_match_id
                        ),
                        external_team_id=(
                            external_team_id
                        ),
                        external_player_id=(
                            row[
                                "external_player_id"
                            ]
                        ),
                        external_player_code=(
                            row[
                                "external_player_code"
                            ]
                        ),
                        player_name=(
                            row[
                                "player_name"
                            ]
                        ),
                        side=side,
                        row_index=(
                            row[
                                "row_index"
                            ]
                        ),
                        starter=(
                            row[
                                "starter"
                            ]
                        ),
                        shirt_number=(
                            row[
                                "shirt_number"
                            ]
                        ),
                        lineup_position=(
                            row[
                                "lineup_position"
                            ]
                        ),
                        position_group=(
                            row[
                                "position_group"
                            ]
                        ),
                        metadata=(
                            row[
                                "metadata"
                            ]
                        ),
                    )
                )

            ProviderLineupPlayerObservation.objects.bulk_create(
                objects
            )

            self.mark_processed(
                snapshot,
                metadata={
                    "normalizer": (
                        LINEUP_NORMALIZATION_VERSION
                    ),
                    "player_rows": len(
                        objects
                    ),
                },
            )

        counters[
            "lineups_written"
        ] += 1

    def mark_processed(
        self,
        snapshot,
        *,
        metadata,
    ):
        now = timezone.now()

        obj, _ = (
            ProviderSnapshotProcessing.objects
            .get_or_create(
                snapshot=snapshot
            )
        )

        obj.normalization_status = (
            ProviderSnapshotProcessing
            .ProcessingStatus.SUCCESS
        )

        obj.resolution_status = (
            ProviderSnapshotProcessing
            .ProcessingStatus.SUCCESS
        )

        obj.attempts += 1
        obj.last_attempt_at = now
        obj.processed_at = now
        obj.error = ""

        obj.metadata = {
            **(obj.metadata or {}),
            **metadata,
        }

        obj.save()
