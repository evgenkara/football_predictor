from __future__ import annotations

from django.core.management.base import (
    BaseCommand,
    CommandError,
)
from django.db import transaction
from django.utils import timezone

from provider_data.raw_storage import load_snapshot_html
from provider_data.adapters.jleague_official import extract_flight

from provider_data.models import (
    ProviderEntityLink,
    ProviderEntityType,
    ProviderLineupPlayerObservation,
    ProviderMatchLineupObservation,
    ProviderMatchLink,
    ProviderMatchStatisticsObservation,
    ProviderRawSnapshot,
    ProviderSnapshotCapability,
    ResolutionDecision,
    SemanticStatus,
)
from provider_data.normalizers.jleague_official import (
    NORMALIZATION_VERSION,
    parse_score,
    parse_starting_lineup,
    parse_team_stats_html,
    visible_tokens,
)


class Command(BaseCommand):
    help = (
        "Normalize an already collected "
        "J.League official match snapshot."
    )

    def add_arguments(self, parser):
        parser.add_argument(
            "--snapshot-id",
            type=int,
            required=True,
        )

        parser.add_argument(
            "--apply",
            action="store_true",
        )

    def handle(self, *args, **opts):
        snapshot = (
            ProviderRawSnapshot.objects
            .select_related("provider")
            .get(
                id=opts["snapshot_id"],
                provider__slug=(
                    "jleague_official"
                ),
            )
        )

        try:
            link = (
                ProviderMatchLink.objects
                .select_related(
                    "match",
                    "match__home_team",
                    "match__away_team",
                )
                .get(
                    provider=snapshot.provider,
                    external_match_id=(
                        snapshot.external_match_id
                    ),
                    is_safe=True,
                )
            )
        except ProviderMatchLink.DoesNotExist:
            raise CommandError(
                "SAFE ProviderMatchLink not found."
            )

        payload = snapshot.payload or {}

        html = load_snapshot_html(
            snapshot
        )

        flight = (
            payload.get("flight")
            or extract_flight(html)
        )

        tokens = visible_tokens(
            html
        )

        home_name = (
            link.external_home_name
            or link.match.home_team.name
        )

        away_name = (
            link.external_away_name
            or link.match.away_team.name
        )

        score = parse_score(
            tokens,
            home_name,
            away_name,
        )

        lineup_data = (
            parse_starting_lineup(
                tokens,
                flight,
            )
        )

        stats = parse_team_stats_html(
            html
        )

        players = (
            lineup_data["players"]
        )

        home_players = [
            x
            for x in players
            if x.get("side")
            == "home"
        ]

        away_players = [
            x
            for x in players
            if x.get("side")
            == "away"
        ]

        print(
            "=" * 110
        )
        print(
            "J.LEAGUE NORMALIZATION PREVIEW"
        )
        print(
            "=" * 110
        )

        print(
            "snapshot:",
            snapshot.id,
        )

        print(
            "external:",
            snapshot.external_match_id,
        )

        print(
            "canonical:",
            link.match_id,
            link.match.home_team.name,
            "-",
            link.match.away_team.name,
        )

        print(
            "score:",
            score,
        )

        print(
            "formations:",
            lineup_data[
                "home_formation"
            ],
            "/",
            lineup_data[
                "away_formation"
            ],
        )

        print(
            "starters:",
            len(home_players),
            "/",
            len(away_players),
        )

        print()
        print("HOME XI")

        for row in home_players:
            print(
                row[
                    "shirt_number"
                ],
                row[
                    "position_group"
                ],
                row[
                    "external_player_id"
                ],
                row[
                    "player_name"
                ],
            )

        print()
        print("AWAY XI")

        for row in away_players:
            print(
                row[
                    "shirt_number"
                ],
                row[
                    "position_group"
                ],
                row[
                    "external_player_id"
                ],
                row[
                    "player_name"
                ],
            )

        print()
        print("TEAM STATS")

        for key in sorted(stats):
            print(
                f"{key:30}",
                stats[key],
            )

        lineup_ids = [
            row.get("external_player_id", "")
            for row in players
        ]

        nonempty_lineup_ids = [
            value
            for value in lineup_ids
            if value
        ]

        lineup_count_ok = (
            len(home_players) == 11
            and len(away_players) == 11
        )

        lineup_id_ok = (
            len(nonempty_lineup_ids) == 22
            and len(set(nonempty_lineup_ids)) == 22
        )

        lineup_ok = (
            lineup_count_ok
            and lineup_id_ok
        )

        required_stats = {
            "home_shots",
            "away_shots",
            "home_shots_on_goal",
            "away_shots_on_goal",
            "home_ball_possession",
            "away_ball_possession",
            "home_corners",
            "away_corners",
        }

        stats_ok = (
            required_stats
            <= set(stats)
        )

        print()
        print(
            "lineup_count_ok:",
            lineup_count_ok,
        )

        print(
            "lineup_id_ok:",
            lineup_id_ok,
        )

        print(
            "unique lineup IDs:",
            len(set(nonempty_lineup_ids)),
            "/",
            len(nonempty_lineup_ids),
        )

        print(
            "lineup_ok:",
            lineup_ok,
        )

        print(
            "stats_ok:",
            stats_ok,
        )

        if not opts["apply"]:
            print()
            print(
                "READ ONLY — no database writes"
            )
            return

        if not lineup_ok:
            raise CommandError(
                "Refusing write: "
                "starting XI is not 11/11."
            )

        if not stats_ok:
            raise CommandError(
                "Refusing write: "
                "required team stats missing."
            )

        provider = (
            snapshot.provider
        )

        match = link.match

        with transaction.atomic():
            # ------------------------------------------------------
            # SCORE RESCUE
            # ------------------------------------------------------

            home_score, away_score = score

            if (
                home_score is not None
                and away_score is not None
            ):
                link.source_home_score = (
                    home_score
                )

                link.source_away_score = (
                    away_score
                )

                link.save(
                    update_fields=[
                        "source_home_score",
                        "source_away_score",
                    ]
                )

            # ------------------------------------------------------
            # TEAM STATS
            # ------------------------------------------------------

            from provider_data.quality import lineup_quality, statistics_quality
            stats_quality = statistics_quality(stats)
            lineup_quality_result = lineup_quality(players)
            source_types = {
                key: (
                    "jleague_official_"
                    "full_time"
                )
                for key in stats
            }

            stat_obs, _ = (
                ProviderMatchStatisticsObservation.objects
                .update_or_create(
                    snapshot=snapshot,
                    defaults={
                        "provider": provider,
                        "match": match,
                        "external_match_id": (
                            snapshot.external_match_id
                        ),
                        "normalization_version": (
                            NORMALIZATION_VERSION
                        ),
                        "stats": stats,
                        "conflicts": {},
                        "source_types": (
                            source_types
                        ),
                        "available_pair_count": stats_quality["available_pair_count"],
                        "conflict_count": 0,
                        "is_complete": stats_quality["is_complete"],
                        "metadata": {
                            "source": (
                                "official_match_page"
                            ),
                            "phase": (
                                "postmatch"
                            ),
                            "summary_complete": True,
                            "detailed_complete": False,
                        },
                    },
                )
            )

            ProviderSnapshotCapability.objects.update_or_create(
                snapshot=snapshot,
                capability="team_match_stats",
                defaults={
                    "semantic_status": (
                        SemanticStatus.SUCCESS
                    ),
                    "item_count": (
                        len(stats) // 2
                    ),
                    "quality_score": 1.0,
                    "metadata": {
                        "normalization_version": (
                            NORMALIZATION_VERSION
                        ),
                        "observation_id": (
                            stat_obs.id
                        ),
                    },
                },
            )

            # ------------------------------------------------------
            # LINEUP
            # ------------------------------------------------------

            lineup_obs, _ = (
                ProviderMatchLineupObservation.objects
                .update_or_create(
                    snapshot=snapshot,
                    defaults={
                        "provider": provider,
                        "match": match,
                        "external_match_id": (
                            snapshot.external_match_id
                        ),
                        "normalization_version": (
                            NORMALIZATION_VERSION
                        ),
                        "home_formation": (
                            lineup_data[
                                "home_formation"
                            ]
                        ),
                        "away_formation": (
                            lineup_data[
                                "away_formation"
                            ]
                        ),
                        "home_starter_count": lineup_quality_result["home_starter_count"],
                        "away_starter_count": lineup_quality_result["away_starter_count"],
                        "home_squad_count": 11,
                        "away_squad_count": 11,
                        # Starting XI complete,
                        # bench not normalized yet.
                        "is_complete": lineup_quality_result["is_complete"],
                        "metadata": {
                            "starters_complete": True,
                            "bench_complete": False,
                            "source": (
                                "official_match_page"
                            ),
                        },
                    },
                )
            )

            ProviderLineupPlayerObservation.objects.filter(
                lineup=lineup_obs
            ).delete()

            now = timezone.now()

            for row in players:
                player_link = None

                player_id = row[
                    "external_player_id"
                ]

                if player_id:
                    player_link, _ = (
                        ProviderEntityLink.objects
                        .update_or_create(
                            provider=provider,
                            entity_type=(
                                ProviderEntityType.PLAYER
                            ),
                            external_id=(
                                player_id
                            ),
                            defaults={
                                "external_name": (
                                    row[
                                        "player_name"
                                    ]
                                ),
                                "parent_external_id": "",
                                "decision": (
                                    ResolutionDecision.UNRESOLVED
                                ),
                                "resolution_method": "",
                                "confidence": None,
                                "is_verified": False,
                                "evidence": {
                                    "source_snapshot_id": (
                                        snapshot.id
                                    ),
                                    "source": (
                                        "official_lineup"
                                    ),
                                },
                                "last_seen_at": now,
                            },
                        )
                    )

                ProviderLineupPlayerObservation.objects.create(
                    lineup=lineup_obs,
                    provider=provider,
                    match=match,
                    player_entity_link=(
                        player_link
                    ),
                    external_match_id=(
                        snapshot.external_match_id
                    ),
                    external_team_id="",
                    external_player_id=(
                        player_id
                    ),
                    external_player_code="",
                    player_name=(
                        row[
                            "player_name"
                        ]
                    ),
                    side=row["side"],
                    row_index=(
                        row["row_index"]
                    ),
                    starter=True,
                    shirt_number=(
                        row[
                            "shirt_number"
                        ]
                    ),
                    lineup_position=(
                        row[
                            "position_group"
                        ]
                    ),
                    position_group=(
                        row[
                            "position_group"
                        ]
                    ),
                    metadata={
                        "source": (
                            "official_match_page"
                        ),
                    },
                )

            ProviderSnapshotCapability.objects.update_or_create(
                snapshot=snapshot,
                capability="lineups",
                defaults={
                    "semantic_status": (
                        SemanticStatus.PARTIAL
                    ),
                    "item_count": 22,
                    "quality_score": 0.85,
                    "metadata": {
                        "normalization_version": (
                            NORMALIZATION_VERSION
                        ),
                        "observation_id": (
                            lineup_obs.id
                        ),
                        "starters_complete": True,
                        "bench_complete": False,
                    },
                },
            )

        print()
        print(
            "WRITE COMPLETE"
        )
        print(
            "statistics observation:",
            stat_obs.id,
        )
        print(
            "lineup observation:",
            lineup_obs.id,
        )
