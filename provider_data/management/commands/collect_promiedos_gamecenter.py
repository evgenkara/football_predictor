import json
import math
import time
from collections import Counter, defaultdict
from datetime import date

from django.core.management.base import BaseCommand, CommandError
from django.db.models import Sum
from django.utils import timezone

from football.models import (
    ExternalProvider,
    RawMatchData,
)

from provider_data.adapters.promiedos import (
    analyze_gamecenter,
    get_gamecenter,
    is_finished,
    iter_games,
    json_sha256,
    sanitized_headers,
)

from provider_data.models import (
    FetchRunStatus,
    ObservationPhase,
    Provider,
    ProviderCapabilityCode as C,
    ProviderCoverageLedger,
    ProviderFetchRun,
    ProviderMatchLink,
    ProviderRawSnapshot,
    ProviderSnapshotCapability,
    SemanticStatus,
)


def api_response(raw):
    if raw is None:
        return []

    data = raw.data or {}

    if not isinstance(data, dict):
        return []

    value = data.get("response") or []

    return (
        value
        if isinstance(value, list)
        else []
    )


def api_stats_good(raw):
    blocks = api_response(raw)

    if len(blocks) < 2:
        return False

    concrete = 0

    for block in blocks[:2]:
        if not isinstance(block, dict):
            continue

        stats = block.get("statistics") or []

        for item in stats:
            if (
                isinstance(item, dict)
                and item.get("value") is not None
            ):
                concrete += 1

    return concrete >= 4


def api_lineups_good(raw):
    blocks = api_response(raw)

    if len(blocks) < 2:
        return False

    counts = []

    for block in blocks[:2]:
        if not isinstance(block, dict):
            counts.append(0)
            continue

        counts.append(
            len(block.get("startXI") or [])
        )

    return (
        len(counts) >= 2
        and counts[0] >= 11
        and counts[1] >= 11
    )


def wilson_lower_bound(successes, total, z=1.96):
    if total <= 0:
        return 0.0

    p = successes / total

    z2 = z * z

    denominator = 1 + z2 / total

    centre = (
        p
        + z2 / (2 * total)
    )

    margin = z * math.sqrt(
        (
            p * (1 - p)
            + z2 / (4 * total)
        )
        / total
    )

    return (
        centre - margin
    ) / denominator


