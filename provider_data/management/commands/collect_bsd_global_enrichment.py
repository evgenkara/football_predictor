from __future__ import annotations

import hashlib
import json
import os
import re
import time
from datetime import datetime, timezone as dt_timezone

from http.client import IncompleteRead
from urllib.error import URLError

from django.core.management.base import BaseCommand
from django.db.models import Exists, OuterRef, Q
from django.utils import timezone

from provider_data.adapters.bsd_football import BSDClient
from provider_data.models import (
    Provider,
    ProviderFetchRun,
    ProviderMatchLink,
    ProviderRawSnapshot,
    ProviderSnapshotCapability,
)


COLLECTOR_VERSION = "bsd_global_enrichment_v2"

DONE_STATUSES = (
    "success",
    "partial",
    "empty",
)

SPECS = (
    (
        "team_match_stats",
        "stats",
        "/events/{eid}/stats/",
    ),
    (
        "player_match_stats",
        "player_stats",
        "/events/{eid}/player-stats/",
    ),
    (
        "lineups",
        "lineups",
        "/events/{eid}/lineups/",
    ),
    (
        "events",
        "incidents",
        "/events/{eid}/incidents/",
    ),
)


def missing_capability_filter():
    """Only queue safe matches with at least one uncollected BSD capability.

    The Exists annotations are evaluated in PostgreSQL; no 58k-link Python
    materialization, and --limit-matches now bounds actionable candidates.
    Empty/partial/success snapshots are considered already attempted.
    """
    predicate = Q()
    for _, kind, _ in SPECS:
        predicate |= Q(**{f"have_{kind}": False})
    return predicate


def canonical_json(payload):
    return json.dumps(
        payload,
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
        default=str,
    )


def digest_payload(payload):
    raw = canonical_json(
        payload
    ).encode("utf-8")

    return (
        hashlib.sha256(raw).hexdigest(),
        len(raw),
    )


def quota_remaining(headers):
    # Paid Unlimited has no finite daily remainder; HTTP 429 and shared
    # request-start pacing still enforce actual provider restrictions.
    if os.environ.get("MAGICSCORE_BSD_UNLIMITED", "0") == "1":
        return None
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
            m = re.search(
                r"\d+",
                value,
            )

            if m:
                return int(
                    m.group()
                )

    value = h.get(
        "ratelimit",
        "",
    )

    for pattern in (
        r"remaining\s*=\s*(\d+)",
        r"remaining\s*:\s*(\d+)",
        r"\br\s*=\s*(\d+)",
    ):
        m = re.search(
            pattern,
            value,
            re.I,
        )

        if m:
            return int(
                m.group(1)
            )

    return None


def concrete(value, *, ignore_flags=False):
    if value is None:
        return False

    if isinstance(
        value,
        bool,
    ):
        return False

    if isinstance(
        value,
        (int, float),
    ):
        # Zero is valid football data.
        return True

    if isinstance(
        value,
        str,
    ):
        return bool(
            value.strip()
        )

    if isinstance(
        value,
        list,
    ):
        return any(
            concrete(
                x,
                ignore_flags=(
                    ignore_flags
                ),
            )
            for x in value
        )

    if isinstance(
        value,
        dict,
    ):
        return any(
            concrete(
                v,
                ignore_flags=(
                    ignore_flags
                ),
            )
            for k, v in (
                value.items()
            )
            if not (
                ignore_flags
                and k in {
                    "estimated",
                    "xg_estimated",
                }
            )
        )

    return False


