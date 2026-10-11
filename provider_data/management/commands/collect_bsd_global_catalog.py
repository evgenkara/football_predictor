from __future__ import annotations

import hashlib
import json
import re
import time
from http.client import IncompleteRead
from urllib.error import URLError
from urllib.parse import quote

from django.core.management.base import BaseCommand
from django.utils import timezone

from provider_data.adapters.bsd_football import BSDClient
from provider_data.models import (
    Provider,
    ProviderEntityLink,
    ProviderFetchRun,
    ProviderRawSnapshot,
    ProviderSnapshotCapability,
)


COLLECTOR_VERSION = "bsd_global_catalog_v1"


def canonical_json(payload):
    return json.dumps(
        payload,
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
        default=str,
    )


def payload_digest(payload):
    raw = canonical_json(payload).encode("utf-8")

    return (
        hashlib.sha256(raw).hexdigest(),
        len(raw),
    )


def rows_from(payload, *preferred_keys):
    if isinstance(payload, list):
        return payload

    if not isinstance(payload, dict):
        return []

    for key in preferred_keys:
        value = payload.get(key)

        if isinstance(value, list):
            return value

    for key in (
        "results",
        "events",
        "leagues",
        "seasons",
        "data",
    ):
        value = payload.get(key)

        if isinstance(value, list):
            return value

    return []


def scalar_id(value):
    if value is None:
        return ""

    if isinstance(value, dict):
        value = (
            value.get("id")
            or value.get("team_id")
            or value.get("league_id")
            or value.get("season_id")
        )

    if value is None:
        return ""

    return str(value)


def scalar_name(value):
    if isinstance(value, dict):
        return str(
            value.get("name")
            or value.get("short_name")
            or ""
        )

    if isinstance(value, str):
        return value

    return ""


def pick(obj, *keys):
    if not isinstance(obj, dict):
        return None

    for key in keys:
        if key in obj and obj[key] is not None:
            return obj[key]

    return None


def get_side(event, side):
    obj = pick(
        event,
        f"{side}_team",
        side,
    )

    team_id = pick(
        event,
        f"{side}_team_id",
        f"{side}TeamId",
        f"{side}_id",
    )

    team_name = pick(
        event,
        f"{side}_team_name",
        f"{side}TeamName",
        f"{side}_name",
    )

    if isinstance(obj, dict):
        if team_id is None:
            team_id = pick(
                obj,
                "id",
                "team_id",
            )

        if not team_name:
            team_name = pick(
                obj,
                "name",
                "short_name",
            )

    elif isinstance(obj, str) and not team_name:
        team_name = obj

    return (
        scalar_id(team_id),
        str(team_name or ""),
    )


def get_league_id(event, fallback=""):
    value = pick(
        event,
        "league_id",
        "tournament_id",
        "competition_id",
    )

    if value is None:
        obj = pick(
            event,
            "league",
            "tournament",
            "competition",
        )

        value = scalar_id(obj)

    return str(value or fallback or "")


def get_season_id(event):
    value = pick(
        event,
        "season_id",
    )

    if value is None:
        value = scalar_id(
            pick(
                event,
                "season",
            )
        )

    return str(value or "")


def get_kickoff(event):
    value = pick(
        event,
        "event_date",
        "date",
        "start_date",
        "startDate",
        "start_time",
        "kickoff",
        "start_timestamp",
    )

    return str(value or "")


def get_score(event, side):
    value = pick(
        event,
        f"{side}_score",
        f"{side}Score",
    )

    if value is None:
        score = event.get("score")

        if isinstance(score, dict):
            value = pick(
                score,
                side,
                f"{side}_score",
            )

    if isinstance(value, dict):
        value = pick(
            value,
            "current",
            "display",
            "value",
            "fulltime",
        )

    return value


def quota_remaining(headers):
    if not headers:
        return None

    lowered = {
        str(k).lower(): str(v)
        for k, v in headers.items()
    }

    for key in (
        "x-ratelimit-remaining",
        "ratelimit-remaining",
    ):
        value = lowered.get(key)

        if value:
            match = re.search(r"\d+", value)

            if match:
                return int(match.group())

    raw = lowered.get(
        "ratelimit",
        "",
    )

    for pattern in (
        r"remaining\s*=\s*(\d+)",
        r"remaining\s*:\s*(\d+)",
        r"\br\s*=\s*(\d+)",
    ):
        match = re.search(
            pattern,
            raw,
            flags=re.I,
        )

        if match:
            return int(match.group(1))

    return None


