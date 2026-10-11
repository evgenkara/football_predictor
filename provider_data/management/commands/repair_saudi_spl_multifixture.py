import time
from collections import Counter, defaultdict

from django.core.management.base import BaseCommand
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
        "Detect and repair Saudi SPL multi-fixture "
        "gameweeks using element-summary history."
    )

    def add_arguments(self, parser):
        parser.add_argument(
            "--gameweeks",
            nargs="+",
            type=int,
        )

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

        players = {
            str(p["id"]): p
            for p in (
                (bootstrap_s.payload or {})
                .get("elements", [])
            )
            if p.get("id") is not None
        }

        event_snapshots = (
            ProviderRawSnapshot.objects
            .filter(
                provider=provider,
                collector_version=(
                    "saudi_spl_event_live_v1"
                ),
            )
            .order_by("fetched_at")
        )

        wanted = opts.get("gameweeks")

        if wanted:
            wanted = set(wanted)

        cases = {}

        for snapshot in event_snapshots:
            gw = (
                snapshot.metadata
                or {}
            ).get("gameweek")

            if gw is None:
                try:
                    gw = int(
                        snapshot.request_key.split(
                            ":"
                        )[1]
                    )
                except Exception:
                    continue

            gw = int(gw)

            if (
                wanted
                and gw not in wanted
            ):
                continue

            payload = snapshot.payload or {}

            for element in payload.get(
                "elements",
                [],
            ):
                if not isinstance(
                    element,
                    dict,
                ):
                    continue

                pid = element.get("id")

                if pid is None:
                    continue

                explain = (
                    element.get("explain")
                    or []
                )

                fixture_ids = {
                    str(part.get("fixture"))
                    for part in explain
                    if (
                        isinstance(part, dict)
                        and part.get(
                            "fixture"
                        ) is not None
                    )
                }

                if len(fixture_ids) <= 1:
                    continue

                key = (
                    gw,
                    str(pid),
                )

                cases[key] = {
                    "gameweek":
                        gw,

                    "player_id":
                        str(pid),

                    "snapshot":
                        snapshot,

                    "element":
                        element,

                    "fixtures":
                        fixture_ids,

                    "explain":
                        explain,
                }

        # ----------------------------------------------------------
        # Determine whether each anomaly is already repaired.
        # ----------------------------------------------------------

        board = Counter()
        targets = []

        for case in cases.values():
            pid = case[
                "player_id"
            ]

            fixture_ids = case[
                "fixtures"
            ]

            full_ids = set(
                ProviderPlayerMatchObservation.objects
                .filter(
                    provider=provider,
                    external_player_id=pid,
                    external_match_id__in=(
                        fixture_ids
                    ),
                    is_complete=True,
                )
                .values_list(
                    "external_match_id",
                    flat=True,
                )
            )

            if fixture_ids.issubset(
                full_ids
            ):
                board[
                    "ALREADY_REPAIRED"
                ] += 1
            else:
                board[
                    "FETCH"
                ] += 1

                targets.append(
                    case
                )

        print()
        print("=" * 110)
        print(
            "SAUDI SPL MULTI-FIXTURE REPAIR PLAN"
        )
        print("=" * 110)

        print(
            "multi-fixture cases:",
            len(cases),
        )

        print(
            "actions:",
            dict(board),
        )

        print(
            "players requiring HTTP:",
            len({
                x["player_id"]
                for x in targets
            }),
        )

        print()

        by_gw = Counter(
            x["gameweek"]
            for x in cases.values()
        )

        for gw, n in sorted(
            by_gw.items()
        ):
            gw_fetch = sum(
                1
                for x in targets
                if x["gameweek"] == gw
            )

            print(
                f"GW {gw:<3} "
                f"multi={n:<4} "
                f"need_repair={gw_fetch}"
            )

        if opts["plan"]:
            return

        if not targets:
            print()
            print(
                "Nothing to repair."
            )
            return

        # ----------------------------------------------------------
        # One element-summary fetch can repair every outstanding
        # multi-fixture case for that player.
        # ----------------------------------------------------------

        targets_by_player = defaultdict(
            list
        )

        for case in targets:
            targets_by_player[
                case["player_id"]
            ].append(case)

        run = ProviderFetchRun.objects.create(
            provider=provider,
            capability=C.PLAYER_MATCH_STATS,
            scope_key=(
                "saudi_spl:"
                "adaptive_multifixture_repair"
            ),
            scope={
                "players":
                    len(targets_by_player),

                "cases":
                    len(targets),
            },
        )

        client = SaudiSplClient()

        counters = Counter()
        mismatch_fields = Counter()
        errors = []

        player_items = sorted(
            targets_by_player.items(),
            key=lambda x: int(x[0]),
        )

        for pos, (
            pid,
            player_cases,
        ) in enumerate(
            player_items,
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
                    (
                        "snapshots_created"
                        if created
                        else "snapshots_reused"
                    )
                ] += 1

                history = (
                    payload.get("history")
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

                repaired_cases = 0

                all_target_fixtures = set()

                for case in player_cases:
                    expected = case[
                        "fixtures"
                    ]

                    all_target_fixtures.update(
                        expected
                    )

                    top_stats = (
                        case["element"].get(
                            "stats"
                        )
                        or {}
                    )

                    missing = (
                        expected
                        - set(history_map)
                    )

                    missing_fields = []

                    for fid in expected:
                        row = history_map.get(
                            fid
                        )

                        if row is None:
                            continue

                        absent = [
                            field
                            for field
                            in STAT_FIELDS
                            if field not in row
                        ]

                        if absent:
                            missing_fields.append(
                                (
                                    fid,
                                    absent,
                                )
                            )

                    mismatches = []

                    if (
                        not missing
                        and not missing_fields
                    ):
                        for field in STAT_FIELDS:
                            top = top_stats.get(
                                field
                            )

                            if not numeric(top):
                                continue

                            split = [
                                history_map[
                                    fid
                                ].get(field)
                                for fid in expected
                            ]

                            if not all(
                                numeric(v)
                                for v in split
                            ):
                                continue

                            total = sum(split)

                            if abs(
                                total - top
                            ) > 1e-9:
                                mismatches.append(
                                    field
                                )

                                mismatch_fields[
                                    field
                                ] += 1

                    if (
                        missing
                        or missing_fields
                        or mismatches
                    ):
                        counters[
                            "validation_rejected"
                        ] += 1

                        continue

                    self.create_full_rows(
                        provider=provider,
                        snapshot=snapshot,
                        pid=pid,
                        player=(
                            players.get(pid)
                            or {}
                        ),
                        gameweek=case[
                            "gameweek"
                        ],
                        fixture_ids=expected,
                        history_map=history_map,
                        counters=counters,
                    )

                    repaired_cases += 1

                    counters[
                        "cases_repaired"
                    ] += 1

                self.snapshot_caps(
                    snapshot=snapshot,
                    payload=payload,
                    target_fixtures=(
                        all_target_fixtures
                    ),
                    safe=(
                        repaired_cases
                        == len(player_cases)
                    ),
                )

                print(
                    f"[{pos:02d}/"
                    f"{len(player_items):02d}] "
                    f"player={pid:<4} "
                    f"cases={len(player_cases)} "
                    f"repaired={repaired_cases}"
                )

            except Exception as exc:
                counters[
                    "processing_error"
                ] += 1

                errors.append({
                    "player_id":
                        pid,
                    "error":
                        str(exc)[:1000],
                })

                print(
                    f"player={pid} ERROR {exc}"
                )

            if (
                pos < len(player_items)
                and opts["sleep"] > 0
            ):
                time.sleep(
                    opts["sleep"]
                )

        run.request_count = (
            counters["http_success"]
            + counters[
                "processing_error"
            ]
        )

        run.success_count = (
            counters["http_success"]
        )

        run.error_count = (
            counters[
                "processing_error"
            ]
        )

        if (
            run.error_count == 0
            and counters[
                "validation_rejected"
            ] == 0
        ):
            run.status = (
                FetchRunStatus.SUCCESS
            )

        elif run.success_count > 0:
            run.status = (
                FetchRunStatus.PARTIAL
            )

        else:
            run.status = (
                FetchRunStatus.FAILED
            )

        run.finished_at = (
            timezone.now()
        )

        run.metadata = {
            "counters":
                dict(counters),

            "aggregate_mismatch_fields":
                dict(mismatch_fields),

            "errors":
                errors,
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
        print("REPAIR RESULT")
        print("=" * 110)

        for key, value in sorted(
            counters.items()
        ):
            print(
                f"{key:<35}{value}"
            )

        print(
            "mismatch fields:",
            dict(mismatch_fields),
        )

        print(
            "run status:",
            run.status,
        )

    def create_full_rows(
        self,
        *,
        provider,
        snapshot,
        pid,
        player,
        gameweek,
        fixture_ids,
        history_map,
        counters,
    ):
        links = {
            str(x.external_match_id): x
            for x in (
                ProviderMatchLink.objects
                .filter(
                    provider=provider,
                    external_match_id__in=(
                        fixture_ids
                    ),
                    is_safe=True,
                )
                .select_related("match")
            )
        }

        for fid in fixture_ids:
            row = history_map[fid]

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

            obj, created = (
                ProviderPlayerMatchObservation.objects
                .get_or_create(
                    snapshot=snapshot,
                    external_match_id=fid,
                    external_player_id=pid,
                    defaults={
                        "provider":
                            provider,

                        "match": (
                            link.match
                            if link
                            else None
                        ),

                        "external_player_code":
                            str(
                                player.get(
                                    "code"
                                )
                                or ""
                            ),

                        "external_player_opta_code":
                            str(
                                player.get(
                                    "opta_code"
                                )
                                or ""
                            ),

                        "gameweek":
                            gameweek,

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
                                    "adaptive_"
                                    "multifixture"
                                ),

                            "aggregate_validation":
                                "exact",

                            "kickoff_time":
                                row.get(
                                    "kickoff_time"
                                ),

                            "round":
                                row.get(
                                    "round"
                                ),
                        },
                    },
                )
            )

            counters[
                (
                    "full_rows_created"
                    if created
                    else "full_rows_reused"
                )
            ] += 1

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

        existing = (
            ProviderRawSnapshot.objects
            .filter(
                provider=provider,
                request_key=(
                    f"element-summary:{pid}"
                ),
                content_sha256=digest,
            )
            .first()
        )

        if existing:
            return existing, False

        obj = (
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
                request_key=(
                    f"element-summary:{pid}"
                ),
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
                            "adaptive_"
                            "multifixture_repair"
                        ),
                },
            )
        )

        return obj, True

    def snapshot_caps(
        self,
        *,
        snapshot,
        payload,
        target_fixtures,
        safe,
    ):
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

        ProviderSnapshotCapability.objects.update_or_create(
            snapshot=snapshot,
            capability=C.PLAYER_MATCH_STATS,
            defaults={
                "semantic_status": (
                    SemanticStatus.SUCCESS
                    if safe
                    else SemanticStatus.PARTIAL
                ),

                "item_count":
                    len(history),

                "quality_score": (
                    1.0
                    if safe
                    else 0.0
                ),

                "metadata": {
                    "granularity":
                        "fixture",

                    "target_fixtures":
                        sorted(
                            target_fixtures,
                            key=int,
                        ),

                    "validated_for_repair":
                        safe,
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
                },
            },
        )
