from __future__ import annotations

import hashlib
import json
import re
import time
from collections import Counter

from django.core.management.base import BaseCommand
from django.utils import timezone

from provider_data.adapters.bsd_football import BSDClient
from provider_data.models import (
    Provider,
    ProviderFetchRun,
    ProviderMatchLink,
    ProviderRawSnapshot,
    ProviderSnapshotCapability,
)


COLLECTOR_VERSION = "bsd_quota_backfill_v1"


TASKS = {
    "stats": {
        "capability": "team_match_stats",
        "endpoint": lambda eid: f"/events/{eid}/stats/",
    },
    "player_stats": {
        "capability": "player_match_stats",
        "endpoint": lambda eid: f"/events/{eid}/player-stats/",
    },
    "lineups": {
        "capability": "lineups",
        "endpoint": lambda eid: f"/events/{eid}/lineups/",
    },
    "incidents": {
        "capability": "events",
        "endpoint": lambda eid: f"/events/{eid}/incidents/",
    },
}


def canonical_json(payload):
    return json.dumps(
        payload,
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
        default=str,
    )


def sha256_payload(payload):
    raw = canonical_json(payload).encode("utf-8")
    return (
        hashlib.sha256(raw).hexdigest(),
        len(raw),
    )


def has_concrete_value(value):
    if value is None:
        return False

    if isinstance(value, dict):
        return any(
            has_concrete_value(v)
            for v in value.values()
        )

    if isinstance(value, list):
        return any(
            has_concrete_value(v)
            for v in value
        )

    return True


def extract_player_stats(payload):
    if isinstance(payload, list):
        return payload

    if not isinstance(payload, dict):
        return []

    for key in (
        "player_stats",
        "results",
        "stats",
    ):
        value = payload.get(key)

        if isinstance(value, list):
            return value

    return []


def extract_incidents(payload):
    if isinstance(payload, list):
        return payload

    if isinstance(payload, dict):
        value = payload.get("incidents")

        if isinstance(value, list):
            return value

    return []


def classify(task_name, payload, http_status):
    if http_status == 429:
        return "rate_limited", 0

    if http_status == 403:
        return "forbidden", 0

    if http_status is None or http_status >= 400:
        return "error", 0

    if task_name == "stats":
        if not isinstance(payload, dict):
            return "empty", 0

        stats = payload.get("stats")
        shotmap = payload.get("shotmap") or []
        momentum = payload.get("momentum") or []
        positions = payload.get("average_positions") or {}
        xg_minute = payload.get("xg_per_minute") or []

        useful = (
            has_concrete_value(stats)
            or bool(shotmap)
            or bool(momentum)
            or has_concrete_value(positions)
            or bool(xg_minute)
        )

        return (
            ("success" if useful else "empty"),
            (
                len(shotmap)
                if isinstance(shotmap, list)
                else int(bool(useful))
            ),
        )

    if task_name == "player_stats":
        rows = extract_player_stats(payload)

        return (
            ("success" if rows else "empty"),
            len(rows),
        )

    if task_name == "lineups":
        if not isinstance(payload, dict):
            return "empty", 0

        status = payload.get("lineup_status")
        lineups = payload.get("lineups")

        n = 0

        if isinstance(lineups, dict):
            for side in ("home", "away"):
                block = lineups.get(side)

                if not isinstance(block, dict):
                    continue

                for key in (
                    "players",
                    "substitutes",
                ):
                    value = block.get(key)

                    if isinstance(value, list):
                        n += len(value)

        useful = (
            status in ("confirmed", "predicted")
            and n > 0
        )

        return (
            ("success" if useful else "empty"),
            n,
        )

    if task_name == "incidents":
        rows = extract_incidents(payload)

        return (
            ("success" if rows else "empty"),
            len(rows),
        )

    return "success", 1


def quota_remaining(headers):
    if not headers:
        return None

    h = {
        str(k).lower(): str(v)
        for k, v in headers.items()
    }

    for key in (
        "x-ratelimit-remaining",
        "ratelimit-remaining",
    ):
        value = h.get(key)

        if value:
            m = re.search(r"\d+", value)

            if m:
                return int(m.group())

    value = h.get("ratelimit", "")

    patterns = (
        r"remaining\s*=\s*(\d+)",
        r"remaining\s*:\s*(\d+)",
        r"r\s*=\s*(\d+)",
    )

    for pattern in patterns:
        m = re.search(
            pattern,
            value,
            flags=re.I,
        )

        if m:
            return int(m.group(1))

    return None


