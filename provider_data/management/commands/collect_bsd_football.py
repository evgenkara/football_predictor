from __future__ import annotations

import hashlib
import json
import time

from django.core.management.base import (
    BaseCommand,
    CommandError,
)
from django.utils import timezone
from django.utils.dateparse import (
    parse_datetime,
)

from provider_data.adapters.bsd_football import (
    BSDClient,
)
from provider_data.models import (
    FetchRunStatus,
    ObservationPhase,
    Provider,
    ProviderCapabilityCode,
    ProviderEntityLink,
    ProviderEntityType,
    ProviderFetchRun,
    ProviderRawSnapshot,
    ProviderSnapshotCapability,
    SemanticStatus,
)


COLLECTOR_VERSION = "bsd_football_v1"
SCHEMA_VERSION = "raw_v1"

DEFAULT_LEAGUES = (
    52,  # Chinese Super League
    51,  # Emperor Cup
    49,  # J1 League
    50,  # K League 1
)


def canonical_bytes(payload):
    return json.dumps(
        payload,
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
        default=str,
    ).encode("utf-8")


def payload_count(payload):
    if payload is None:
        return 0

    if isinstance(payload, list):
        return len(payload)

    if isinstance(payload, dict):
        for key in (
            "results",
            "events",
            "matches",
            "items",
        ):
            value = payload.get(key)

            if isinstance(value, list):
                return len(value)

        return 1 if payload else 0

    return 1


def event_rows(payload):
    if isinstance(payload, list):
        return payload

    if not isinstance(payload, dict):
        return []

    for key in (
        "results",
        "events",
        "matches",
    ):
        value = payload.get(key)

        if isinstance(value, list):
            return value

    return []


def season_rows(payload):
    if isinstance(payload, list):
        return payload

    if not isinstance(payload, dict):
        return []

    for key in (
        "results",
        "seasons",
        "data",
    ):
        value = payload.get(key)

        if isinstance(value, list):
            return value

    # BSD may return one season object directly.
    if (
        payload.get("id") is not None
        and (
            "stages" in payload
            or "name" in payload
        )
    ):
        return [payload]

    return []


def phase_for_event(event):
    status = str(
        event.get("status") or ""
    ).lower()

    if status in {
        "finished",
        "complete",
        "completed",
        "ended",
    }:
        return ObservationPhase.POSTMATCH

    if status in {
        "live",
        "inprogress",
        "in_progress",
    }:
        return ObservationPhase.LIVE

    return ObservationPhase.PREMATCH


def source_time(event):
    value = event.get(
        "event_date"
    )

    if not value:
        return None

    dt = parse_datetime(
        str(value)
    )

    return dt


