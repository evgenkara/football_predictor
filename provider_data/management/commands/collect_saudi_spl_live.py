import json
import time
from collections import Counter, defaultdict
from datetime import datetime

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
    ProviderCoverageLedger,
    ProviderFetchRun,
    ProviderMatchLink,
    ProviderPlayerMatchObservation,
    ProviderRawSnapshot,
    ProviderSnapshotCapability,
    SemanticStatus,
)


class Command(BaseCommand):
    help = (
        "Collect completed Saudi SPL gameweek live "
        "player-performance snapshots."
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

        bootstrap_snapshot = (
            ProviderRawSnapshot.objects
            .filter(
                provider=provider,
                request_key="bootstrap-static",
            )
            .order_by("-fetched_at")
            .first()
        )

        fixtures_snapshot = (
            ProviderRawSnapshot.objects
            .filter(
                provider=provider,
                request_key="fixtures",
            )
            .order_by("-fetched_at")
            .first()
        )

        if bootstrap_snapshot is None:
            raise CommandError(
                "Saudi bootstrap snapshot missing. "
                "Run collect_saudi_spl first."
            )

        if fixtures_snapshot is None:
            raise CommandError(
                "Saudi fixtures snapshot missing. "
                "Run collect_saudi_spl first."
            )

        bootstrap = (
            bootstrap_snapshot.payload
            or {}
        )

        fixtures = (
            fixtures_snapshot.payload
            or []
        )

        players = {
            int(p["id"]): p
            for p in bootstrap.get(
                "elements",
                [],
            )
            if p.get("id") is not None
        }

        by_gw = defaultdict(list)

        for fixture in fixtures:
            gw = fixture.get("event")

            if gw is None:
                continue

            by_gw[int(gw)].append(
                fixture
            )

        completed = []

        for gw, rows in sorted(
            by_gw.items()
        ):
            if (
                rows
                and all(
                    f.get("finished") is True
                    for f in rows
                )
            ):
                completed.append(gw)

        requested = opts.get(
            "gameweeks"
        )

        if requested:
            incomplete = [
                gw
                for gw in requested
                if gw not in completed
            ]

            if incomplete:
                raise CommandError(
                    "Refusing non-completed gameweeks: "
                    + ", ".join(
                        map(str, incomplete)
                    )
                )

            selected = sorted(
                set(requested)
            )

        else:
            selected = completed

        print()
        print("=" * 100)
        print(
            "SAUDI SPL E2 — PLAYER MATCH STATS"
        )
        print("=" * 100)

        print(
            "gameweeks in fixture feed:",
            len(by_gw),
        )

        print(
            "completed gameweeks:",
            completed,
        )

        print(
            "selected:",
            selected,
        )

        print()

        for gw in selected:
            rows = by_gw[gw]

            print(
                f"GW {gw:<3} "
                f"fixtures={len(rows):<3} "
                f"finished="
                f"{sum(bool(f.get('finished')) for f in rows)}"
            )

        if opts["plan"]:
            return

        if not selected:
            print("Nothing to collect.")
            return

        run = ProviderFetchRun.objects.create(
            provider=provider,
            capability=C.PLAYER_MATCH_STATS,
            scope_key="saudi_spl:completed_gameweeks",
            scope={
                "gameweeks": selected,
            },
        )

        client = SaudiSplClient()

        counters = Counter()
        errors = []

        for pos, gw in enumerate(
            selected,
            start=1,
        ):
            try:
                result = self.collect_gw(
                    provider=provider,
                    run=run,
                    client=client,
                    gameweek=gw,
                    fixtures=by_gw[gw],
                    players=players,
                )

                counters.update(
                    result
                )

            except Exception as exc:
                counters[
                    "request_error"
                ] += 1

                errors.append({
                    "gameweek": gw,
                    "error": str(exc)[:1000],
                })

                print(
                    f"GW {gw}: ERROR {exc}"
                )

            if (
                pos < len(selected)
                and opts["sleep"] > 0
            ):
                time.sleep(
                    opts["sleep"]
                )

        run.request_count = (
            counters["request_success"]
            + counters["request_error"]
        )

        run.success_count = (
            counters["request_success"]
        )

        run.error_count = (
            counters["request_error"]
        )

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
            "gameweeks": selected,
            "counters": dict(counters),
            "errors": errors,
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
        print("E2 RUN")
        print("=" * 100)

        for key, value in sorted(
            counters.items()
        ):
            print(
                f"{key:<32}{value}"
            )

        print()
        print("run:", run.id)
        print("status:", run.status)

    def collect_gw(
        self,
        *,
        provider,
        run,
        client,
        gameweek,
        fixtures,
        players,
    ):
        counters = Counter()

        response = client.event_live(
            gameweek
        )

        counters[
            "request_success"
        ] += 1

        payload = client.json(
            response
        )

        body = response.content

        digest = sha256(
            body
        )

        request_key = (
            f"event:{gameweek}:live"
        )

        snapshot = (
            ProviderRawSnapshot.objects
            .filter(
                provider=provider,
                request_key=request_key,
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
                        C.PLAYER_MATCH_STATS
                    ),
                    phase=(
                        ObservationPhase.POSTMATCH
                    ),
                    endpoint=(
                        f"/event/"
                        f"{gameweek}/live/"
                    ),
                    request_key=request_key,
                    request_params={
                        "gameweek":
                            gameweek,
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
                        len(body)
                    ),
                    content_sha256=digest,
                    response_headers=(
                        clean_headers(
                            response
                        )
                    ),
                    collector_version=(
                        "saudi_spl_event_live_v1"
                    ),
                    schema_version=(
                        "saudi_spl_event_live_v1"
                    ),
                    metadata={
                        "gameweek":
                            gameweek,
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

        gw_fixture_ids = {
            str(f["id"])
            for f in fixtures
            if f.get("id") is not None
        }

        links = {
            str(link.external_match_id):
                link
            for link in (
                ProviderMatchLink.objects
                .filter(
                    provider=provider,
                    external_match_id__in=(
                        gw_fixture_ids
                    ),
                    is_safe=True,
                )
                .select_related(
                    "match",
                    "match__tournament",
                )
            )
        }

        elements = (
            payload.get("elements")
            or []
        )

        fixture_with_observation = set()

        player_rows = 0
        canonical_rows = 0
        no_fixture = 0
        multi_fixture = 0
        invalid_fixture = 0
        not_played = 0

        for element in elements:
            if not isinstance(
                element,
                dict,
            ):
                continue

            external_player_id = (
                element.get("id")
            )

            if external_player_id is None:
                continue

            stats = (
                element.get("stats")
                or {}
            )

            explain = (
                element.get("explain")
                or []
            )

            fixture_ids = {
                str(entry.get("fixture"))
                for entry in explain
                if (
                    isinstance(
                        entry,
                        dict,
                    )
                    and entry.get(
                        "fixture"
                    )
                    is not None
                )
            }

            if not fixture_ids:
                if (
                    stats.get("played")
                    or (
                        stats.get(
                            "minutes"
                        )
                        or 0
                    ) > 0
                ):
                    no_fixture += 1

                continue

            if len(fixture_ids) > 1:
                # Top-level stats are potentially aggregated across
                # multiple fixtures. Raw payload is retained, but we
                # deliberately refuse to fabricate a match split.
                multi_fixture += 1
                continue

            external_match_id = next(
                iter(fixture_ids)
            )

            if (
                external_match_id
                not in gw_fixture_ids
            ):
                invalid_fixture += 1
                continue

            played = bool(
                stats.get("played")
            )

            minutes = (
                stats.get("minutes")
            )

            if not (
                played
                or (
                    isinstance(
                        minutes,
                        (int, float),
                    )
                    and minutes > 0
                )
            ):
                not_played += 1
                continue

            player_raw = players.get(
                int(external_player_id),
                {},
            )

            link = links.get(
                external_match_id
            )

            match = (
                link.match
                if link is not None
                else None
            )

            obj, created = (
                ProviderPlayerMatchObservation.objects
                .get_or_create(
                    snapshot=snapshot,
                    external_match_id=(
                        external_match_id
                    ),
                    external_player_id=str(
                        external_player_id
                    ),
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
                            gameweek,

                        "played":
                            played,

                        "minutes": (
                            int(minutes)
                            if isinstance(
                                minutes,
                                (int, float),
                            )
                            else None
                        ),

                        "modified":
                            bool(
                                element.get(
                                    "modified"
                                )
                            ),

                        "stats":
                            stats,

                        "metadata": {
                            "assignment":
                                "single_explain_fixture",

                            "explain":
                                explain,
                        },
                    },
                )
            )

            if created:
                counters[
                    "observations_created"
                ] += 1
            else:
                counters[
                    "observations_reused"
                ] += 1

            player_rows += 1

            fixture_with_observation.add(
                external_match_id
            )

            if match is not None:
                canonical_rows += 1

        fixture_coverage = (
            len(
                fixture_with_observation
            )
            / len(gw_fixture_ids)
            if gw_fixture_ids
            else 0.0
        )

        ProviderSnapshotCapability.objects.update_or_create(
            snapshot=snapshot,
            capability=(
                C.PLAYER_MATCH_STATS
            ),
            defaults={
                "semantic_status": (
                    SemanticStatus.SUCCESS
                    if player_rows > 0
                    else SemanticStatus.EMPTY
                ),
                "item_count":
                    player_rows,
                "quality_score":
                    fixture_coverage,
                "metadata": {
                    "gameweek":
                        gameweek,

                    "elements":
                        len(elements),

                    "fixtures":
                        len(
                            gw_fixture_ids
                        ),

                    "fixtures_with_observations":
                        len(
                            fixture_with_observation
                        ),

                    "canonical_rows":
                        canonical_rows,

                    "no_fixture":
                        no_fixture,

                    "multi_fixture":
                        multi_fixture,

                    "invalid_fixture":
                        invalid_fixture,

                    "not_played":
                        not_played,
                },
            },
        )

        self.write_coverage(
            provider=provider,
            snapshot=snapshot,
            gameweek=gameweek,
            fixtures=fixtures,
            links=links,
            fixture_with_observation=(
                fixture_with_observation
            ),
            player_rows=player_rows,
        )

        print(
            f"GW {gameweek:<3} "
            f"elements={len(elements):<4} "
            f"player_matches={player_rows:<4} "
            f"fixtures="
            f"{len(fixture_with_observation)}/"
            f"{len(gw_fixture_ids)} "
            f"canonical_rows={canonical_rows:<4} "
            f"multi={multi_fixture} "
            f"no_fixture={no_fixture}"
        )

        counters[
            "player_match_rows"
        ] += player_rows

        counters[
            "canonical_player_rows"
        ] += canonical_rows

        counters[
            "fixtures_with_observations"
        ] += len(
            fixture_with_observation
        )

        counters[
            "multi_fixture_elements"
        ] += multi_fixture

        counters[
            "played_without_fixture"
        ] += no_fixture

        return counters

    def write_coverage(
        self,
        *,
        provider,
        snapshot,
        gameweek,
        fixtures,
        links,
        fixture_with_observation,
        player_rows,
    ):
        by_tournament = defaultdict(
            lambda: {
                "attempted": set(),
                "useful": set(),
                "dates": [],
            }
        )

        for fixture in fixtures:
            external_id = str(
                fixture.get("id")
            )

            link = links.get(
                external_id
            )

            if link is None:
                continue

            tid = (
                link.match.tournament_id
            )

            bucket = by_tournament[
                tid
            ]

            bucket[
                "attempted"
            ].add(
                external_id
            )

            if (
                external_id
                in fixture_with_observation
            ):
                bucket[
                    "useful"
                ].add(
                    external_id
                )

            kickoff = fixture.get(
                "kickoff_time"
            )

            if kickoff:
                try:
                    bucket[
                        "dates"
                    ].append(
                        datetime.fromisoformat(
                            kickoff.replace(
                                "Z",
                                "+00:00",
                            )
                        ).date()
                    )
                except Exception:
                    pass

        for tid, bucket in (
            by_tournament.items()
        ):
            attempted = len(
                bucket["attempted"]
            )

            useful = len(
                bucket["useful"]
            )

            scope_date = (
                max(bucket["dates"])
                if bucket["dates"]
                else None
            )

            batch_key = (
                f"saudi_spl:event:"
                f"{gameweek}:"
                f"{tid}:"
                f"{snapshot.id}"
            )

            exists = (
                ProviderCoverageLedger.objects
                .filter(
                    provider=provider,
                    capability=(
                        C.PLAYER_MATCH_STATS
                    ),
                    metadata__batch_key=(
                        batch_key
                    ),
                )
                .exists()
            )

            if exists:
                continue

            ProviderCoverageLedger.objects.create(
                provider=provider,
                capability=(
                    C.PLAYER_MATCH_STATS
                ),
                scope_date=scope_date,
                tournament_id=tid,
                attempted_count=attempted,
                available_count=useful,
                useful_count=useful,
                missing_count=(
                    attempted - useful
                ),
                rescued_count=0,
                measured_at=(
                    timezone.now()
                ),
                metadata={
                    "batch_key":
                        batch_key,

                    "gameweek":
                        gameweek,

                    "snapshot_id":
                        snapshot.id,

                    "player_rows":
                        player_rows,

                    "role":
                        "enrichment_not_rescue",
                },
            )