class Command(BaseCommand):
    help = (
        "Collect complete BSD football global league/season/event catalog "
        "into provider_data. Raw-first and resumable."
    )

    def add_arguments(self, parser):
        parser.add_argument(
            "--reserve",
            type=int,
            default=100,
        )

        parser.add_argument(
            "--sleep",
            type=float,
            default=0.10,
        )

        parser.add_argument(
            "--max-requests",
            type=int,
            default=2000,
        )

        parser.add_argument(
            "--force",
            action="store_true",
        )

    def handle(self, *args, **options):
        provider = Provider.objects.get(
            slug="bsd_football"
        )

        client = BSDClient()

        reserve = options["reserve"]
        max_requests = options["max_requests"]
        sleep_seconds = max(
            options["sleep"],
            0,
        )
        force = options["force"]

        total_requests = 0
        last_remaining = None
        stopped_reason = ""

        counters = {
            "leagues": 0,
            "seasons": 0,
            "event_pages": 0,
            "events": 0,
            "new_events": 0,
            "teams": 0,
        }

        runs = {}

        def run_for(capability):
            if capability in runs:
                return runs[capability]

            run = ProviderFetchRun.objects.create(
                provider=provider,
                capability=capability,
                scope_key=COLLECTOR_VERSION,
                scope={
                    "mode": "global_catalog",
                    "collector": COLLECTOR_VERSION,
                },
                status="running",
            )

            runs[capability] = {
                "obj": run,
                "request": 0,
                "success": 0,
                "empty": 0,
                "error": 0,
            }

            return runs[capability]

        def finish_runs():
            finished = timezone.now()

            for info in runs.values():
                run = info["obj"]

                run.request_count = info["request"]
                run.success_count = info["success"]
                run.empty_count = info["empty"]
                run.error_count = info["error"]

                run.status = (
                    "partial"
                    if info["error"]
                    else "success"
                )

                run.finished_at = finished

                run.metadata = {
                    **(run.metadata or {}),
                    "stop_reason": stopped_reason,
                    "session_requests": total_requests,
                    "last_quota_remaining": last_remaining,
                }

                run.save()

        def previous_snapshot(capability, request_key):
            if force:
                return None

            return (
                ProviderRawSnapshot.objects
                .filter(
                    provider=provider,
                    capability=capability,
                    collector_version=COLLECTOR_VERSION,
                    request_key=request_key,
                    semantic_status__in=(
                        "success",
                        "empty",
                        "partial",
                    ),
                )
                .order_by("-fetched_at")
                .first()
            )

        def fetch(
            capability,
            endpoint,
            request_key,
            *,
            external_tournament_id="",
        ):
            nonlocal total_requests
            nonlocal last_remaining
            nonlocal stopped_reason

            previous = previous_snapshot(
                capability,
                request_key,
            )

            if previous is not None:
                return (
                    previous.payload,
                    previous,
                    True,
                )

            if total_requests >= max_requests:
                stopped_reason = "local_request_budget"
                raise StopIteration

            info = run_for(capability)

            response = None
            last_exc = None

            for attempt in range(1, 6):
                try:
                    # Count every real HTTP attempt because even a broken
                    # response may consume provider quota.
                    total_requests += 1
                    info["request"] += 1

                    response = client.get(endpoint)
                    last_exc = None
                    break

                except (
                    IncompleteRead,
                    URLError,
                    TimeoutError,
                    ConnectionError,
                    OSError,
                ) as exc:
                    last_exc = exc

                    print(
                        f"    TRANSIENT ERROR "
                        f"attempt={attempt}/5 "
                        f"endpoint={endpoint} "
                        f"{type(exc).__name__}: {exc}"
                    )

                    if attempt < 5:
                        time.sleep(
                            1.5 * attempt
                        )

            if response is None:
                info["error"] += 1
                stopped_reason = (
                    "transient_http_failure"
                )

                print(
                    "    STOPPING CLEANLY — "
                    "failed page will be retried "
                    "on next run:",
                    endpoint,
                    repr(last_exc),
                )

                raise StopIteration

            status = response.status
            payload = response.payload
            headers = response.headers or {}

            last_remaining = quota_remaining(
                headers
            )

            if status == 429:
                info["error"] += 1
                stopped_reason = "provider_rate_limit"
                raise StopIteration

            if status == 403:
                info["error"] += 1
                stopped_reason = "provider_forbidden"
                raise StopIteration

            semantic = (
                "success"
                if status == 200
                else "error"
            )

            digest, size = payload_digest(
                payload
            )

            snapshot = ProviderRawSnapshot.objects.create(
                provider=provider,
                fetch_run=info["obj"],
                capability=capability,
                phase="unknown",
                endpoint=endpoint,
                request_key=request_key,
                request_params={},
                external_tournament_id=str(
                    external_tournament_id or ""
                ),
                http_status=status,
                semantic_status=semantic,
                payload=payload,
                payload_size_bytes=size,
                content_sha256=digest,
                response_headers=headers,
                collector_version=COLLECTOR_VERSION,
                schema_version="v2",
                metadata={
                    "global_catalog": True,
                },
            )

            ProviderSnapshotCapability.objects.create(
                snapshot=snapshot,
                capability=capability,
                semantic_status=semantic,
                item_count=0,
                quality_score=(
                    1.0
                    if semantic == "success"
                    else 0.0
                ),
                metadata={
                    "collector": COLLECTOR_VERSION,
                },
            )

            if semantic == "success":
                info["success"] += 1
            else:
                info["error"] += 1

            if (
                last_remaining is not None
                and last_remaining <= reserve
            ):
                stopped_reason = "provider_quota_reserve"

            time.sleep(
                sleep_seconds
            )

            return (
                payload,
                snapshot,
                False,
            )

        def upsert_entity(
            entity_type,
            external_id,
            *,
            name="",
            parent_external_id="",
            evidence=None,
        ):
            if not external_id:
                return False

            now = timezone.now()

            obj, created = (
                ProviderEntityLink.objects
                .get_or_create(
                    provider=provider,
                    entity_type=entity_type,
                    external_id=str(external_id),
                    defaults={
                        "external_name": str(
                            name or ""
                        )[:255],
                        "parent_external_id": str(
                            parent_external_id or ""
                        ),
                        "evidence": evidence or {},
                        "last_seen_at": now,
                    },
                )
            )

            if created:
                return True

            changed = []

            if (
                name
                and not obj.external_name
            ):
                obj.external_name = str(
                    name
                )[:255]
                changed.append(
                    "external_name"
                )

            if (
                parent_external_id
                and not obj.parent_external_id
            ):
                obj.parent_external_id = str(
                    parent_external_id
                )
                changed.append(
                    "parent_external_id"
                )

            if evidence:
                merged = {
                    **(obj.evidence or {}),
                    **evidence,
                }

                if merged != obj.evidence:
                    obj.evidence = merged
                    changed.append(
                        "evidence"
                    )

            obj.last_seen_at = now
            changed.append(
                "last_seen_at"
            )

            obj.save(
                update_fields=changed
            )

            return False

        def process_event(event, league_id):
            event_id = scalar_id(
                pick(
                    event,
                    "id",
                    "event_id",
                )
            )

            if not event_id:
                return

            home_id, home_name = (
                get_side(
                    event,
                    "home",
                )
            )

            away_id, away_name = (
                get_side(
                    event,
                    "away",
                )
            )

            event_league_id = (
                get_league_id(
                    event,
                    fallback=league_id,
                )
            )

            season_id = (
                get_season_id(
                    event
                )
            )

            evidence = {
                "kickoff": get_kickoff(
                    event
                ),
                "home_team_id": home_id,
                "away_team_id": away_id,
                "home_name": home_name,
                "away_name": away_name,
                "league_id": event_league_id,
                "season_id": season_id,
                "status": pick(
                    event,
                    "status",
                ),
                "home_score": get_score(
                    event,
                    "home",
                ),
                "away_score": get_score(
                    event,
                    "away",
                ),
            }

            created = upsert_entity(
                "match",
                event_id,
                name=(
                    f"{home_name} - "
                    f"{away_name}"
                ).strip(" -"),
                parent_external_id=(
                    event_league_id
                ),
                evidence=evidence,
            )

            counters["events"] += 1

            if created:
                counters[
                    "new_events"
                ] += 1

            if home_id:
                if upsert_entity(
                    "team",
                    home_id,
                    name=home_name,
                    parent_external_id=(
                        event_league_id
                    ),
                ):
                    counters["teams"] += 1

            if away_id:
                if upsert_entity(
                    "team",
                    away_id,
                    name=away_name,
                    parent_external_id=(
                        event_league_id
                    ),
                ):
                    counters["teams"] += 1

            if season_id:
                upsert_entity(
                    "season",
                    season_id,
                    parent_external_id=(
                        event_league_id
                    ),
                )

        print("=" * 120)
        print("BSD GLOBAL CATALOG v1")
        print("=" * 120)

        try:
            # ================================================================
            # LEAGUES
            # ================================================================

            payload, _, cached = fetch(
                "tournament_identity",
                "/leagues/?limit=200&offset=0",
                "global:leagues:0",
            )

            leagues = rows_from(
                payload,
                "results",
                "leagues",
            )

            print(
                "leagues discovered:",
                len(leagues),
                "(cached)" if cached else "",
            )

            for league in leagues:
                league_id = scalar_id(
                    pick(
                        league,
                        "id",
                        "league_id",
                    )
                )

                if not league_id:
                    continue

                league_name = str(
                    pick(
                        league,
                        "name",
                    )
                    or ""
                )

                upsert_entity(
                    "tournament",
                    league_id,
                    name=league_name,
                    evidence={
                        "country": pick(
                            league,
                            "country",
                        ),
                        "country_code": pick(
                            league,
                            "country_code",
                        ),
                    },
                )

                counters["leagues"] += 1

            # ================================================================
            # EACH LEAGUE: SEASONS + ALL EVENTS
            # ================================================================

            for pos, league in enumerate(
                leagues,
                start=1,
            ):
                league_id = scalar_id(
                    pick(
                        league,
                        "id",
                        "league_id",
                    )
                )

                if not league_id:
                    continue

                league_name = str(
                    pick(
                        league,
                        "name",
                    )
                    or ""
                )

                print()
                print(
                    f"[{pos:02}/{len(leagues):02}] "
                    f"league={league_id} "
                    f"{league_name}"
                )

                # ------------------------------------------------------------
                # SEASONS
                # ------------------------------------------------------------

                endpoint = (
                    f"/leagues/"
                    f"{quote(league_id)}/"
                    f"seasons/"
                )

                payload, _, cached = fetch(
                    "season_identity",
                    endpoint,
                    (
                        f"global:league:"
                        f"{league_id}:seasons"
                    ),
                    external_tournament_id=(
                        league_id
                    ),
                )

                seasons = rows_from(
                    payload,
                    "seasons",
                    "results",
                )

                for season in seasons:
                    season_id = scalar_id(
                        pick(
                            season,
                            "id",
                            "season_id",
                        )
                    )

                    if not season_id:
                        continue

                    upsert_entity(
                        "season",
                        season_id,
                        name=str(
                            pick(
                                season,
                                "name",
                            )
                            or ""
                        ),
                        parent_external_id=(
                            league_id
                        ),
                        evidence={
                            "year": pick(
                                season,
                                "year",
                            ),
                            "start_date": pick(
                                season,
                                "start_date",
                            ),
                            "end_date": pick(
                                season,
                                "end_date",
                            ),
                            "is_current": pick(
                                season,
                                "is_current",
                            ),
                        },
                    )

                    counters[
                        "seasons"
                    ] += 1

                # ------------------------------------------------------------
                # EVENTS — full historical league catalog
                # ------------------------------------------------------------

                offset = 0
                page = 0

                while True:
                    endpoint = (
                        "/events/"
                        f"?league_id={quote(league_id)}"
                        "&limit=200"
                        f"&offset={offset}"
                    )

                    payload, _, cached = fetch(
                        "fixtures",
                        endpoint,
                        (
                            f"global:league:"
                            f"{league_id}:"
                            f"events:{offset}"
                        ),
                        external_tournament_id=(
                            league_id
                        ),
                    )

                    events = rows_from(
                        payload,
                        "results",
                        "events",
                    )

                    if not events:
                        break

                    counters[
                        "event_pages"
                    ] += 1

                    for event in events:
                        process_event(
                            event,
                            league_id,
                        )

                    page += 1

                    total = None

                    if isinstance(
                        payload,
                        dict,
                    ):
                        total = payload.get(
                            "count"
                        )

                    print(
                        f"    page={page:3} "
                        f"offset={offset:6} "
                        f"rows={len(events):3} "
                        f"total={total} "
                        f"remaining="
                        f"{last_remaining} "
                        f"{'(cached)' if cached else ''}"
                    )

                    if (
                        isinstance(total, int)
                        and offset + len(events)
                        >= total
                    ):
                        break

                    if len(events) < 200:
                        break

                    offset += len(events)

                    if stopped_reason:
                        raise StopIteration

        except StopIteration:
            pass

        finally:
            finish_runs()

        print()
        print("=" * 120)
        print("BSD GLOBAL CATALOG COMPLETE")
        print("=" * 120)

        print(
            "requests:",
            total_requests,
        )

        print(
            "stop reason:",
            stopped_reason or "catalog_complete",
        )

        print(
            "last quota remaining:",
            last_remaining,
        )

        print()
        print("COUNTERS")

        for key, value in counters.items():
            print(
                f"{key:20}",
                value,
            )

        print()
        print("ENTITY GRAPH TOTALS")

        for entity_type in (
            "tournament",
            "season",
            "team",
            "match",
        ):
            n = (
                ProviderEntityLink.objects
                .filter(
                    provider=provider,
                    entity_type=entity_type,
                )
                .count()
            )

            print(
                f"{entity_type:20}",
                n,
            )
