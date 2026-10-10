from __future__ import annotations

import hashlib
import json
import time

from django.core.management.base import BaseCommand, CommandError
from django.db.models import Case, Exists, IntegerField, OuterRef, Value, When
from django.utils import timezone

from provider_data.adapters.goal_api import (
    GoalApiClient,
    GoalApiConfigurationError,
    GoalApiNetworkError,
)
from provider_data.identity import touch_provider_identifier
from provider_data.models import (
    CollectionLane,
    FetchRunStatus,
    ObservationPhase,
    Provider,
    ProviderCapabilityCode,
    ProviderEntityLink,
    ProviderEntityType,
    ProviderFetchRun,
    ProviderMatchLink,
    ProviderMatchLineupObservation,
    ProviderMatchStatisticsObservation,
    ProviderRawSnapshot,
    ProviderSnapshotCapability,
    SemanticStatus,
)
from provider_data.services.goal_quota import (
    GoalQuotaCoordinator,
    GoalQuotaDuplicate,
)
from provider_data.services.quota import QuotaDenied


PROVIDER_SLUG = "goal_api"
COLLECTOR_VERSION = "goal_api_detail_collector_v1"
SCHEMA_VERSION = "goal_api_raw_v1"

ENDPOINTS = (
    ("lineups", ProviderCapabilityCode.LINEUPS),
    ("statistics", ProviderCapabilityCode.TEAM_MATCH_STATS),
    ("events", ProviderCapabilityCode.EVENTS),
    ("substitutions", ProviderCapabilityCode.EVENTS),
    ("cards", ProviderCapabilityCode.EVENTS),
)

SOUTH_AMERICA_CODES = (
    "AR", "BO", "BR", "CL", "CO", "EC", "GY", "PE", "PY", "SR", "UY", "VE",
)
SOUTH_AMERICA_GOAL_LEAGUES = (
    "cmr77dvtd009arx06r01ub8mw",  # Argentina Primera Nacional
    "cmr77dvww00bgrx06cb9fmnv0",  # Brazil Serie B
    "cmr77dvxw00earx06esy4oem6",  # Brazil Serie C
    "cmr77dvv600asrx06y051mw74",  # Colombia Primera B
    "cmr77dvvi00axrx06sjsji50a",  # Chile Primera B
    "cmr77dwyu00ovrx063ml0lzfm",  # Uruguay Segunda
    "cmr77dvvu00b6rx06w6hoiwiu",  # Peru Segunda
)


def semantic_http(response):
    if response.status_code == 429:
        return SemanticStatus.RATE_LIMITED

    if response.status_code in (401, 403):
        return SemanticStatus.FORBIDDEN

    if not 200 <= response.status_code < 300:
        return SemanticStatus.ERROR

    if not isinstance(response.payload, dict):
        return SemanticStatus.ERROR

    if response.payload.get("success") is not True:
        return SemanticStatus.ERROR

    return SemanticStatus.SUCCESS