class Command(BaseCommand):
    help = (
        "Adaptive post-match Promiedos "
        "gamecenter collector."
    )

    def add_arguments(self, parser):
        parser.add_argument(
            "--date",
            required=True,
            help="YYYY-MM-DD",
        )

        parser.add_argument(
            "--plan",
            action="store_true",
            help=(
                "Show routing decisions only. "
                "No network gamecenter calls."
            ),
        )

        parser.add_argument(
            "--max-requests",
            type=int,
            default=30,
        )

        parser.add_argument(
            "--sleep",
            type=float,
            default=1.0,
        )

    def handle(self, *args, **opts):
        try:
            day = date.fromisoformat(
                opts["date"]
            )
        except ValueError:
            raise CommandError(
                "--date must be YYYY-MM-DD"
            )

        provider = Provider.objects.get(
            slug="promiedos"
        )

        daily = (
            ProviderRawSnapshot.objects
            .filter(
                provider=provider,
                request_key=(
                    f"games:{day.isoformat()}"
                ),
            )
            .order_by("-fetched_at")
            .first()
        )

        if daily is None:
            raise CommandError(
                "No Promiedos daily snapshot for "
                f"{day}. Run collect_promiedos first."
            )

        payload = daily.payload or {}

        prom_games = {
            str(game.get("id")): (
                league,
                game,
            )
            for league, game
            in iter_games(payload)
            if game.get("id")
        }

        finished_ids = {
            external_id
            for external_id, (
                league,
                game,
            ) in prom_games.items()
            if is_finished(game)
        }

        links = list(
            ProviderMatchLink.objects
            .filter(
                provider=provider,
                external_match_id__in=(
                    finished_ids
                ),
                is_safe=True,
            )
            .select_related(
                "match",
                "match__home_team",
                "match__away_team",
                "match__tournament",
            )
        )

        match_ids = {
            link.match_id
            for link in links
        }

        raws = {
            (
                row.match_id,
                row.data_type,
            ): row
            for row in (
                RawMatchData.objects
                .filter(
                    match_id__in=match_ids,
                    provider=(
                        ExternalProvider.API_FOOTBALL
                    ),
                    data_type__in=[
                        RawMatchData.DataType.STATISTICS,
                        RawMatchData.DataType.LINEUPS,
                    ],
                )
            )
        }

        plans = []

        for link in links:
            match = link.match

            stat_raw = raws.get(
                (
                    match.id,
                    RawMatchData.DataType.STATISTICS,
                )
            )

            lineup_raw = raws.get(
                (
                    match.id,
                    RawMatchData.DataType.LINEUPS,
                )
            )

            api_stats = api_stats_good(
                stat_raw
            )

            api_lineups = api_lineups_good(
                lineup_raw
            )

            stats_policy = self.policy(
                provider=provider,
                tournament_id=(
                    match.tournament_id
                ),
                capability=(
                    C.TEAM_MATCH_STATS
                ),
                before_day=day,
            )

            lineup_policy = self.policy(
                provider=provider,
                tournament_id=(
                    match.tournament_id
                ),
                capability=C.LINEUPS,
                before_day=day,
            )

            need_stats = not api_stats
            need_lineups = not api_lineups

            # Already collected gamecenter?
            existing_gc = (
                ProviderRawSnapshot.objects
                .filter(
                    provider=provider,
                    external_match_id=(
                        link.external_match_id
                    ),
                    endpoint=(
                        f"/gamecenter/"
                        f"{link.external_match_id}"
                    ),
                )
                .exists()
            )

            reasons = []

            if need_stats:
                if stats_policy["decision"] != "SKIP":
                    reasons.append(
                        "stats:"
                        + stats_policy["decision"]
                    )

            if need_lineups:
                if (
                    lineup_policy["decision"]
                    != "SKIP"
                ):
                    reasons.append(
                        "lineups:"
                        + lineup_policy["decision"]
                    )

            if existing_gc:
                action = "ALREADY_COLLECTED"

            elif not (
                need_stats
                or need_lineups
            ):
                action = "API_GOOD"

            elif reasons:
                action = "FETCH"

            else:
                action = "POLICY_SKIP"

            plans.append({
                "link": link,
                "need_stats": need_stats,
                "need_lineups": need_lineups,
                "stats_policy": stats_policy,
                "lineup_policy": lineup_policy,
                "action": action,
                "reasons": reasons,
            })

        self.print_plan(
            day,
            finished_ids,
            links,
            plans,
        )

        if opts["plan"]:
            return

        fetch_plans = [
            p
            for p in plans
            if p["action"] == "FETCH"
        ][:opts["max_requests"]]

        run = ProviderFetchRun.objects.create(
            provider=provider,
            capability=C.TEAM_MATCH_STATS,
            scope_key=(
                f"gamecenter:{day.isoformat()}"
            ),
            scope={
                "date": day.isoformat(),
                "daily_snapshot_id": daily.id,
            },
        )

        counters = Counter()
        errors = []

        coverage = defaultdict(
            lambda: defaultdict(
                lambda: {
                    "attempted": 0,
                    "useful": 0,
                    "rescued": 0,
                }
            )
        )

        for index, plan in enumerate(
            fetch_plans,
            start=1,
        ):
            link = plan["link"]
            match = link.match

            try:
                response = get_gamecenter(
                    link.external_match_id
                )

                body = response.content

                payload = json.loads(
                    body.decode("utf-8")
                )

                digest = json_sha256(
                    body
                )

                snapshot = (
                    ProviderRawSnapshot.objects
                    .filter(
                        provider=provider,
                        request_key=(
                            "gamecenter:"
                            + link.external_match_id
                        ),
                        content_sha256=digest,
                    )
                    .first()
                )

                if snapshot is None:
                    snapshot = (
                        ProviderRawSnapshot.objects
                        .create(
                            provider=provider,
                            fetch_run=run,
                            capability=(
                                C.TEAM_MATCH_STATS
                            ),
                            phase=(
                                ObservationPhase.POSTMATCH
                            ),
                            endpoint=(
                                "/gamecenter/"
                                + link.external_match_id
                            ),
                            request_key=(
                                "gamecenter:"
                                + link.external_match_id
                            ),
                            external_match_id=(
                                link.external_match_id
                            ),
                            external_tournament_id=(
                                link.external_tournament_id
                            ),
                            source_event_time=(
                                match.start_timestamp
                            ),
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
                                len(body)
                            ),
                            content_sha256=digest,
                            response_headers=(
                                sanitized_headers(
                                    response
                                )
                            ),
                            collector_version=(
                                "promiedos_gamecenter_"
                                "live_v1"
                            ),
                            schema_version=(
                                "promiedos_"
                                "gamecenter_v1"
                            ),
                            metadata={
                                "canonical_match_id":
                                    match.id,
                                "router_reasons":
                                    plan["reasons"],
                            },
                        )
                    )

                    counters[
                        "snapshots_created"
                    ] += 1

                else:
                    counters[
                        "snapshots_reused"
                    ] += 1

                semantic = (
                    analyze_gamecenter(
                        payload
                    )
                )

                capabilities = {
                    C.TEAM_MATCH_STATS:
                        semantic[
                            "team_match_stats"
                        ],

                    C.LINEUPS:
                        semantic["lineups"],

                    C.EVENTS:
                        semantic["events"],
                }

                for capability, info in (
                    capabilities.items()
                ):
                    ProviderSnapshotCapability.objects.update_or_create(
                        snapshot=snapshot,
                        capability=capability,
                        defaults={
                            "semantic_status":
                                info["status"],
                            "item_count":
                                info["item_count"],
                            "quality_score":
                                info["quality_score"],
                            "metadata": {
                                "canonical_match_id":
                                    match.id,
                                "adaptive_router":
                                    True,
                            },
                        },
                    )

                    useful = self.is_useful(
                        capability,
                        info["status"],
                    )

                    bucket = coverage[
                        match.tournament_id
                    ][capability]

                    bucket["attempted"] += 1

                    if useful:
                        bucket["useful"] += 1

                    if (
                        useful
                        and capability
                        == C.TEAM_MATCH_STATS
                        and plan["need_stats"]
                    ):
                        bucket[
                            "rescued"
                        ] += 1

                    if (
                        useful
                        and capability
                        == C.LINEUPS
                        and plan["need_lineups"]
                    ):
                        bucket[
                            "rescued"
                        ] += 1

                counters[
                    "http_success"
                ] += 1

                self.stdout.write(
                    f"[{index:02d}/"
                    f"{len(fetch_plans):02d}] "
                    f"{match.id} "
                    f"{match.home_team.name} - "
                    f"{match.away_team.name} "
                    f"stats="
                    f"{semantic['team_match_stats']['status']} "
                    f"lineups="
                    f"{semantic['lineups']['status']} "
                    f"events="
                    f"{semantic['events']['status']}"
                )

            except Exception as exc:
                counters[
                    "http_error"
                ] += 1

                errors.append({
                    "external_match_id":
                        link.external_match_id,
                    "match_id":
                        match.id,
                    "error":
                        str(exc)[:500],
                })

            if (
                index < len(fetch_plans)
                and opts["sleep"] > 0
            ):
                time.sleep(
                    opts["sleep"]
                )

        self.write_coverage(
            provider=provider,
            run=run,
            day=day,
            coverage=coverage,
        )

        run.request_count = (
            counters["http_success"]
            + counters["http_error"]
        )

        run.success_count = counters[
            "http_success"
        ]

        run.error_count = counters[
            "http_error"
        ]

        if run.error_count == 0:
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

        run.finished_at = timezone.now()

        run.metadata = {
            "finished_promiedos":
                len(finished_ids),

            "safe_finished_links":
                len(links),

            "planned_fetches":
                len(fetch_plans),

            "counters":
                dict(counters),

            "errors":
                errors[:20],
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
        print("=" * 100)
        print("GAMECENTER RUN")
        print("=" * 100)

        print(
            "planned:",
            len(fetch_plans),
        )

        print(
            "success:",
            counters["http_success"],
        )

        print(
            "errors:",
            counters["http_error"],
        )

        print(
            "run status:",
            run.status,
        )

    def policy(
        self,
        *,
        provider,
        tournament_id,
        capability,
        before_day,
    ):
        agg = (
            ProviderCoverageLedger.objects
            .filter(
                provider=provider,
                tournament_id=(
                    tournament_id
                ),
                capability=capability,
                scope_date__lt=(
                    before_day
                ),
            )
            .aggregate(
                attempted=Sum(
                    "attempted_count"
                ),
                useful=Sum(
                    "useful_count"
                ),
            )
        )

        attempted = (
            agg["attempted"]
            or 0
        )

        useful = (
            agg["useful"]
            or 0
        )

        if attempted == 0:
            return {
                "decision": "EXPLORE",
                "attempted": 0,
                "useful": 0,
                "rate": None,
                "wilson": None,
            }

        rate = useful / attempted

        lower = wilson_lower_bound(
            useful,
            attempted,
        )

        # Too little evidence:
        # exploration remains enabled.
        if attempted < 5:
            decision = "EXPLORE"

        # Strong positive evidence.
        elif lower >= 0.50:
            decision = "FETCH"

        # Strong negative evidence.
        elif rate <= 0.20:
            decision = "SKIP"

        else:
            decision = "EXPLORE"

        return {
            "decision": decision,
            "attempted": attempted,
            "useful": useful,
            "rate": round(
                rate,
                4,
            ),
            "wilson": round(
                lower,
                4,
            ),
        }

    @staticmethod
    def is_useful(
        capability,
        status,
    ):
        if capability == C.LINEUPS:
            return status in {
                SemanticStatus.SUCCESS,
                SemanticStatus.PARTIAL,
                "success",
                "partial",
            }

        return status in {
            SemanticStatus.SUCCESS,
            "success",
        }

    def write_coverage(
        self,
        *,
        provider,
        run,
        day,
        coverage,
    ):
        for tournament_id, caps in (
            coverage.items()
        ):
            for capability, values in (
                caps.items()
            ):
                attempted = values[
                    "attempted"
                ]

                useful = values[
                    "useful"
                ]

                if attempted == 0:
                    continue

                ProviderCoverageLedger.objects.create(
                    provider=provider,
                    capability=capability,
                    scope_date=day,
                    tournament_id=(
                        tournament_id
                    ),
                    attempted_count=(
                        attempted
                    ),
                    available_count=(
                        useful
                    ),
                    useful_count=(
                        useful
                    ),
                    missing_count=(
                        attempted - useful
                    ),
                    rescued_count=(
                        values["rescued"]
                    ),
                    measured_at=(
                        timezone.now()
                    ),
                    metadata={
                        "run_id":
                            run.id,
                        "source":
                            "adaptive_"
                            "gamecenter_v1",
                    },
                )

    def print_plan(
        self,
        day,
        finished_ids,
        links,
        plans,
    ):
        print()
        print("=" * 125)
        print(
            "PROMIEDOS ADAPTIVE GAMECENTER PLAN",
            day,
        )
        print("=" * 125)

        print(
            "Promiedos finished:",
            len(finished_ids),
        )

        print(
            "safe canonical links:",
            len(links),
        )

        board = Counter(
            p["action"]
            for p in plans
        )

        print(
            "actions:",
            dict(board),
        )

        print()
        print(
            f"{'ACTION':<18}"
            f"{'MATCH':<44}"
            f"{'API':<16}"
            f"{'STATS POLICY':<22}"
            f"{'LINEUPS POLICY'}"
        )

        print("-" * 125)

        for plan in plans:
            link = plan["link"]

            match = link.match

            if (
                not plan["need_stats"]
                and not plan["need_lineups"]
            ):
                api_state = "GOOD"

            elif (
                plan["need_stats"]
                and plan["need_lineups"]
            ):
                api_state = "BOTH_HOLE"

            elif plan["need_stats"]:
                api_state = "STATS_HOLE"

            else:
                api_state = (
                    "LINEUPS_HOLE"
                )

            sp = plan[
                "stats_policy"
            ]

            lp = plan[
                "lineup_policy"
            ]

            label = (
                f"{match.home_team.name} - "
                f"{match.away_team.name}"
            )

            print(
                f"{plan['action']:<18}"
                f"{label[:42]:<44}"
                f"{api_state:<16}"
                f"{sp['decision']} "
                f"({sp['useful']}/"
                f"{sp['attempted']})"
                f"{'':<8}"
                f"{lp['decision']} "
                f"({lp['useful']}/"
                f"{lp['attempted']})"
            )
