import time
from collections import Counter, defaultdict

from django.core.management.base import BaseCommand, CommandError
from django.utils import timezone

from provider_data.adapters.saudi_spl import (
    SaudiSplClient,
    clean_headers,
    sha256,
)

from provider_data.models import (
    FetchRunStatus,
    ObservationPhase,
    Provider,
    ProviderCapabilityCode as C,
    ProviderFetchRun,
    ProviderMatchLink,
    ProviderPlayerMatchObservation,
    ProviderRawSnapshot,
    ProviderSnapshotCapability,
    SemanticStatus,
)


GAMEWEEK = 4


STAT_FIELDS = [
    "minutes",
    "goals_scored",
    "assists",
    "clean_sheets",
    "goals_conceded",
    "penalties_saved",
    "penalties_missed",
    "yellow_cards",
    "red_cards",
    "saves",
    "own_goals",
    "bonus",
    "fmmp",
    "winning_goals",
    "won_tackle",
    "accurate_pass",
    "clearances_blocks_interceptions",
    "shot_target",
    "big_chance_created",
    "big_chance_missed",
    "performance_index",
    "total_points",
]


def numeric(value):
    return (
        isinstance(value, (int, float))
        and not isinstance(value, bool)
    )


class Command(BaseCommand):
    help = (
        "Repair Saudi SPL GW4 double-gameweek "
        "player stats using element-summary history."
    )

    def add_arguments(self, parser):
        parser.add_argument(
            "--plan",
            action="store_true",
        )

        parser.add_argument(
            "--sleep",
            type=float,
            default=1.0,
        )

    def handle(self, *args, **opts):

        provider = Provider.objects.get(
            slug="saudi_spl_fantasy"
        )

        bootstrap_s = (
            ProviderRawSnapshot.objects
            .filter(
                provider=provider,
                request_key="bootstrap-static",
            )
            .order_by("-fetched_at")
            .first()
        )

        event_s = (
            ProviderRawSnapshot.objects
            .filter(
                provider=provider,
                request_key="event:4:live",
            )
            .order_by("-fetched_at")
            .first()
        )

        if bootstrap_s is None:
            raise CommandError(
                "bootstrap-static snapshot missing"
            )

        if event_s is None:
            raise CommandError(
                "event:4:live snapshot missing"
            )

        bootstrap = bootstrap_s.payload or {}
        event_payload = event_s.payload or {}

        players = {
            str(p["id"]): p
            for p in bootstrap.get(
                "elements",
                [],
            )
            if p.get("id") is not None
        }

        # ----------------------------------------------------------
        # The original safe partial evidence defines the exact
        # player/fixture population we are repairing.
        # ----------------------------------------------------------

        partial_rows = (
            ProviderPlayerMatchObservation.objects
            .filter(
                provider=provider,
                gameweek=GAMEWEEK,
                is_complete=False,
            )
            .values_list(
                "external_player_id",
                "external_match_id",
            )
        )

        targets = defaultdict(set)

        for pid, fixture_id in partial_rows:
            targets[str(pid)].add(
                str(fixture_id)
            )

        # Only genuine multi-fixture players.
        targets = {
            pid: fixtures
            for pid, fixtures in targets.items()
            if len(fixtures) > 1
        }

        event_elements = {
            str(e["id"]): e
            for e in event_payload.get(
                "elements",
                [],
            )
            if (
                isinstance(e, dict)
                and e.get("id") is not None
            )
        }

        target_fixture_ids = set()

        for fixture_ids in targets.values():
            target_fixture_ids.update(
                fixture_ids
            )

        links = {
            str(link.external_match_id): link
            for link in (
                ProviderMatchLink.objects
                .filter(
                    provider=provider,
                    external_match_id__in=(
                        target_fixture_ids
                    ),
                    is_safe=True,
                )
                .select_related("match")
            )
        }

        print()
        print("=" * 110)
        print(
            "SAUDI SPL E3.1 — GW4 TARGETED REPAIR"
        )
        print("=" * 110)

        print(
            "target players:",
            len(targets),
        )

        print(
            "target player-fixture pairs:",
            sum(
                len(x)
                for x in targets.values()
            ),
        )

        print(
            "target fixtures:",
            sorted(
                target_fixture_ids,
                key=int,
            ),
        )

        print(
            "safe canonical fixture links:",
            len(links),
        )

        pair_patterns = Counter(
            tuple(
                sorted(
                    x,
                    key=int,
                )
            )
            for x in targets.values()
        )

        print(
            "patterns:",
            dict(pair_patterns),
        )

        if opts["plan"]:
            return

        run = ProviderFetchRun.objects.create(
            provider=provider,
            capability=C.PLAYER_MATCH_STATS,
            scope_key=(
                "saudi_spl:gw4:"
                "element_summary_repair"
            ),
            scope={
                "gameweek": GAMEWEEK,
                "players": len(targets),
                "mode":
                    "targeted_double_gameweek_repair",
            },
        )

        client = SaudiSplClient()

        counters = Counter()
        mismatch_fields = Counter()
        errors = []

        sorted_targets = sorted(
            targets.items(),
            key=lambda item: int(
                item[0]
            ),
        )

        for pos, (
            pid,
            expected_fixtures,
        ) in enumerate(
            sorted_targets,
            start=1,
        ):
            try:
                response = (
                    client.element_summary(
                        int(pid)
                    )
                )

                counters[
                    "http_success"
                ] += 1

                payload = client.json(
                    response
                )

                snapshot, created = (
                    self.store_snapshot(
                        provider=provider,
                        run=run,
                        pid=pid,
                        response=response,
                        payload=payload,
                    )
                )

                counters[
                    "snapshots_created"
                    if created
                    else "snapshots_reused"
                ] += 1

                history = (
                    payload.get("history")
                    or []
                )

                history_past = (
                    payload.get(
                        "history_past"
                    )
                    or []
                )

                history_map = {
                    str(row.get("fixture")):
                        row
                    for row in history
                    if (
                        isinstance(row, dict)
                        and row.get(
                            "fixture"
                        ) is not None
                    )
                }

                missing_fixtures = (
                    expected_fixtures
                    - set(history_map)
                )

                missing_fields = []

                for fid in expected_fixtures:
                    row = history_map.get(
                        fid
                    )

                    if row is None:
                        continue

                    missing = [
                        field
                        for field in STAT_FIELDS
                        if field not in row
                    ]

                    if missing:
                        missing_fields.append(
                            (
                                fid,
                                missing,
                            )
                        )

                top_element = (
                    event_elements.get(pid)
                    or {}
                )

                top_stats = (
                    top_element.get("stats")
                    or {}
                )

                mismatches = []

                if (
                    not missing_fixtures
                    and not missing_fields
                ):
                    for field in STAT_FIELDS:

                        top_value = (
                            top_stats.get(field)
                        )

                        if not numeric(
                            top_value
                        ):
                            continue

                        split_values = [
                            history_map[
                                fid
                            ].get(field)
                            for fid
                            in expected_fixtures
                        ]

                        if not all(
                            numeric(v)
                            for v in split_values
                        ):
                            continue

                        split_sum = sum(
                            split_values
                        )

                        if abs(
                            split_sum
                            - top_value
                        ) > 1e-9:
                            mismatches.append({
                                "field":
                                    field,

                                "top":
                                    top_value,

                                "split":
                                    split_sum,
                            })

                            mismatch_fields[
                                field
                            ] += 1

                safe = (
                    not missing_fixtures
                    and not missing_fields
                    and not mismatches
                )

                if not safe:
                    counters[
                        "validation_rejected"
                    ] += 1

                    self.snapshot_capabilities(
                        snapshot=snapshot,
                        history=history,
                        history_past=history_past,
                        expected_fixtures=(
                            expected_fixtures
                        ),
                        safe=False,
                        reason={
                            "missing_fixtures":
                                sorted(
                                    missing_fixtures,
                                    key=int,
                                ),

                            "missing_fields":
                                missing_fields,

                            "aggregate_mismatches":
                                mismatches,
                        },
                    )

                    print(
                        f"[{pos:02d}/"
                        f"{len(sorted_targets):02d}] "
                        f"player={pid:<4} "
                        "REJECT "
                        f"missing_fixture="
                        f"{len(missing_fixtures)} "
                        f"missing_fields="
                        f"{len(missing_fields)} "
                        f"mismatch="
                        f"{len(mismatches)}"
                    )

                    continue

                created_obs = 0
                reused_obs = 0
                played_obs = 0

                player_raw = (
                    players.get(pid)
                    or {}
                )

                for fid in sorted(
                    expected_fixtures,
                    key=int,
                ):
                    row = history_map[
                        fid
                    ]

                    stats = {
                        field:
                            row.get(field)
                        for field in STAT_FIELDS
                    }

                    minutes = stats.get(
                        "minutes"
                    )

                    played = bool(
                        numeric(minutes)
                        and minutes > 0
                    )

                    link = links.get(fid)

                    match = (
                        link.match
                        if link is not None
                        else None
                    )

                    obs, obs_created = (
                        ProviderPlayerMatchObservation.objects
                        .get_or_create(
                            snapshot=snapshot,
                            external_match_id=fid,
                            external_player_id=pid,
                            defaults={
                                "provider":
                                    provider,

                                "match":
                                    match,

                                "external_player_code":
                                    str(
                                        player_raw.get(
                                            "code"
                                        )
                                        or ""
                                    ),

                                "external_player_opta_code":
                                    str(
                                        player_raw.get(
                                            "opta_code"
                                        )
                                        or ""
                                    ),

                                "gameweek":
                                    GAMEWEEK,

                                "played":
                                    played,

                                "minutes": (
                                    int(minutes)
                                    if numeric(
                                        minutes
                                    )
                                    else None
                                ),

                                "modified":
                                    bool(
                                        row.get(
                                            "modified"
                                        )
                                    ),

                                "is_complete":
                                    True,

                                "stats":
                                    stats,

                                "metadata": {
                                    "assignment":
                                        (
                                            "element_summary_"
                                            "fixture_history"
                                        ),

                                    "repair":
                                        (
                                            "gw4_double_"
                                            "gameweek"
                                        ),

                                    "round":
                                        row.get(
                                            "round"
                                        ),

                                    "kickoff_time":
                                        row.get(
                                            "kickoff_time"
                                        ),

                                    "opponent_team":
                                        row.get(
                                            "opponent_team"
                                        ),

                                    "was_home":
                                        row.get(
                                            "was_home"
                                        ),

                                    "team_h_score":
                                        row.get(
                                            "team_h_score"
                                        ),

                                    "team_a_score":
                                        row.get(
                                            "team_a_score"
                                        ),

                                    "aggregate_validation":
                                        "exact",

                                    "source":
                                        (
                                            "element-summary/"
                                            f"{pid}"
                                        ),
                                },
                            },
                        )
                    )

                    if obs_created:
                        created_obs += 1
                    else:
                        reused_obs += 1

                    if played:
                        played_obs += 1

                counters[
                    "players_validated"
                ] += 1

                counters[
                    "full_observations_created"
                ] += created_obs

                counters[
                    "full_observations_reused"
                ] += reused_obs

                counters[
                    "full_played_observations"
                ] += played_obs

                self.snapshot_capabilities(
                    snapshot=snapshot,
                    history=history,
                    history_past=history_past,
                    expected_fixtures=(
                        expected_fixtures
                    ),
                    safe=True,
                    reason={
                        "aggregate_validation":
                            "exact",
                    },
                )

                print(
                    f"[{pos:02d}/"
                    f"{len(sorted_targets):02d}] "
                    f"player={pid:<4} "
                    f"PASS "
                    f"fixtures="
                    f"{sorted(expected_fixtures, key=int)} "
                    f"created={created_obs} "
                    f"played={played_obs}"
                )

            except Exception as exc:
                counters[
                    "http_or_processing_error"
                ] += 1

                errors.append({
                    "player_id":
                        pid,
                    "error":
                        str(exc)[:1000],
                })

                print(
                    f"[{pos:02d}/"
                    f"{len(sorted_targets):02d}] "
                    f"player={pid} ERROR {exc}"
                )

            if (
                pos < len(sorted_targets)
                and opts["sleep"] > 0
            ):
                time.sleep(
                    opts["sleep"]
                )

        run.request_count = (
            counters["http_success"]
            + counters[
                "http_or_processing_error"
            ]
        )

        run.success_count = (
            counters["http_success"]
        )

        run.error_count = (
            counters[
                "http_or_processing_error"
            ]
        )

        rejected = counters[
            "validation_rejected"
        ]

        if run.success_count == 0:
            run.status = (
                FetchRunStatus.FAILED
            )

        elif (
            run.error_count > 0
            or rejected > 0
        ):
            run.status = (
                FetchRunStatus.PARTIAL
            )

        else:
            run.status = (
                FetchRunStatus.SUCCESS
            )

        run.finished_at = (
            timezone.now()
        )

        run.metadata = {
            "gameweek":
                GAMEWEEK,

            "target_players":
                len(targets),

            "target_pairs":
                sum(
                    len(x)
                    for x in targets.values()
                ),

            "counters":
                dict(counters),

            "aggregate_mismatch_fields":
                dict(mismatch_fields),

            "errors":
                errors,

            "coverage_note":
                (
                    "Targeted anomaly repair; "
                    "not representative provider "
                    "coverage sampling."
                ),
        }

        run.save(
            update_fields=[
                "request_count",
                "success_count",
                "error_count",
                "status",
                "finished_at",
                "metadata",
            ]
        )

        print()
        print("=" * 110)
        print("E3.1 REPAIR RESULT")
        print("=" * 110)

        for key, value in sorted(
            counters.items()
        ):
            print(
                f"{key:<36}{value}"
            )

        print(
            "aggregate mismatch fields:",
            dict(mismatch_fields),
        )

        print("run:", run.id)
        print("status:", run.status)

    def store_snapshot(
        self,
        *,
        provider,
        run,
        pid,
        response,
        payload,
    ):
        digest = sha256(
            response.content
        )

        request_key = (
            f"element-summary:{pid}"
        )

        existing = (
            ProviderRawSnapshot.objects
            .filter(
                provider=provider,
                request_key=request_key,
                content_sha256=digest,
            )
            .first()
        )

        if existing is not None:
            return existing, False

        snapshot = (
            ProviderRawSnapshot.objects
            .create(
                provider=provider,
                fetch_run=run,
                capability=(
                    C.PLAYER_MATCH_STATS
                ),
                phase=(
                    ObservationPhase.UNKNOWN
                ),
                endpoint=(
                    f"/element-summary/"
                    f"{pid}/"
                ),
                request_key=request_key,
                request_params={
                    "player_id":
                        int(pid),
                },
                fetched_at=(
                    timezone.now()
                ),
                http_status=(
                    response.status_code
                ),
                semantic_status=(
                    SemanticStatus.SUCCESS
                ),
                payload=payload,
                payload_size_bytes=(
                    len(response.content)
                ),
                content_sha256=digest,
                response_headers=(
                    clean_headers(
                        response
                    )
                ),
                collector_version=(
                    "saudi_spl_element_summary_v1"
                ),
                schema_version=(
                    "saudi_spl_element_summary_v1"
                ),
                metadata={
                    "player_id":
                        int(pid),

                    "collection_mode":
                        (
                            "targeted_gw4_"
                            "double_gameweek_repair"
                        ),
                },
            )
        )

        return snapshot, True

    def snapshot_capabilities(
        self,
        *,
        snapshot,
        history,
        history_past,
        expected_fixtures,
        safe,
        reason,
    ):
        found = {
            str(row.get("fixture"))
            for row in history
            if (
                isinstance(row, dict)
                and row.get(
                    "fixture"
                ) is not None
            )
        }

        target_found = len(
            expected_fixtures
            & found
        )

        ProviderSnapshotCapability.objects.update_or_create(
            snapshot=snapshot,
            capability=(
                C.PLAYER_MATCH_STATS
            ),
            defaults={
                "semantic_status": (
                    SemanticStatus.SUCCESS
                    if safe
                    else SemanticStatus.PARTIAL
                ),

                "item_count":
                    len(history),

                "quality_score": (
                    target_found
                    / len(expected_fixtures)
                    if expected_fixtures
                    else 0.0
                ),

                "metadata": {
                    "granularity":
                        "fixture",

                    "current_history_rows":
                        len(history),

                    "target_fixtures":
                        sorted(
                            expected_fixtures,
                            key=int,
                        ),

                    "target_rows_found":
                        target_found,

                    "validated_for_repair":
                        safe,

                    "validation":
                        reason,
                },
            },
        )

        ProviderSnapshotCapability.objects.update_or_create(
            snapshot=snapshot,
            capability=(
                C.HISTORICAL_PLAYER_STATS
            ),
            defaults={
                "semantic_status": (
                    SemanticStatus.SUCCESS
                    if history_past
                    else SemanticStatus.EMPTY
                ),

                "item_count":
                    len(history_past),

                "quality_score": (
                    1.0
                    if history_past
                    else 0.0
                ),

                "metadata": {
                    "granularity":
                        "season_aggregate",

                    "match_level":
                        False,

                    "warning":
                        (
                            "history_past has no "
                            "fixture/kickoff identity"
                        ),
                },
            },
        )