def classify(
    kind,
    payload,
):
    if not isinstance(
        payload,
        dict,
    ):
        return (
            "success"
            if concrete(payload)
            else "empty",
            1 if concrete(payload)
            else 0,
        )

    if kind == "stats":
        stats = payload.get(
            "stats"
        )

        extras = (
            payload.get(
                "shotmap"
            ),
            payload.get(
                "momentum"
            ),
            payload.get(
                "average_positions"
            ),
            payload.get(
                "xg_per_minute"
            ),
        )

        useful = (
            concrete(
                stats,
                ignore_flags=True,
            )
            or any(
                concrete(
                    x,
                    ignore_flags=True,
                )
                for x in extras
            )
        )

        return (
            "success"
            if useful
            else "empty",
            1 if useful else 0,
        )

    if kind == "player_stats":
        rows = (
            payload.get(
                "player_stats"
            )
            or []
        )

        if isinstance(
            rows,
            list,
        ):
            return (
                "success"
                if rows
                else "empty",
                len(rows),
            )

        return (
            "success"
            if concrete(rows)
            else "empty",
            1 if concrete(rows)
            else 0,
        )

    if kind == "lineups":
        lineups = payload.get(
            "lineups"
        )

        if concrete(
            lineups
        ):
            count = 0

            if isinstance(
                lineups,
                dict,
            ):
                for side in (
                    "home",
                    "away",
                ):
                    obj = lineups.get(
                        side
                    )

                    if isinstance(
                        obj,
                        dict,
                    ):
                        for key in (
                            "players",
                            "substitutes",
                        ):
                            rows = obj.get(
                                key
                            )

                            if isinstance(
                                rows,
                                list,
                            ):
                                count += len(
                                    rows
                                )

            return (
                "success",
                count,
            )

        return (
            "empty",
            0,
        )

    if kind == "incidents":
        rows = (
            payload.get(
                "incidents"
            )
            or []
        )

        if isinstance(
            rows,
            list,
        ):
            return (
                "success"
                if rows
                else "empty",
                len(rows),
            )

        return (
            "success"
            if concrete(rows)
            else "empty",
            1 if concrete(rows)
            else 0,
        )

    return (
        "success"
        if concrete(payload)
        else "empty",
        1 if concrete(payload)
        else 0,
    )