class Command(BaseCommand):
    help = (
        "Collect BSD Football raw data into "
        "Provider Data Foundation."
    )

    def add_arguments(self, parser):
        parser.add_argument(
            "--league-id",
            action="append",
            type=int,
            dest="league_ids",
        )

        parser.add_argument(
            "--status",
            default="finished",
            choices=(
                "finished",
                "notstarted",
                "live",
                "all",
            ),
        )

        parser.add_argument(
            "--max-events",
            type=int,
            default=20,
            help=(
                "0 = unlimited; otherwise "
                "maximum events per league."
            ),
        )

        parser.add_argument(
            "--page-size",
            type=int,
            default=200,
        )

        parser.add_argument(
            "--sleep",
            type=float,
            default=0.15,
        )

        parser.add_argument(
            "--no-details",
            action="store_true",
        )

    def handle(self, *args, **options):
        league_ids = (
            options["league_ids"]
            or list(DEFAULT_LEAGUES)
        )

        max_events = options[
            "max_events"
        ]

        page_size = min(
            max(
                options["page_size"],
                1,
            ),
            200,
        )

        sleep_seconds = max(
            options["sleep"],
            0.0,
        )

        status_filter = options[
            "status"
        ]

        client = BSDClient()

        provider, _ = (
            Provider.objects.update_or_create(
                slug="bsd_football",
                defaults={
                    "name": (
                        "BSD Football API"
                    ),
                    "source_kind": (
                        "aggregator"
                    ),
                    "base_url": (
                        "https://"
                        "sports.bzzoiro.com"
                    ),
                    "is_enabled": True,
                    "metadata": {
                        "region": "global",
                        "auth": "token",
                        "admission_state": (
                            "collecting"
                        ),
                    },
                },
            )
        )

        run = ProviderFetchRun.objects.create(
            provider=provider,
            capability=(
                ProviderCapabilityCode.FIXTURES
            ),
            scope_key=(
                "bsd:"
                + ",".join(
                    str(x)
                    for x in league_ids
                )
                + ":"
                + status_filter
            ),
            scope={
                "league_ids": league_ids,
                "status": status_filter,
                "max_events": max_events,
            },
            status=FetchRunStatus.RUNNING,
            metadata={
                "collector_version": (
                    COLLECTOR_VERSION
                ),
                "multi_capability": True,
            },
        )

        counters = {
            "requests": 0,
            "success": 0,
            "empty": 0,
            "errors": 0,
            "events": 0,
            "stats": 0,
            "lineups": 0,
        }

        try:
            for league_id in league_ids:
                self._collect_league(
                    client=client,
                    provider=provider,
                    run=run,
                    league_id=league_id,
                    status_filter=(
                        status_filter
                    ),
                    max_events=max_events,
                    page_size=page_size,
                    sleep_seconds=(
                        sleep_seconds
                    ),
                    no_details=options[
                        "no_details"
                    ],
                    counters=counters,
                )

        except Exception as exc:
            run.status = (
                FetchRunStatus.FAILED
            )
            run.error = str(exc)
            run.finished_at = timezone.now()

            self._apply_counters(
                run,
                counters,
            )

            run.save()

            raise

        run.status = (
            FetchRunStatus.PARTIAL
            if counters["errors"]
            else FetchRunStatus.SUCCESS
        )

        run.finished_at = timezone.now()

        self._apply_counters(
            run,
            counters,
        )

        run.save()

        self.stdout.write("")
        self.stdout.write(
            "=" * 100
        )
        self.stdout.write(
            "BSD FOOTBALL COLLECTION"
        )
        self.stdout.write(
            "=" * 100
        )

        for key, value in counters.items():
            self.stdout.write(
                f"{key:20} {value}"
            )

    def _collect_league(
        self,
        *,
        client,
        provider,
        run,
        league_id,
        status_filter,
        max_events,
        page_size,
        sleep_seconds,
        no_details,
        counters,
    ):
        self.stdout.write("")
        self.stdout.write(
            f"LEAGUE {league_id}"
        )

        # ---------------------------------------------------------
        # League metadata
        # ---------------------------------------------------------

        league = self._request(
            client=client,
            provider=provider,
            run=run,
            capability=(
                ProviderCapabilityCode
                .TOURNAMENT_IDENTITY
            ),
            endpoint=(
                f"/leagues/{league_id}/"
            ),
            request_key=(
                f"league:{league_id}"
            ),
            params={},
            external_tournament_id=(
                str(league_id)
            ),
            phase=ObservationPhase.UNKNOWN,
            counters=counters,
        )

        if isinstance(
            league,
            dict,
        ):
            self._touch_entity(
                provider=provider,
                entity_type=(
                    ProviderEntityType
                    .TOURNAMENT
                ),
                external_id=league_id,
                external_name=(
                    league.get("name")
                    or ""
                ),
                evidence={
                    "source": (
                        "bsd_league_detail"
                    ),
                },
            )

        self._sleep(
            sleep_seconds
        )

        # ---------------------------------------------------------
        # Seasons
        # ---------------------------------------------------------

        seasons = self._request(
            client=client,
            provider=provider,
            run=run,
            capability=(
                ProviderCapabilityCode
                .SEASON_IDENTITY
            ),
            endpoint=(
                f"/leagues/{league_id}/"
                "seasons/"
            ),
            request_key=(
                f"league:{league_id}:seasons"
            ),
            params={},
            external_tournament_id=(
                str(league_id)
            ),
            phase=ObservationPhase.UNKNOWN,
            counters=counters,
        )

        for season in season_rows(
            seasons
        ):
            season_id = season.get("id")

            if season_id is None:
                continue

            self._touch_entity(
                provider=provider,
                entity_type=(
                    ProviderEntityType.SEASON
                ),
                external_id=season_id,
                external_name=(
                    season.get("name")
                    or ""
                ),
                parent_external_id=(
                    str(league_id)
                ),
                evidence={
                    "source": (
                        "bsd_league_seasons"
                    ),
                },
            )

        self._sleep(
            sleep_seconds
        )

        # ---------------------------------------------------------
        # Event pagination
        # ---------------------------------------------------------

        offset = 0
        collected = 0

        while True:
            params = {
                "league_id": league_id,
                "limit": page_size,
                "offset": offset,
            }

            if status_filter != "all":
                params[
                    "status"
                ] = status_filter

            payload = self._request(
                client=client,
                provider=provider,
                run=run,
                capability=(
                    ProviderCapabilityCode
                    .FIXTURES
                ),
                endpoint="/events/",
                request_key=(
                    f"league:{league_id}:"
                    f"events:{offset}"
                ),
                params=params,
                external_tournament_id=(
                    str(league_id)
                ),
                phase=ObservationPhase.UNKNOWN,
                counters=counters,
            )

            rows = event_rows(
                payload
            )

            if not rows:
                break

            for event in rows:
                if (
                    max_events
                    and collected
                    >= max_events
                ):
                    return

                self._register_event_entities(
                    provider=provider,
                    league_id=league_id,
                    event=event,
                )

                collected += 1
                counters["events"] += 1

                if not no_details:
                    self._collect_event_details(
                        client=client,
                        provider=provider,
                        run=run,
                        league_id=league_id,
                        event=event,
                        sleep_seconds=(
                            sleep_seconds
                        ),
                        counters=counters,
                    )

            if len(rows) < page_size:
                break

            offset += page_size

            self._sleep(
                sleep_seconds
            )

    def _collect_event_details(
        self,
        *,
        client,
        provider,
        run,
        league_id,
        event,
        sleep_seconds,
        counters,
    ):
        event_id = event.get("id")

        if event_id is None:
            return

        event_id = str(
            event_id
        )

        phase = phase_for_event(
            event
        )

        source_event_time = (
            source_time(event)
        )

        common = {
            "external_match_id": event_id,
            "external_tournament_id": (
                str(league_id)
            ),
            "source_event_time": (
                source_event_time
            ),
            "phase": phase,
        }

        # Match detail / result / context
        detail_capability = (
            ProviderCapabilityCode.RESULTS
            if phase
            == ObservationPhase.POSTMATCH
            else ProviderCapabilityCode.FIXTURES
        )

        detail = self._request(
            client=client,
            provider=provider,
            run=run,
            capability=detail_capability,
            endpoint=(
                f"/events/{event_id}/"
            ),
            request_key=(
                f"event:{event_id}:detail"
            ),
            params={},
            counters=counters,
            **common,
        )

        if isinstance(detail, dict):
            self._register_event_entities(
                provider=provider,
                league_id=league_id,
                event=detail,
            )

        self._sleep(
            sleep_seconds
        )

        # Full match statistics, xG,
        # shotmap, average positions, momentum.
        stats = self._request(
            client=client,
            provider=provider,
            run=run,
            capability=(
                ProviderCapabilityCode
                .TEAM_MATCH_STATS
            ),
            endpoint=(
                f"/events/{event_id}/stats/"
            ),
            request_key=(
                f"event:{event_id}:stats"
            ),
            params={},
            counters=counters,
            **common,
        )

        if payload_count(stats):
            counters["stats"] += 1

        self._sleep(
            sleep_seconds
        )

        # Lineups + unavailable players.
        lineups = self._request(
            client=client,
            provider=provider,
            run=run,
            capability=(
                ProviderCapabilityCode.LINEUPS
            ),
            endpoint=(
                f"/events/{event_id}/"
                "lineups/"
            ),
            request_key=(
                f"event:{event_id}:lineups"
            ),
            params={},
            counters=counters,
            extra_capabilities=(
                (
                    ProviderCapabilityCode
                    .INJURIES
                ),
            ),
            **common,
        )

        if payload_count(lineups):
            counters["lineups"] += 1

    def _request(
        self,
        *,
        client,
        provider,
        run,
        capability,
        endpoint,
        request_key,
        params,
        counters,
        phase,
        external_match_id="",
        external_tournament_id="",
        source_event_time=None,
        extra_capabilities=(),
    ):
        response = client.get(
            endpoint,
            params=params,
        )

        counters["requests"] += 1

        payload = response.payload

        item_count = payload_count(
            payload
        )

        if response.status == 429:
            semantic = (
                SemanticStatus.RATE_LIMITED
            )
            counters["errors"] += 1

        elif response.status in {
            401,
            403,
        }:
            semantic = (
                SemanticStatus.FORBIDDEN
            )
            counters["errors"] += 1

        elif (
            response.status is None
            or response.status >= 400
        ):
            semantic = SemanticStatus.ERROR
            counters["errors"] += 1

        elif item_count == 0:
            semantic = SemanticStatus.EMPTY
            counters["empty"] += 1

        else:
            semantic = SemanticStatus.SUCCESS
            counters["success"] += 1

        raw = (
            response.raw
            or canonical_bytes(
                payload
            )
        )

        snapshot = (
            ProviderRawSnapshot.objects
            .create(
                provider=provider,
                fetch_run=run,
                capability=capability,
                phase=phase,
                endpoint=endpoint,
                request_key=request_key,
                request_params=params,
                external_match_id=(
                    external_match_id
                ),
                external_tournament_id=(
                    external_tournament_id
                ),
                source_event_time=(
                    source_event_time
                ),
                http_status=(
                    response.status
                ),
                semantic_status=semantic,
                payload=payload,
                payload_size_bytes=len(raw),
                content_sha256=(
                    hashlib.sha256(
                        raw
                    ).hexdigest()
                ),
                response_headers=(
                    response.headers
                ),
                collector_version=(
                    COLLECTOR_VERSION
                ),
                schema_version=(
                    SCHEMA_VERSION
                ),
                metadata={
                    "error": (
                        response.error
                    ),
                },
            )
        )

        ProviderSnapshotCapability.objects.create(
            snapshot=snapshot,
            capability=capability,
            semantic_status=semantic,
            item_count=item_count,
            metadata={
                "primary": True,
            },
        )

        for extra in extra_capabilities:
            extra_count = 0

            if (
                extra
                == ProviderCapabilityCode.INJURIES
                and isinstance(
                    payload,
                    dict,
                )
            ):
                unavailable = payload.get(
                    "unavailable_players"
                )

                if isinstance(
                    unavailable,
                    list,
                ):
                    extra_count = len(
                        unavailable
                    )

                elif isinstance(
                    unavailable,
                    dict,
                ):
                    extra_count = sum(
                        len(x)
                        for x
                        in unavailable.values()
                        if isinstance(
                            x,
                            list,
                        )
                    )

            extra_status = (
                SemanticStatus.SUCCESS
                if extra_count
                else SemanticStatus.EMPTY
            )

            ProviderSnapshotCapability.objects.create(
                snapshot=snapshot,
                capability=extra,
                semantic_status=(
                    extra_status
                ),
                item_count=extra_count,
                metadata={
                    "derived_from": (
                        capability
                    ),
                },
            )

        return payload

    def _register_event_entities(
        self,
        *,
        provider,
        league_id,
        event,
    ):
        if not isinstance(
            event,
            dict,
        ):
            return

        event_id = event.get("id")

        if event_id is not None:
            self._touch_entity(
                provider=provider,
                entity_type=(
                    ProviderEntityType.MATCH
                ),
                external_id=event_id,
                external_name=(
                    f"{event.get('home_team') or ''}"
                    " - "
                    f"{event.get('away_team') or ''}"
                ).strip(" -"),
                parent_external_id=(
                    str(league_id)
                ),
                evidence={
                    "source": "bsd_event",
                    "event_date": (
                        event.get(
                            "event_date"
                        )
                    ),
                },
            )

        season_id = event.get(
            "season_id"
        )

        if season_id is not None:
            self._touch_entity(
                provider=provider,
                entity_type=(
                    ProviderEntityType.SEASON
                ),
                external_id=season_id,
                parent_external_id=(
                    str(league_id)
                ),
                evidence={
                    "source": (
                        "bsd_event"
                    ),
                },
            )

        for side in (
            "home",
            "away",
        ):
            team_id = event.get(
                f"{side}_team_id"
            )

            if team_id is None:
                continue

            self._touch_entity(
                provider=provider,
                entity_type=(
                    ProviderEntityType.TEAM
                ),
                external_id=team_id,
                external_name=(
                    event.get(
                        f"{side}_team"
                    )
                    or ""
                ),
                parent_external_id=(
                    str(league_id)
                ),
                evidence={
                    "source": (
                        "bsd_event"
                    ),
                    "side": side,
                },
            )

    @staticmethod
    def _touch_entity(
        *,
        provider,
        entity_type,
        external_id,
        external_name="",
        parent_external_id="",
        evidence=None,
    ):
        external_id = str(
            external_id
        )

        obj, created = (
            ProviderEntityLink.objects
            .get_or_create(
                provider=provider,
                entity_type=entity_type,
                external_id=external_id,
                defaults={
                    "external_name": (
                        external_name
                    ),
                    "parent_external_id": (
                        parent_external_id
                    ),
                    "evidence": (
                        evidence or {}
                    ),
                },
            )
        )

        if created:
            return

        changed = []

        if (
            external_name
            and not obj.external_name
        ):
            obj.external_name = (
                external_name
            )
            changed.append(
                "external_name"
            )

        if (
            parent_external_id
            and not obj.parent_external_id
        ):
            obj.parent_external_id = (
                str(
                    parent_external_id
                )
            )
            changed.append(
                "parent_external_id"
            )

        obj.last_seen_at = timezone.now()
        changed.append(
            "last_seen_at"
        )

        if changed:
            obj.save(
                update_fields=changed
            )

    @staticmethod
    def _sleep(seconds):
        if seconds:
            time.sleep(
                seconds
            )

    @staticmethod
    def _apply_counters(
        run,
        counters,
    ):
        run.request_count = counters[
            "requests"
        ]

        run.success_count = counters[
            "success"
        ]

        run.empty_count = counters[
            "empty"
        ]

        run.error_count = counters[
            "errors"
        ]
