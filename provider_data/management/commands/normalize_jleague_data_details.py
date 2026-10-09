from __future__ import annotations

from django.core.management.base import (
    BaseCommand,
    CommandError,
)
from django.db import transaction
from django.utils import timezone

from provider_data.models import (
    Provider,
    ProviderLineupPlayerObservation,
    ProviderMatchLineupObservation,
    ProviderMatchLink,
    ProviderMatchStatisticsObservation,
    ProviderRawSnapshot,
    ProviderSnapshotCapability,
    ProviderSnapshotProcessing,
)
from provider_data.normalizers.jleague_data_sfms02 import (
    NORMALIZATION_VERSION,
    normalize_sfms02,
)
from provider_data.raw_storage import (
    load_snapshot_html,
)


class Command(BaseCommand):
    help = (
        "Normalize J.League official "
        "SFMS02 detail snapshots."
    )

    def add_arguments(
        self,
        parser,
    ):
        parser.add_argument(
            "--snapshot-id",
            action="append",
            type=int,
            dest="snapshot_ids",
        )

        parser.add_argument(
            "--apply",
            action="store_true",
        )

    def handle(
        self,
        *args,
        **opts,
    ):
        snapshot_ids = (
            opts["snapshot_ids"]
            or []
        )

        if not snapshot_ids:
            raise CommandError(
                "Provide at least one "
                "--snapshot-id"
            )

        provider = (
            Provider.objects.get(
                slug="jleague_official"
            )
        )

        for snapshot_id in (
            snapshot_ids
        ):
            snapshot = (
                ProviderRawSnapshot.objects
                .select_related(
                    "provider"
                )
                .get(
                    id=snapshot_id
                )
            )

            if (
                snapshot.provider_id
                != provider.id
            ):
                raise CommandError(
                    f"Snapshot "
                    f"{snapshot_id} "
                    "is not jleague_official"
                )

            link = (
                ProviderMatchLink.objects
                .select_related(
                    "match",
                    "match__home_team",
                    "match__away_team",
                )
                .get(
                    provider=provider,
                    external_match_id=(
                        snapshot.external_match_id
                    ),
                    is_safe=True,
                )
            )

            html = (
                load_snapshot_html(
                    snapshot
                )
            )

            result = (
                normalize_sfms02(
                    html
                )
            )

            self._print_preview(
                snapshot,
                link,
                result,
            )

            if not opts["apply"]:
                self.stdout.write(
                    "READ ONLY — "
                    "no database writes"
                )

                self.stdout.write("")
                continue

            if not (
                result[
                    "lineup_ok"
                ]
                and result[
                    "stats_ok"
                ]
                and result[
                    "events_ok"
                ]
            ):
                raise CommandError(
                    "Normalization gate failed "
                    f"for snapshot "
                    f"{snapshot_id}"
                )

            self._apply(
                provider,
                snapshot,
                link,
                result,
            )

            self.stdout.write(
                "WRITE COMPLETE"
            )

            self.stdout.write("")

    def _print_preview(
        self,
        snapshot,
        link,
        result,
    ):
        self.stdout.write(
            "=" * 110
        )

        self.stdout.write(
            "J.LEAGUE SFMS02 "
            "NORMALIZATION PREVIEW"
        )

        self.stdout.write(
            "=" * 110
        )

        self.stdout.write(
            f"snapshot: "
            f"{snapshot.id}"
        )

        self.stdout.write(
            f"external: "
            f"{snapshot.external_match_id}"
        )

        self.stdout.write(
            f"canonical: "
            f"{link.match_id} "
            f"{link.match.home_team.name} "
            f"- "
            f"{link.match.away_team.name}"
        )

        self.stdout.write("")
        self.stdout.write(
            "LINEUP"
        )

        self.stdout.write(
            "starters: "
            f"{result['home_starter_count']} "
            f"/ "
            f"{result['away_starter_count']}"
        )

        self.stdout.write(
            "squad: "
            f"{result['home_squad_count']} "
            f"/ "
            f"{result['away_squad_count']}"
        )

        self.stdout.write("")
        self.stdout.write(
            "EVENTS"
        )

        self.stdout.write(
            "substitutions: "
            f"{len(result['substitutions'])}"
        )

        self.stdout.write(
            "yellow cards: "
            f"{len(result['yellow_cards'])}"
        )

        self.stdout.write(
            "red cards: "
            f"{len(result['red_cards'])}"
        )

        self.stdout.write(
            "unresolved events: "
            f"{len(result['unresolved_events'])}"
        )

        for event in result[
            "events"
        ]:
            if (
                event["type"]
                == "substitution"
            ):
                self.stdout.write(
                    "  SUB "
                    f"{event['side']} "
                    f"{event['raw']} "
                    f"{event['out_name']} "
                    "-> "
                    f"{event['in_name']}"
                )

            else:
                self.stdout.write(
                    "  "
                    f"{event['type']} "
                    f"{event['side']} "
                    f"{event['raw']} "
                    f"{event['player_name']}"
                )

        self.stdout.write("")
        self.stdout.write(
            "TEAM STATS"
        )

        for key in sorted(
            result["stats"]
        ):
            self.stdout.write(
                f"{key:28} "
                f"{result['stats'][key]}"
            )

        self.stdout.write("")
        self.stdout.write(
            "PLAYER IDENTITY"
        )

        self.stdout.write(
            "native player IDs: "
            f"0 / {len(result['players'])}"
        )

        self.stdout.write(
            "identity mode: "
            "team + shirt_number + "
            "Japanese player_name"
        )

        self.stdout.write("")
        self.stdout.write(
            "lineup_ok: "
            f"{result['lineup_ok']}"
        )

        self.stdout.write(
            "stats_ok: "
            f"{result['stats_ok']}"
        )

        self.stdout.write(
            "events_ok: "
            f"{result['events_ok']}"
        )

        self.stdout.write("")

    @transaction.atomic
    def _apply(
        self,
        provider,
        snapshot,
        link,
        result,
    ):
        stats = result[
            "stats"
        ]
        from provider_data.quality import lineup_quality, statistics_quality
        stats_quality = statistics_quality(stats)
        lineup_result = lineup_quality(result.get("players"))

        statistics, _ = (
            ProviderMatchStatisticsObservation
            .objects
            .update_or_create(
                snapshot=snapshot,
                defaults={
                    "provider": (
                        provider
                    ),
                    "match": (
                        link.match
                    ),
                    "external_match_id": (
                        snapshot.external_match_id
                    ),
                    "normalization_version": (
                        NORMALIZATION_VERSION
                    ),
                    "stats": stats,
                    "conflicts": {},
                    "source_types": {
                        key: (
                            "official_sfms02"
                        )
                        for key in stats
                    },
                    "available_pair_count": stats_quality["available_pair_count"],
                    "conflict_count": 0,
                    "is_complete": stats_quality["is_complete"],
                    "metadata": {
                        "surface": (
                            "SFMS02"
                        ),
                        "phase": (
                            "postmatch"
                        ),
                        "metric_set": [
                            "shots",
                            "corners",
                            "free_kicks",
                        ],
                        "surface_metric_"
                        "set_complete": True,
                        "detailed_stats_"
                        "complete": False,
                    },
                },
            )
        )

        lineup, _ = (
            ProviderMatchLineupObservation
            .objects
            .update_or_create(
                snapshot=snapshot,
                defaults={
                    "provider": (
                        provider
                    ),
                    "match": (
                        link.match
                    ),
                    "external_match_id": (
                        snapshot.external_match_id
                    ),
                    "normalization_version": (
                        NORMALIZATION_VERSION
                    ),
                    "home_formation": "",
                    "away_formation": "",
                    "home_starter_count": (
                        lineup_result["home_starter_count"]
                    ),
                    "away_starter_count": (
                        lineup_result["away_starter_count"]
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
                    "is_complete": lineup_result["is_complete"],
                    "metadata": {
                        "surface": (
                            "SFMS02"
                        ),
                        "starters_complete": (
                            True
                        ),
                        "bench_complete": (
                            True
                        ),
                        "formation_available": (
                            False
                        ),
                        "native_player_ids_"
                        "available": False,
                    },
                },
            )
        )

        (
            ProviderLineupPlayerObservation
            .objects
            .filter(
                lineup=lineup
            )
            .delete()
        )

        home_team_id = (
            link.external_home_team_id
        )

        away_team_id = (
            link.external_away_team_id
        )

        player_rows = []

        for player in result[
            "players"
        ]:
            external_team_id = (
                home_team_id
                if player["side"]
                == "home"
                else away_team_id
            )

            player_rows.append(
                ProviderLineupPlayerObservation(
                    lineup=lineup,
                    provider=provider,
                    match=link.match,
                    player_entity_link=None,
                    external_match_id=(
                        snapshot.external_match_id
                    ),
                    external_team_id=(
                        external_team_id
                    ),
                    external_player_id="",
                    external_player_code="",
                    player_name=(
                        player["name"]
                    ),
                    side=(
                        player["side"]
                    ),
                    row_index=(
                        player[
                            "row_index"
                        ]
                    ),
                    starter=(
                        player["starter"]
                    ),
                    shirt_number=(
                        player[
                            "shirt_number"
                        ]
                    ),
                    lineup_position=(
                        player[
                            "position"
                        ]
                    ),
                    position_group=(
                        player[
                            "position"
                        ]
                    ),
                    metadata={
                        "surface": (
                            "SFMS02"
                        ),
                        "identity_state": (
                            "name_only_"
                            "no_native_id"
                        ),
                        "events": (
                            player[
                                "events"
                            ]
                        ),
                    },
                )
            )

        (
            ProviderLineupPlayerObservation
            .objects
            .bulk_create(
                player_rows
            )
        )

        event_count = (
            len(
                result[
                    "substitutions"
                ]
            )
            + len(
                result[
                    "yellow_cards"
                ]
            )
            + len(
                result[
                    "red_cards"
                ]
            )
        )

        (
            ProviderSnapshotCapability
            .objects
            .update_or_create(
                snapshot=snapshot,
                capability="lineups",
                defaults={
                    "semantic_status": (
                        "success"
                    ),
                    "item_count": (
                        len(result["players"])
                    ),
                    "quality_score": 1.0,
                    "metadata": {
                        "observation_id": (
                            lineup.id
                        ),
                        "normalization_version": (
                            NORMALIZATION_VERSION
                        ),
                        "home_starters": (
                            result[
                                "home_starter_count"
                            ]
                        ),
                        "away_starters": (
                            result[
                                "away_starter_count"
                            ]
                        ),
                        "home_bench": (
                            result[
                                "home_bench_count"
                            ]
                        ),
                        "away_bench": (
                            result[
                                "away_bench_count"
                            ]
                        ),
                        "native_player_ids_"
                        "available": False,
                    },
                },
            )
        )

        (
            ProviderSnapshotCapability
            .objects
            .update_or_create(
                snapshot=snapshot,
                capability=(
                    "team_match_stats"
                ),
                defaults={
                    "semantic_status": (
                        "success"
                    ),
                    "item_count": 3,
                    "quality_score": 1.0,
                    "metadata": {
                        "observation_id": (
                            statistics.id
                        ),
                        "normalization_version": (
                            NORMALIZATION_VERSION
                        ),
                        "metrics": [
                            "shots",
                            "corners",
                            "free_kicks",
                        ],
                    },
                },
            )
        )

        (
            ProviderSnapshotCapability
            .objects
            .update_or_create(
                snapshot=snapshot,
                capability="events",
                defaults={
                    "semantic_status": (
                        "success"
                    ),
                    "item_count": (
                        event_count
                    ),
                    "quality_score": 1.0,
                    "metadata": {
                        "normalization_version": (
                            NORMALIZATION_VERSION
                        ),
                        "substitutions": (
                            result[
                                "substitutions"
                            ]
                        ),
                        "yellow_cards": (
                            result[
                                "yellow_cards"
                            ]
                        ),
                        "red_cards": (
                            result[
                                "red_cards"
                            ]
                        ),
                        "unresolved_events": [],
                        "event_observation_"
                        "model_available": (
                            False
                        ),
                    },
                },
            )
        )

        now = timezone.now()

        processing, _ = (
            ProviderSnapshotProcessing
            .objects
            .get_or_create(
                snapshot=snapshot
            )
        )

        processing.normalization_status = (
            "success"
        )

        processing.resolution_status = (
            "success"
        )

        processing.attempts = (
            processing.attempts
            + 1
        )

        processing.last_attempt_at = (
            now
        )

        processing.processed_at = (
            now
        )

        processing.error = ""

        processing.metadata = {
            **(
                processing.metadata
                or {}
            ),
            "normalization_version": (
                NORMALIZATION_VERSION
            ),
            "lineup_observation_id": (
                lineup.id
            ),
            "statistics_observation_id": (
                statistics.id
            ),
            "event_count": (
                event_count
            ),
        }

        processing.save()