class Command(BaseCommand):
    """
    DEPRECATED.

    Replaced by collect_bsd_global_enrichment.
    Historical v1 runs produced duplicate team_match_stats snapshots
    for some events. Keep for forensic reproducibility only.
    Do not use for new collection.
    """
    help = (
        "Consume available BSD daily quota on missing "
        "historical enrichment, safely and resumably."
    )

    def add_arguments(self, parser):
        parser.add_argument(
            "--max-requests",
            type=int,
            default=7500,
        )

        parser.add_argument(
            "--reserve",
            type=int,
            default=3,
        )

        parser.add_argument(
            "--rich-year",
            type=int,
            default=2023,
        )

        parser.add_argument(
            "--sleep",
            type=float,
            default=0.10,
        )

        parser.add_argument(
            "--dry-run",
            action="store_true",
        )

    def handle(self, *args, **options):
        provider = Provider.objects.get(
            slug="bsd_football"
        )

        now = timezone.now()

        links = list(
            ProviderMatchLink.objects
            .filter(
                provider=provider,
                is_safe=True,
                source_kickoff__lt=now,
                match__home_score__isnull=False,
                match__away_score__isnull=False,
            )
            .select_related("match")
            .order_by("-source_kickoff")
        )

        print("=" * 120)
        print("BSD QUOTA BACKFILL v1")
        print("=" * 120)
        print("settled safe links:", len(links))

        # ---------------------------------------------------------------------
        # Existing completed raw snapshots
        # ---------------------------------------------------------------------

        completed = {
            "stats": set(),
            "player_stats": set(),
            "lineups": set(),
            "incidents": set(),
        }

        snaps = (
            ProviderRawSnapshot.objects
            .filter(
                provider=provider,
                semantic_status__in=(
                    "success",
                    "partial",
                    "empty",
                ),
            )
            .exclude(external_match_id="")
            .values(
                "external_match_id",
                "capability",
                "endpoint",
            )
        )

        for row in snaps:
            eid = str(row["external_match_id"])
            cap = row["capability"]
            endpoint = row["endpoint"] or ""

            if cap == "team_match_stats":
                completed["stats"].add(eid)

            elif cap == "player_match_stats":
                completed["player_stats"].add(eid)

            elif cap == "lineups":
                completed["lineups"].add(eid)

            elif (
                cap == "events"
                and "/incidents/" in endpoint
            ):
                completed["incidents"].add(eid)

        # ---------------------------------------------------------------------
        # Priority plan
        # ---------------------------------------------------------------------

        rich = [
            link
            for link in links
            if (
                link.source_kickoff
                and link.source_kickoff.year
                >= options["rich_year"]
            )
        ]

        older = [
            link
            for link in links
            if (
                link.source_kickoff
                and link.source_kickoff.year
                < options["rich_year"]
            )
        ]

        plan = []
        planned_keys = set()

        def add_stage(task_name, rows):
            for link in rows:
                eid = str(link.external_match_id)

                if eid in completed[task_name]:
                    continue

                key = (task_name, eid)

                if key in planned_keys:
                    continue

                planned_keys.add(key)

                plan.append(
                    (
                        task_name,
                        link,
                    )
                )

        # Highest-value recent data first.
        add_stage("stats", rich)
        add_stage("player_stats", rich)
        add_stage("lineups", rich)
        add_stage("incidents", rich)

        # Then broaden team statistics backwards in time.
        add_stage("stats", older)

        print("rich-year:", options["rich_year"])
        print("rich settled matches:", len(rich))
        print("older settled matches:", len(older))

        print()
        print("ALREADY COLLECTED")

        for key in (
            "stats",
            "player_stats",
            "lineups",
            "incidents",
        ):
            print(
                f"{key:20}",
                len(completed[key]),
            )

        planned_counts = Counter(
            name
            for name, _ in plan
        )

        print()
        print("PLAN")

        for key in (
            "stats",
            "player_stats",
            "lineups",
            "incidents",
        ):
            print(
                f"{key:20}",
                planned_counts[key],
            )

        print(
            "total planned:",
            len(plan),
        )

        if options["dry_run"]:
            print()
            print("DRY RUN — NO HTTP / NO WRITES")
            return

        # ---------------------------------------------------------------------
        # One fetch run per capability
        # ---------------------------------------------------------------------

        runs = {}
        run_stats = {}

        def get_run(task_name):
            capability = TASKS[
                task_name
            ]["capability"]

            if capability in runs:
                return runs[capability]

            run = ProviderFetchRun.objects.create(
                provider=provider,
                capability=capability,
                scope_key=COLLECTOR_VERSION,
                scope={
                    "collector": COLLECTOR_VERSION,
                    "mode": "daily_quota_fill",
                    "rich_year": options[
                        "rich_year"
                    ],
                    "max_requests": options[
                        "max_requests"
                    ],
                },
                status="running",
            )

            runs[capability] = run

            run_stats[capability] = Counter()

            return run

        client = BSDClient()

        total_requests = 0
        stopped_reason = ""
        consecutive_errors = 0
        last_remaining = None

        try:
            for index, (
                task_name,
                link,
            ) in enumerate(plan, start=1):

                if (
                    total_requests
                    >= options["max_requests"]
                ):
                    stopped_reason = (
                        "local_request_budget"
                    )
                    break

                eid = str(
                    link.external_match_id
                )

                endpoint = TASKS[
                    task_name
                ]["endpoint"](eid)

                run = get_run(
                    task_name
                )

                capability = TASKS[
                    task_name
                ]["capability"]

                try:
                    response = client.get(
                        endpoint
                    )

                    total_requests += 1

                    status_code = (
                        response.status
                    )

                    payload = (
                        response.payload
                    )

                    headers = (
                        response.headers
                        or {}
                    )

                    semantic_status, item_count = (
                        classify(
                            task_name,
                            payload,
                            status_code,
                        )
                    )

                    digest, payload_size = (
                        sha256_payload(
                            payload
                        )
                    )

                    snapshot = (
                        ProviderRawSnapshot.objects
                        .create(
                            provider=provider,
                            fetch_run=run,
                            capability=capability,
                            phase="postmatch",
                            endpoint=endpoint,
                            request_key=(
                                f"{task_name}:"
                                f"{eid}"
                            ),
                            request_params={},
                            external_match_id=eid,
                            external_tournament_id=str(
                                link.external_tournament_id
                                or ""
                            ),
                            source_event_time=(
                                link.source_kickoff
                            ),
                            http_status=(
                                status_code
                            ),
                            semantic_status=(
                                semantic_status
                            ),
                            payload=payload,
                            payload_size_bytes=(
                                payload_size
                            ),
                            content_sha256=(
                                digest
                            ),
                            response_headers=(
                                headers
                            ),
                            collector_version=(
                                COLLECTOR_VERSION
                            ),
                            schema_version="v2",
                            metadata={
                                "canonical_match_id": (
                                    link.match_id
                                ),
                                "task": (
                                    task_name
                                ),
                                "quota_fill": True,
                            },
                        )
                    )

                    ProviderSnapshotCapability.objects.create(
                        snapshot=snapshot,
                        capability=capability,
                        semantic_status=(
                            semantic_status
                        ),
                        item_count=max(
                            item_count,
                            0,
                        ),
                        quality_score=(
                            1.0
                            if semantic_status
                            == "success"
                            else 0.0
                        ),
                        metadata={
                            "task": task_name,
                            "collector": (
                                COLLECTOR_VERSION
                            ),
                        },
                    )

                    stats = run_stats[
                        capability
                    ]

                    stats["request"] += 1

                    if (
                        semantic_status
                        == "success"
                    ):
                        stats["success"] += 1
                        consecutive_errors = 0

                    elif (
                        semantic_status
                        == "empty"
                    ):
                        stats["empty"] += 1
                        consecutive_errors = 0

                    else:
                        stats["error"] += 1
                        consecutive_errors += 1

                    last_remaining = (
                        quota_remaining(
                            headers
                        )
                    )

                    if (
                        total_requests % 100
                        == 0
                    ):
                        print(
                            f"{total_requests:5} req | "
                            f"{task_name:13} | "
                            f"event={eid:>8} | "
                            f"http={status_code} | "
                            f"semantic="
                            f"{semantic_status:12} | "
                            f"remaining="
                            f"{last_remaining}"
                        )

                    if status_code == 429:
                        stopped_reason = (
                            "provider_rate_limit"
                        )
                        break

                    if status_code == 403:
                        stopped_reason = (
                            "provider_forbidden"
                        )
                        break

                    if (
                        last_remaining
                        is not None
                        and last_remaining
                        <= options["reserve"]
                    ):
                        stopped_reason = (
                            "provider_quota_reserve"
                        )
                        break

                    if (
                        consecutive_errors
                        >= 5
                    ):
                        stopped_reason = (
                            "five_consecutive_errors"
                        )
                        break

                except Exception as exc:
                    total_requests += 1

                    stats = run_stats[
                        capability
                    ]

                    stats["request"] += 1
                    stats["error"] += 1

                    consecutive_errors += 1

                    print(
                        "ERROR",
                        task_name,
                        eid,
                        repr(exc),
                    )

                    if (
                        consecutive_errors
                        >= 5
                    ):
                        stopped_reason = (
                            "five_consecutive_exceptions"
                        )
                        break

                time.sleep(
                    max(
                        options["sleep"],
                        0,
                    )
                )

        finally:
            finished = timezone.now()

            for capability, run in (
                runs.items()
            ):
                stats = run_stats[
                    capability
                ]

                run.request_count = stats[
                    "request"
                ]

                run.success_count = stats[
                    "success"
                ]

                run.empty_count = stats[
                    "empty"
                ]

                run.error_count = stats[
                    "error"
                ]

                if stats["error"]:
                    run.status = "partial"
                else:
                    run.status = "success"

                run.finished_at = finished

                run.metadata = {
                    **(
                        run.metadata
                        or {}
                    ),
                    "stop_reason": (
                        stopped_reason
                    ),
                    "total_session_requests": (
                        total_requests
                    ),
                    "last_quota_remaining": (
                        last_remaining
                    ),
                }

                run.save()

        print()
        print("=" * 120)
        print("BSD QUOTA BACKFILL COMPLETE")
        print("=" * 120)
        print(
            "requests:",
            total_requests,
        )
        print(
            "stop reason:",
            stopped_reason or "plan_complete",
        )
        print(
            "last quota remaining:",
            last_remaining,
        )

        print()
        print("SESSION")

        for capability, stats in (
            run_stats.items()
        ):
            print(
                f"{capability:24}",
                dict(stats),
            )