class Command(BaseCommand):
    help = (
        "Streaming, resumable global BSD enrichment "
        "for safely resolved settled matches."
    )

    def add_arguments(
        self,
        parser,
    ):
        parser.add_argument(
            "--min-year",
            type=int,
            default=2023,
        )

        parser.add_argument(
            "--max-requests",
            type=int,
            default=7500,
        )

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
            "--limit-matches",
            type=int,
            default=0,
        )

    def handle(
        self,
        *args,
        **options,
    ):
        provider = (
            Provider.objects.get(
                slug="bsd_football"
            )
        )

        client = BSDClient()

        min_year = options[
            "min_year"
        ]

        max_requests = options[
            "max_requests"
        ]

        reserve = options[
            "reserve"
        ]

        sleep_seconds = max(
            0.0,
            options["sleep"],
        )

        limit_matches = options[
            "limit_matches"
        ]

        start_date = datetime(
            min_year,
            1,
            1,
            tzinfo=dt_timezone.utc,
        )

        # ------------------------------------------------------------
        # Existing snapshot checks stay inside PostgreSQL.
        # No giant Python sets.
        # ------------------------------------------------------------

        annotations = {}

        for (
            capability,
            kind,
            endpoint_template,
        ) in SPECS:
            annotations[
                f"have_{kind}"
            ] = Exists(
                ProviderRawSnapshot.objects.filter(
                    provider=provider,
                    capability=capability,
                    external_match_id=OuterRef(
                        "external_match_id"
                    ),
                    semantic_status__in=(
                        DONE_STATUSES
                    ),
                )
            )

        qs = (
            ProviderMatchLink.objects
            .filter(
                provider=provider,
                is_safe=True,
                source_kickoff__gte=(
                    start_date
                ),
                source_kickoff__lt=(
                    timezone.now()
                ),
                source_home_score__isnull=False,
                source_away_score__isnull=False,
            )
            .annotate(
                **annotations
            )
            .filter(
                missing_capability_filter()
            )
            .order_by(
                "-source_kickoff",
                "-id",
            )
        )

        print("=" * 120)
        print(
            "BSD GLOBAL ENRICHMENT v2"
        )
        print("=" * 120)

        print(
            "min-year:",
            min_year,
        )

        print(
            "eligible safe settled with missing capabilities:",
            qs.count(),
        )

        print(
            "max requests:",
            max_requests,
        )

        print(
            "quota reserve:",
            reserve,
        )

        # ------------------------------------------------------------
        # One ProviderFetchRun per capability.
        # ------------------------------------------------------------

        runs = {}

        def get_run(
            capability,
        ):
            if capability in runs:
                return runs[
                    capability
                ]

            obj = (
                ProviderFetchRun.objects.create(
                    provider=provider,
                    capability=capability,
                    scope_key=(
                        COLLECTOR_VERSION
                    ),
                    scope={
                        "mode": (
                            "global_streaming"
                        ),
                        "min_year": (
                            min_year
                        ),
                        "collector": (
                            COLLECTOR_VERSION
                        ),
                    },
                    status="running",
                )
            )

            runs[
                capability
            ] = {
                "obj": obj,
                "request": 0,
                "success": 0,
                "empty": 0,
                "error": 0,
            }

            return runs[
                capability
            ]

        requests = 0
        matches_seen = 0
        matches_touched = 0

        last_remaining = None
        stop_reason = ""

        session = {
            kind: {
                "request": 0,
                "success": 0,
                "empty": 0,
                "error": 0,
                "skipped_existing": 0,
            }
            for _, kind, _
            in SPECS
        }

        consecutive_network_errors = 0

        def finish_runs():
            finished = (
                timezone.now()
            )

            for info in (
                runs.values()
            ):
                obj = info["obj"]

                obj.request_count = (
                    info["request"]
                )

                obj.success_count = (
                    info["success"]
                )

                obj.empty_count = (
                    info["empty"]
                )

                obj.error_count = (
                    info["error"]
                )

                obj.finished_at = (
                    finished
                )

                if (
                    stop_reason
                    and stop_reason
                    not in {
                        "",
                        "complete",
                        "local_match_limit",
                    }
                ):
                    obj.status = (
                        "partial"
                    )

                elif info["error"]:
                    obj.status = (
                        "partial"
                    )

                else:
                    obj.status = (
                        "success"
                    )

                obj.metadata = {
                    **(
                        obj.metadata
                        or {}
                    ),
                    "stop_reason": (
                        stop_reason
                    ),
                    "session_requests": (
                        requests
                    ),
                    "last_quota_remaining": (
                        last_remaining
                    ),
                }

                obj.save()

        try:
            iterator = qs.iterator(
                chunk_size=500
            )

            for link in iterator:
                matches_seen += 1

                if (
                    limit_matches
                    and matches_seen
                    > limit_matches
                ):
                    stop_reason = (
                        "local_match_limit"
                    )
                    break

                touched = False

                for (
                    capability,
                    kind,
                    endpoint_template,
                ) in SPECS:
                    if getattr(
                        link,
                        f"have_{kind}",
                    ):
                        session[
                            kind
                        ][
                            "skipped_existing"
                        ] += 1
                        continue

                    if (
                        requests
                        >= max_requests
                    ):
                        stop_reason = (
                            "local_request_budget"
                        )
                        break

                    eid = str(
                        link.external_match_id
                    )

                    endpoint = (
                        endpoint_template.format(
                            eid=eid
                        )
                    )

                    info = get_run(
                        capability
                    )

                    response = None
                    last_exception = None

                    for attempt in range(
                        1,
                        4,
                    ):
                        if (
                            requests
                            >= max_requests
                        ):
                            stop_reason = (
                                "local_request_budget"
                            )
                            break

                        try:
                            requests += 1
                            info[
                                "request"
                            ] += 1

                            session[
                                kind
                            ][
                                "request"
                            ] += 1

                            response = (
                                client.get(
                                    endpoint
                                )
                            )

                            last_exception = (
                                None
                            )

                            consecutive_network_errors = 0

                            break

                        except (
                            IncompleteRead,
                            URLError,
                            TimeoutError,
                            ConnectionError,
                            OSError,
                        ) as exc:
                            last_exception = (
                                exc
                            )

                            consecutive_network_errors += 1

                            print(
                                f"TRANSIENT "
                                f"{kind} "
                                f"event={eid} "
                                f"attempt="
                                f"{attempt}/3 "
                                f"{type(exc).__name__}: "
                                f"{exc}"
                            )

                            if (
                                attempt < 3
                                and requests
                                < max_requests
                            ):
                                time.sleep(
                                    attempt
                                    * 1.5
                                )

                    if response is None:
                        info[
                            "error"
                        ] += 1

                        session[
                            kind
                        ][
                            "error"
                        ] += 1

                        print(
                            f"ERROR "
                            f"{kind} "
                            f"event={eid} "
                            f"{last_exception!r}"
                        )

                        if (
                            consecutive_network_errors
                            >= 8
                        ):
                            stop_reason = (
                                "network_error_guard"
                            )
                            break

                        continue

                    status = (
                        response.status
                    )

                    payload = (
                        response.payload
                    )

                    headers = (
                        response.headers
                        or {}
                    )

                    remaining = (
                        quota_remaining(
                            headers
                        )
                    )

                    if (
                        remaining
                        is not None
                    ):
                        last_remaining = (
                            remaining
                        )

                    if status == 200:
                        (
                            semantic,
                            item_count,
                        ) = classify(
                            kind,
                            payload,
                        )

                    elif status == 429:
                        semantic = (
                            "rate_limited"
                        )
                        item_count = 0

                    elif status == 403:
                        semantic = (
                            "forbidden"
                        )
                        item_count = 0

                    else:
                        semantic = (
                            "error"
                        )
                        item_count = 0

                    sha256, size = (
                        digest_payload(
                            payload
                        )
                    )

                    snapshot = (
                        ProviderRawSnapshot.objects.create(
                            provider=provider,
                            fetch_run=info[
                                "obj"
                            ],
                            capability=capability,
                            phase="postmatch",
                            endpoint=endpoint,
                            request_key=(
                                f"{kind}:{eid}"
                            ),
                            request_params={
                                "event_id": (
                                    eid
                                ),
                            },
                            external_match_id=(
                                eid
                            ),
                            external_tournament_id=(
                                link.external_tournament_id
                                or ""
                            ),
                            source_event_time=(
                                link.source_kickoff
                            ),
                            http_status=status,
                            semantic_status=(
                                semantic
                            ),
                            payload=payload,
                            payload_size_bytes=(
                                size
                            ),
                            content_sha256=(
                                sha256
                            ),
                            response_headers=(
                                headers
                            ),
                            collector_version=(
                                COLLECTOR_VERSION
                            ),
                            schema_version=(
                                "v2"
                            ),
                            metadata={
                                "canonical_match_id": (
                                    link.match_id
                                ),
                                "global_identity_safe": (
                                    True
                                ),
                            },
                        )
                    )

                    (
                        ProviderSnapshotCapability.objects.create(
                            snapshot=snapshot,
                            capability=capability,
                            semantic_status=(
                                semantic
                            ),
                            item_count=(
                                item_count
                            ),
                            quality_score=(
                                1.0
                                if semantic
                                == "success"
                                else 0.0
                            ),
                            metadata={
                                "collector": (
                                    COLLECTOR_VERSION
                                ),
                                "kind": kind,
                            },
                        )
                    )

                    if semantic == "success":
                        info[
                            "success"
                        ] += 1

                        session[
                            kind
                        ][
                            "success"
                        ] += 1

                    elif semantic == "empty":
                        info[
                            "empty"
                        ] += 1

                        session[
                            kind
                        ][
                            "empty"
                        ] += 1

                    else:
                        info[
                            "error"
                        ] += 1

                        session[
                            kind
                        ][
                            "error"
                        ] += 1

                    touched = True

                    if (
                        requests % 100
                        == 0
                    ):
                        print(
                            f"{requests:5} req | "
                            f"{kind:13} | "
                            f"event={eid:>8} | "
                            f"year="
                            f"{link.source_kickoff.year} | "
                            f"http={status} | "
                            f"semantic="
                            f"{semantic:12} | "
                            f"remaining="
                            f"{last_remaining}"
                        )

                    if status == 429:
                        stop_reason = (
                            "provider_rate_limit"
                        )
                        break

                    if status == 403:
                        stop_reason = (
                            "provider_forbidden"
                        )
                        break

                    if (
                        last_remaining
                        is not None
                        and last_remaining
                        <= reserve
                    ):
                        stop_reason = (
                            "provider_quota_reserve"
                        )
                        break

                    time.sleep(
                        sleep_seconds
                    )

                if touched:
                    matches_touched += 1

                if stop_reason:
                    break

            if not stop_reason:
                stop_reason = "complete"

        finally:
            finish_runs()

        print()
        print("=" * 120)
        print(
            "BSD GLOBAL ENRICHMENT COMPLETE"
        )
        print("=" * 120)

        print(
            "requests:",
            requests,
        )

        print(
            "matches scanned:",
            matches_seen,
        )

        print(
            "matches touched:",
            matches_touched,
        )

        print(
            "stop reason:",
            stop_reason,
        )

        print(
            "last quota remaining:",
            last_remaining,
        )

        print()
        print("SESSION")

        for (
            _,
            kind,
            _,
        ) in SPECS:
            print(
                f"{kind:15}",
                session[kind],
            )