def detail_semantics(kind, payload):
    """
    Returns:
        snapshot semantic status,
        capability semantic status,
        item count,
        quality score,
        metadata
    """

    data = (
        payload.get("data")
        if isinstance(payload, dict)
        else None
    )

    metadata = {
        "endpoint_kind": kind,
        "goal_source": (
            payload.get("source")
            if isinstance(payload, dict)
            else None
        ),
    }

    if kind == "lineups":
        x = data if isinstance(data, dict) else {}

        home = (
            (x.get("home") or {}).get("startingLineups")
            or []
        )
        away = (
            (x.get("away") or {}).get("startingLineups")
            or []
        )

        has_lineups = x.get("hasLineups")
        full_xi = len(home) == 11 and len(away) == 11
        formation = bool(
            x.get("homeFormation")
            and x.get("awayFormation")
        )

        metadata.update({
            "hasLineups": has_lineups,
            "home_starters": len(home),
            "away_starters": len(away),
            "full_xi": full_xi,
            "formation_both": formation,
        })

        if has_lineups is False or not (home or away):
            metadata["detail_state"] = "archive_detail_gap"

            return (
                SemanticStatus.EMPTY,
                SemanticStatus.EMPTY,
                0,
                0.0,
                metadata,
            )

        quality = 1.0 if full_xi else 0.5

        return (
            SemanticStatus.SUCCESS,
            (
                SemanticStatus.SUCCESS
                if full_xi
                else SemanticStatus.PARTIAL
            ),
            len(home) + len(away),
            quality,
            metadata,
        )

    if kind == "statistics":
        x = data if isinstance(data, dict) else {}

        has_statistics = x.get("hasStatistics")

        match = x.get("match") or {}
        full_time = match.get("fullTime") or []

        players = x.get("players") or {}
        player_home = players.get("home") or []
        player_away = players.get("away") or []

        metadata.update({
            "hasStatistics": has_statistics,
            "full_time_stat_rows": len(full_time),
            "player_home_rows": len(player_home),
            "player_away_rows": len(player_away),
            "player_match_stats_present": bool(
                player_home or player_away
            ),
        })

        if has_statistics is False or not full_time:
            metadata["detail_state"] = "archive_detail_gap"

            return (
                SemanticStatus.EMPTY,
                SemanticStatus.EMPTY,
                0,
                0.0,
                metadata,
            )

        # Detect duplicate/conflicting stat labels.
        grouped = {}

        for row in full_time:
            if not isinstance(row, dict):
                continue

            key = str(
                row.get("type")
                or row.get("name")
                or ""
            ).strip()

            if not key:
                continue

            grouped.setdefault(key, []).append(row)

        duplicates = {
            k: v
            for k, v in grouped.items()
            if len(v) > 1
        }

        metadata["duplicate_types"] = sorted(
            duplicates.keys()
        )

        metadata["duplicate_type_count"] = len(
            duplicates
        )

        return (
            SemanticStatus.SUCCESS,
            SemanticStatus.SUCCESS,
            len(full_time),
            1.0,
            metadata,
        )

    # events / substitutions / cards
    rows = data if isinstance(data, list) else []

    metadata["row_count"] = len(rows)

    if not rows:
        # Critical: empty cards/events does NOT prove zero real events.
        metadata["detail_state"] = "empty_endpoint_payload"
        metadata["absence_is_fact"] = False

        return (
            SemanticStatus.EMPTY,
            SemanticStatus.EMPTY,
            0,
            0.0,
            metadata,
        )

    return (
        SemanticStatus.SUCCESS,
        SemanticStatus.SUCCESS,
        len(rows),
        1.0,
        metadata,
    )


def quality_endpoint_is_covered(link, kind: str) -> bool:
    return bool(
        (kind == "statistics" and link.api_stats_usable)
        or (kind == "lineups" and link.complete_lineup_available)
    )


class Command(BaseCommand):
    help = (
        "Collect GOAL API match detail for already-safe "
        "ProviderMatchLink rows."
    )

    def add_arguments(self, parser):
        parser.add_argument(
            "--date",
            required=False,
            help="GOAL provider matchDate YYYY-MM-DD.",
        )
        parser.add_argument(
            "--rescue-only",
            action="store_true",
            help=(
                "Collect only safe GOAL links marked "
                "evidence.rescue_target=true."
            ),
        )
        parser.add_argument(
            "--limit",
            type=int,
            default=10,
            help="Maximum safe matches to enrich.",
        )
        parser.add_argument(
            "--sleep",
            type=float,
            default=1.05,
        )
        parser.add_argument(
            "--endpoint",
            action="append",
            choices=[
                "lineups",
                "statistics",
                "events",
                "substitutions",
                "cards",
            ],
            help=(
                "Endpoint(s) to collect. Repeat option. "
                "Default: lineups + statistics only."
            ),
        )
        parser.add_argument(
            "--refresh",
            action="store_true",
            help="Fetch again even when this historical endpoint already exists.",
        )
        parser.add_argument(
            "--refresh-reason",
            default="",
            help="Required audit justification when --refresh is used.",
        )
        parser.add_argument(
            "--adaptive",
            action="store_true",
            help=(
                "Historical stats-first routing: fetch/check statistics "
                "before lineups and skip lineup request when statistics "
                "are unavailable."
            ),
        )

    def handle(self, *args, **options):
        target_date = options["date"]
        rescue_only = options["rescue_only"]
        limit = options["limit"]
        sleep_seconds = options["sleep"]

        if not rescue_only and not target_date:
            raise CommandError(
                "Use either --date YYYY-MM-DD or --rescue-only."
            )

        if rescue_only and target_date:
            raise CommandError(
                "--date and --rescue-only are mutually exclusive."
            )

        requested = options["endpoint"] or [
            "lineups",
            "statistics",
        ]
        refresh = options["refresh"]
        refresh_reason = options["refresh_reason"].strip()
        adaptive = options["adaptive"]

        if refresh and not refresh_reason:
            raise CommandError("--refresh requires --refresh-reason")
        if refresh_reason and not refresh:
            raise CommandError("--refresh-reason requires --refresh")

        if (
            adaptive
            and "statistics" in requested
            and "lineups" in requested
        ):
            requested = (
                ["statistics"]
                + [
                    x for x in requested
                    if x not in {"statistics", "lineups"}
                ]
                + ["lineups"]
            )

        endpoint_map = dict(ENDPOINTS)

        if limit < 1:
            raise CommandError("--limit must be >= 1")

        try:
            provider = Provider.objects.get(
                slug=PROVIDER_SLUG,
                is_enabled=True,
            )
        except Provider.DoesNotExist as exc:
            raise CommandError(
                "goal_api provider is not registered/enabled."
            ) from exc

        try:
            client = GoalApiClient(
                base_url=provider.base_url,
            )
        except GoalApiConfigurationError as exc:
            raise CommandError(str(exc)) from exc

        quota = GoalQuotaCoordinator(provider)
        first_kind = requested[0]
        try:
            decision = quota.inspect(
                f"/fixtures/preflight/{first_kind}",
                lane=CollectionLane.HISTORICAL,
            )
        except QuotaDenied as exc:
            raise CommandError(f"GOAL quota closed: {exc.reason}") from exc
        if not decision.allowed:
            raise CommandError(f"GOAL quota closed: {decision.reason}")

        if rescue_only:
            link_qs = (
                ProviderMatchLink.objects
                .filter(
                    provider=provider,
                    is_safe=True,
                    evidence__rescue_target=True,
                )
            )
        else:
            # GOAL /fixtures/date/{date} uses provider-native matchDate,
            # which is not guaranteed to equal the UTC kickoff calendar date.
            target_external_ids = (
                ProviderEntityLink.objects
                .filter(
                    provider=provider,
                    entity_type=ProviderEntityType.MATCH,
                    evidence__matchDate=target_date,
                )
                .values_list("external_id", flat=True)
            )

            link_qs = (
                ProviderMatchLink.objects
                .filter(
                    provider=provider,
                    is_safe=True,
                    external_match_id__in=target_external_ids,
                )
            )

        api_stats_usable = ProviderMatchStatisticsObservation.objects.filter(
            match_id=OuterRef("match_id"),
            provider__slug="api_football",
            is_complete=True,
        )
        complete_lineup = ProviderMatchLineupObservation.objects.filter(
            match_id=OuterRef("match_id"),
            is_complete=True,
        )
        links = list(
            link_qs
            .annotate(
                api_stats_usable=Exists(api_stats_usable),
                complete_lineup_available=Exists(complete_lineup),
                south_america_rank=Case(
                    When(match__tournament__country_code__in=SOUTH_AMERICA_CODES, then=Value(0)),
                    When(external_tournament_id__in=SOUTH_AMERICA_GOAL_LEAGUES, then=Value(0)),
                    default=Value(1),
                    output_field=IntegerField(),
                ),
                causal_history_rank=Case(
                    When(match__start_timestamp__lt=timezone.now(), then=Value(0)),
                    default=Value(1),
                    output_field=IntegerField(),
                ),
            )
            .select_related(
                "match",
                "match__home_team",
                "match__away_team",
                "match__tournament",
            )
            .order_by(
                "api_stats_usable",
                "complete_lineup_available",
                "south_america_rank",
                "causal_history_rank",
                "source_kickoff",
                "external_match_id",
            )[:limit]
        )

        if not links:
            self.stdout.write(
                self.style.WARNING(
                    "No safe GOAL match links for requested date."
                )
            )
            return

        run = ProviderFetchRun.objects.create(
            provider=provider,
            capability=ProviderCapabilityCode.LINEUPS,
            scope_key=(
                "details:rescue"
                if rescue_only
                else f"details:{target_date}"
            ),
            scope={
                "date": target_date,
                "rescue_only": rescue_only,
                "safe_matches": len(links),
                "endpoints": requested,
            },
            status=FetchRunStatus.RUNNING,
            metadata={
                "collector_version": COLLECTOR_VERSION,
                "schema_version": SCHEMA_VERSION,
                "multi_capability_run": True,
                "targeting_policy": (
                    "api_football_stats_gap,lineup_gap,south_america,causal_history"
                ),
                "refresh_reason": refresh_reason,
            },
        )

        counters = {
            "matches": len(links),
            "requests": 0,
            "success": 0,
            "empty": 0,
            "partial": 0,
            "errors": 0,
            "players_seen": 0,
            "lineups_skipped_stats_gate": 0,
            "quality_covered_skips": 0,
            "quota_duplicates": 0,
        }

        try:
            for i, link in enumerate(links, 1):
                self.stdout.write("")
                self.stdout.write(
                    f"[{i:03}/{len(links)}] "
                    f"{link.external_match_id} | "
                    f"{link.match.home_team.name} - "
                    f"{link.match.away_team.name}"
                )

                for kind in requested:
                    capability = endpoint_map[kind]

                    path = (
                        f"/fixtures/"
                        f"{link.external_match_id}/"
                        f"{kind}"
                    )

                    quality_covered = quality_endpoint_is_covered(link, kind)
                    if quality_covered and not refresh:
                        counters["quality_covered_skips"] += 1
                        self.stdout.write(f"  {kind:14} QUALITY_COVERED")
                        continue

                    if not refresh:
                        existing = (
                            ProviderRawSnapshot.objects
                            .filter(
                                provider=provider,
                                external_match_id=link.external_match_id,
                                endpoint=path,
                                semantic_status__in=(
                                    SemanticStatus.SUCCESS,
                                    SemanticStatus.PARTIAL,
                                    SemanticStatus.EMPTY,
                                ),
                            )
                            .exists()
                        )

                        if existing:
                            self.stdout.write(
                                f"  {kind:14} CACHED"
                            )
                            continue

                    if adaptive and kind == "lineups":
                        stats_path = (
                            f"/fixtures/"
                            f"{link.external_match_id}/"
                            f"statistics"
                        )

                        gate = (
                            ProviderRawSnapshot.objects
                            .filter(
                                provider=provider,
                                external_match_id=(
                                    link.external_match_id
                                ),
                                endpoint=stats_path,
                            )
                            .order_by("-id")
                            .first()
                        )

                        allowed = bool(
                            link.api_stats_usable
                            or (
                                gate
                                and gate.semantic_status in (
                                    SemanticStatus.SUCCESS,
                                    SemanticStatus.PARTIAL,
                                )
                            )
                        )

                        if not allowed:
                            counters[
                                "lineups_skipped_stats_gate"
                            ] += 1

                            self.stdout.write(
                                f"  {kind:14} "
                                f"SKIP_STATS_GATE "
                                f"stats_status="
                                f"{getattr(gate, 'semantic_status', None)}"
                            )
                            continue

                    try:
                        response, receipt = quota.get(
                            client,
                            path,
                            lane=CollectionLane.HISTORICAL,
                            source=COLLECTOR_VERSION,
                            metadata={
                                "fetch_run_id": run.pk,
                                "external_match_id": link.external_match_id,
                                "target_priority": {
                                    "api_stats_gap": not link.api_stats_usable,
                                    "lineup_gap": not link.complete_lineup_available,
                                    "south_america": link.south_america_rank == 0,
                                    "causal_history": link.causal_history_rank == 0,
                                },
                                "refresh_reason": refresh_reason,
                            },
                        )
                    except GoalQuotaDuplicate:
                        counters["quota_duplicates"] += 1
                        self.stdout.write(f"  {kind:14} ALREADY_ACCOUNTED")
                        continue
                    except QuotaDenied as exc:
                        run.error = f"quota:{exc.reason}"
                        raise CommandError(run.error) from exc
                    except GoalApiNetworkError as exc:
                        counters["requests"] += 1
                        counters["errors"] += 1
                        self.stderr.write(
                            f"  {kind}: NETWORK ERROR {exc}"
                        )
                        continue

                    counters["requests"] += 1

                    http_semantic = semantic_http(response)

                    if http_semantic != SemanticStatus.SUCCESS:
                        snapshot = self.persist_snapshot(
                            provider=provider,
                            run=run,
                            link=link,
                            response=response,
                            capability=capability,
                            kind=kind,
                            semantic_status=http_semantic,
                            detail_metadata={
                                "detail_state": "request_failure",
                                "quota_reservation_id": receipt.reservation.pk,
                                "quota_cost_units": 1,
                            },
                        )

                        ProviderSnapshotCapability.objects.create(
                            snapshot=snapshot,
                            capability=capability,
                            semantic_status=http_semantic,
                            item_count=0,
                            quality_score=0.0,
                            metadata={
                                "endpoint_kind": kind,
                                "detail_state": "request_failure",
                                "quota_reservation_id": receipt.reservation.pk,
                            },
                        )

                        counters["errors"] += 1

                        self.stderr.write(
                            f"  {kind}: "
                            f"{response.status_code} "
                            f"{http_semantic}"
                        )

                        if response.status_code == 429:
                            raise CommandError("GOAL quota cooldown after HTTP 429")
                        continue

                    (
                        snapshot_semantic,
                        cap_semantic,
                        item_count,
                        quality_score,
                        detail_metadata,
                    ) = detail_semantics(
                        kind,
                        response.payload,
                    )
                    detail_metadata.update({
                        "quota_reservation_id": receipt.reservation.pk,
                        "quota_cost_units": 1,
                    })

                    snapshot = self.persist_snapshot(
                        provider=provider,
                        run=run,
                        link=link,
                        response=response,
                        capability=capability,
                        kind=kind,
                        semantic_status=snapshot_semantic,
                        detail_metadata=detail_metadata,
                    )

                    ProviderSnapshotCapability.objects.create(
                        snapshot=snapshot,
                        capability=capability,
                        semantic_status=cap_semantic,
                        item_count=item_count,
                        quality_score=quality_score,
                        metadata=detail_metadata,
                    )

                    if cap_semantic == SemanticStatus.SUCCESS:
                        counters["success"] += 1
                    elif cap_semantic == SemanticStatus.PARTIAL:
                        counters["partial"] += 1
                    elif cap_semantic == SemanticStatus.EMPTY:
                        counters["empty"] += 1
                    else:
                        counters["errors"] += 1

                    if kind == "lineups":
                        counters["players_seen"] += (
                            self.capture_player_identities(
                                provider=provider,
                                payload=response.payload,
                                link=link,
                            )
                        )

                    self.stdout.write(
                        f"  {kind:14} "
                        f"{cap_semantic:10} "
                        f"items={item_count:3} "
                        f"source="
                        f"{detail_metadata.get('goal_source')}"
                    )

                    if sleep_seconds > 0:
                        time.sleep(sleep_seconds)

            if counters["errors"] == 0:
                run.status = FetchRunStatus.SUCCESS
            elif counters["success"] > 0:
                run.status = FetchRunStatus.PARTIAL
            else:
                run.status = FetchRunStatus.FAILED

        except Exception as exc:
            run.status = FetchRunStatus.FAILED
            run.error = str(exc)
            counters["errors"] += 1
            raise

        finally:
            run.finished_at = timezone.now()
            run.request_count = counters["requests"]
            run.success_count = counters["success"]
            run.empty_count = counters["empty"]
            run.error_count = counters["errors"]
            run.metadata = {
                **(run.metadata or {}),
                "counters": counters,
            }
            run.save()

        self.stdout.write("")
        self.stdout.write("=" * 110)
        self.stdout.write("GOAL API DETAIL COLLECTION")
        self.stdout.write("=" * 110)

        for key, value in counters.items():
            self.stdout.write(
                f"{key:20} {value}"
            )

        self.stdout.write(
            f"{'run_id':20} {run.pk}"
        )
        self.stdout.write(
            f"{'status':20} {run.status}"
        )

    def persist_snapshot(
        self,
        *,
        provider,
        run,
        link,
        response,
        capability,
        kind,
        semantic_status,
        detail_metadata,
    ):
        raw = response.raw_body or b""

        payload = (
            response.payload
            if isinstance(response.payload, (dict, list))
            else None
        )

        fetched_at = timezone.now()

        kickoff = link.source_kickoff

        if kickoff:
            if fetched_at < kickoff:
                phase = ObservationPhase.PREMATCH
            else:
                phase = ObservationPhase.POSTMATCH
        else:
            phase = ObservationPhase.UNKNOWN

        return ProviderRawSnapshot.objects.create(
            provider=provider,
            fetch_run=run,
            capability=capability,
            phase=phase,
            endpoint=response.path,
            request_key=(
                f"fixture:{link.external_match_id}:"
                f"{kind}"
            ),
            request_params=response.params,
            external_match_id=link.external_match_id,
            external_tournament_id=(
                link.external_tournament_id
            ),
            source_event_time=link.source_kickoff,
            fetched_at=fetched_at,
            http_status=response.status_code,
            semantic_status=semantic_status,
            payload=payload,
            payload_size_bytes=len(raw),
            content_sha256=hashlib.sha256(
                raw
            ).hexdigest(),
            response_headers=response.headers,
            collector_version=COLLECTOR_VERSION,
            schema_version=SCHEMA_VERSION,
            metadata={
                **detail_metadata,
                "canonical_match_id": link.match_id,
                "goal_apiId": (
                    (link.evidence or {}).get("apiId")
                ),
                "historical_availability_proven": False,
            },
        )

    def capture_player_identities(
        self,
        *,
        provider,
        payload,
        link,
    ):
        if not isinstance(payload, dict):
            return 0

        data = payload.get("data")

        if not isinstance(data, dict):
            return 0

        now = timezone.now()
        seen = 0

        for side in ("home", "away"):
            block = data.get(side) or {}

            groups = (
                ("startingLineups", True),
                ("substitutes", False),
            )

            for field, starter in groups:
                rows = block.get(field) or []

                for row in rows:
                    if not isinstance(row, dict):
                        continue

                    player_id = str(
                        row.get("playerId") or ""
                    ).strip()

                    if not player_id:
                        continue

                    api_id = (
                        row.get("playerKey")
                        or row.get("apiId")
                    )

                    name = str(
                        row.get("lineupPlayer")
                        or row.get("playerName")
                        or row.get("name")
                        or ""
                    )

                    evidence = {
                        "apiId": (
                            str(api_id)
                            if api_id is not None
                            else None
                        ),
                        "playerKey": (
                            str(row.get("playerKey"))
                            if row.get("playerKey")
                            is not None
                            else None
                        ),
                        "side": side,
                        "starter": starter,
                        "shirt_number": (
                            row.get("lineupNumber")
                            or row.get("number")
                        ),
                        "position_group": (
                            row.get("playerPosition")
                            or row.get("position")
                        ),
                        "lineup_position": (
                            row.get("lineupPosition")
                        ),
                        "player_country": (
                            row.get("playerCountry")
                        ),
                        "player_age": (
                            row.get("playerAge")
                        ),
                        "fixture_goal_id": (
                            link.external_match_id
                        ),
                    }

                    obj, created = (
                        ProviderEntityLink.objects
                        .get_or_create(
                            provider=provider,
                            entity_type=(
                                ProviderEntityType.PLAYER
                            ),
                            external_id=player_id,
                            defaults={
                                "external_name": name,
                                "parent_external_id": (
                                    link.external_home_team_id
                                    if side == "home"
                                    else link.external_away_team_id
                                ),
                                "evidence": evidence,
                                "first_seen_at": now,
                                "last_seen_at": now,
                            },
                        )
                    )

                    if not created:
                        merged = {
                            **(obj.evidence or {}),
                            **{
                                k: v
                                for k, v in evidence.items()
                                if v is not None
                            },
                        }

                        fields = [
                            "last_seen_at",
                            "evidence",
                        ]

                        obj.last_seen_at = now
                        obj.evidence = merged

                        if name and not obj.external_name:
                            obj.external_name = name
                            fields.append(
                                "external_name"
                            )

                        obj.save(
                            update_fields=fields
                        )

                    for namespace, value, primary in (
                        (
                            "goal_internal_id",
                            player_id,
                            True,
                        ),
                        (
                            "api_id",
                            api_id,
                            False,
                        ),
                        (
                            "player_key",
                            row.get("playerKey"),
                            False,
                        ),
                    ):
                        if value in (None, ""):
                            continue

                        result = touch_provider_identifier(
                            obj,
                            namespace,
                            value,
                            is_primary=primary,
                            seen_at=now,
                            metadata={
                                "source": "goal_api_lineup",
                            },
                        )

                        if result.status == "collision":
                            self.stderr.write(
                                self.style.ERROR(
                                    "PLAYER IDENTIFIER COLLISION "
                                    f"{namespace}={value} "
                                    f"player={player_id}"
                                )
                            )

                    seen += 1

        return seen
