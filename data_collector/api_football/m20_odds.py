"""M20 immutable multi-horizon API-Football odds capture.

Research-only prospective layer.

Important:
- legacy T24 collector is not modified;
- every (match, horizon) is attempted at most once;
- an empty API response is still retained as an immutable observation;
- no result information is used;
- existing API-Football quota transport/pagination is reused.
"""

from __future__ import annotations

from collections import Counter
from datetime import timedelta

from django.db import transaction
from django.utils import timezone
from django.utils.dateparse import parse_datetime

from football.models import ExternalMatchId

from predictions.models import (
    ApiFootballOddsCollectionState,
    ApiFootballOddsSnapshot,
)

from data_collector.api_football.prospective import (
    PROVIDER,
    ProspectiveContextCollector,
    count_odds,
    parse_source_updated_at,
)

from data_collector.api_football.quota import (
    QuotaPaused,
)



from data_collector.api_football.m20_horizons import (
    HORIZONS,
    HORIZON_LABELS,
    MIN_HOURS,
    MAX_HOURS,
    actual_hours_to_kickoff,
    horizon_for_hours,
)


def _legacy_state_map(
    match_ids,
):
    return {
        state.match_id: state
        for state in (
            ApiFootballOddsCollectionState.objects
            .filter(
                match_id__in=match_ids
            )
        )
    }


def due_candidates(
    *,
    now=None,
):
    """Return due M20 horizon candidates without any provider calls."""

    now = now or timezone.now()

    links = list(
        ExternalMatchId.objects
        .filter(
            provider=PROVIDER,
            match__start_timestamp__gt=now,
            match__start_timestamp__gte=(
                now
                + timedelta(
                    hours=MIN_HOURS
                )
            ),
            match__start_timestamp__lte=(
                now
                + timedelta(
                    hours=MAX_HOURS
                )
            ),
        )
        .select_related(
            "match",
            "match__season",
        )
        .order_by(
            "match__start_timestamp",
            "pk",
        )
    )

    if not links:
        return [], Counter()

    match_ids = {
        link.match_id
        for link in links
    }

    existing = set(
        ApiFootballOddsSnapshot.objects
        .filter(
            match_id__in=match_ids,
            snapshot_label__in=(
                HORIZON_LABELS
            ),
        )
        .values_list(
            "match_id",
            "snapshot_label",
        )
    )

    legacy_states = (
        _legacy_state_map(
            match_ids
        )
    )

    # Provenance must remain one API-Football fixture
    # identity per canonical match.
    identity_counts = Counter(
        ExternalMatchId.objects
        .filter(
            provider=PROVIDER,
            match_id__in=match_ids,
        )
        .values_list(
            "match_id",
            flat=True,
        )
    )

    reasons = Counter()
    candidates = []

    for link in links:
        hours = (
            link.match.start_timestamp
            - now
        ).total_seconds() / 3600.0

        horizon = horizon_for_hours(
            hours
        )

        if horizon is None:
            continue

        key = (
            link.match_id,
            horizon.label,
        )

        if key in existing:
            reasons[
                "already_captured"
            ] += 1
            continue

        if (
            identity_counts[
                link.match_id
            ]
            != 1
        ):
            reasons[
                "ambiguous_provenance"
            ] += 1
            continue

        legacy_state = (
            legacy_states.get(
                link.match_id
            )
        )

        if (
            legacy_state is not None
            and legacy_state.quarantined_at
            is not None
        ):
            reasons[
                "legacy_quarantined"
            ] += 1
            continue

        # Reuse audited provider coverage information.
        # False means API-Football explicitly declares
        # no odds coverage for the season.
        if (
            legacy_state is not None
            and legacy_state.coverage_supported
            is False
        ):
            reasons[
                "coverage_unsupported"
            ] += 1
            continue

        candidates.append(
            {
                "link": link,
                "match_id": (
                    link.match_id
                ),
                "fixture_id": str(
                    link.external_id
                ),
                "kickoff": (
                    link.match
                    .start_timestamp
                ),
                "hours_to_kickoff": (
                    hours
                ),
                "horizon": horizon,
            }
        )

    candidates.sort(
        key=lambda item: (
            item[
                "horizon"
            ].priority,
            item["kickoff"],
            item["match_id"],
            item["fixture_id"],
        )
    )

    return candidates, reasons


def _validate_provider_rows(
    *,
    rows,
    fixture_id,
    kickoff,
):
    for row in rows:
        fixture = (
            row.get(
                "fixture"
            )
            or {}
        )

        observed_id = (
            fixture.get(
                "id"
            )
        )

        if (
            observed_id is not None
            and str(
                observed_id
            )
            != fixture_id
        ):
            raise ValueError(
                "M20 odds fixture identity "
                "mismatch: "
                f"expected={fixture_id} "
                f"observed={observed_id}"
            )

        observed_date = (
            fixture.get(
                "date"
            )
        )

        if observed_date:
            parsed = (
                parse_datetime(
                    observed_date
                )
                if isinstance(
                    observed_date,
                    str,
                )
                else observed_date
            )

            if (
                parsed is None
                or parsed != kickoff
            ):
                raise ValueError(
                    "M20 odds kickoff "
                    "mismatch: "
                    f"expected="
                    f"{kickoff.isoformat()} "
                    f"observed="
                    f"{observed_date}"
                )


def _save_capture(
    *,
    candidate,
    raw_data,
    rows,
    captured_at,
):
    link = candidate[
        "link"
    ]

    horizon = candidate[
        "horizon"
    ]

    kickoff = candidate[
        "kickoff"
    ]

    hours = (
        actual_hours_to_kickoff(
            kickoff,
            captured_at,
        )
    )

    if not (
        horizon.min_hours
        <= hours
        <= horizon.max_hours
    ):
        return None, (
            "outside_window_after_fetch"
        )

    if captured_at >= kickoff:
        return None, (
            "kickoff_reached"
        )

    _validate_provider_rows(
        rows=rows,
        fixture_id=candidate[
            "fixture_id"
        ],
        kickoff=kickoff,
    )

    bookmaker_count, bet_count = (
        count_odds(
            rows
        )
    )

    with transaction.atomic():
        # Race/idempotency guard.
        existing = (
            ApiFootballOddsSnapshot.objects
            .select_for_update()
            .filter(
                match_id=(
                    candidate[
                        "match_id"
                    ]
                ),
                snapshot_label=(
                    horizon.label
                ),
            )
            .first()
        )

        if existing is not None:
            return (
                existing,
                "race_existing",
            )

        # Re-read canonical provenance after HTTP.
        current = (
            ExternalMatchId.objects
            .select_related(
                "match"
            )
            .get(
                pk=link.pk
            )
        )

        if (
            current.provider
            != PROVIDER
            or current.match_id
            != candidate[
                "match_id"
            ]
            or str(
                current.external_id
            )
            != candidate[
                "fixture_id"
            ]
            or current.match
            .start_timestamp
            != kickoff
            or (
                ExternalMatchId.objects
                .filter(
                    provider=PROVIDER,
                    match_id=(
                        candidate[
                            "match_id"
                        ]
                    ),
                )
                .count()
                != 1
            )
        ):
            raise ValueError(
                "M20 canonical provenance "
                "changed during request"
            )

        snapshot = (
            ApiFootballOddsSnapshot.objects
            .create(
                match_id=(
                    candidate[
                        "match_id"
                    ]
                ),
                fixture_id=(
                    candidate[
                        "fixture_id"
                    ]
                ),
                snapshot_label=(
                    horizon.label
                ),
                kickoff=kickoff,
                captured_at=(
                    captured_at
                ),
                hours_to_kickoff=(
                    hours
                ),
                available=bool(
                    rows
                ),
                source_updated_at=(
                    parse_source_updated_at(
                        rows
                    )
                ),
                bookmaker_count=(
                    bookmaker_count
                ),
                bet_count=(
                    bet_count
                ),
                raw_data=raw_data,
            )
        )

    return snapshot, "created"



class M20RequestBudgetExhausted(Exception):
    """Local hard cap reached before another provider request."""



def collect_due_captures(
    *,
    max_requests=100,
    request_interval=0.35,
    daily_reserve=500,
    now=None,
    dry_run=False,
    logger=None,
):
    """Capture currently due M20 horizons.

    No retry is performed for an empty horizon observation.
    The empty snapshot itself is the immutable observation.
    """

    log = logger or (
        lambda _message: None
    )

    now = now or timezone.now()

    candidates, pre_reasons = (
        due_candidates(
            now=now
        )
    )

    result = {
        "selected_at": (
            now.isoformat()
        ),
        "candidates": len(
            candidates
        ),
        "captured": 0,
        "available": 0,
        "empty": 0,
        "failed": 0,
        "api_requests": 0,
        "stop_reason": (
            "dry_run"
            if dry_run
            else "completed"
        ),
        "pre_reasons": dict(
            sorted(
                pre_reasons.items()
            )
        ),
        "capture_reasons": {},
        "by_horizon": {
            horizon.label: {
                "due": 0,
                "captured": 0,
                "available": 0,
                "empty": 0,
            }
            for horizon
            in HORIZONS
        },
    }

    for candidate in candidates:
        result[
            "by_horizon"
        ][
            candidate[
                "horizon"
            ].label
        ][
            "due"
        ] += 1

    if dry_run:
        return result

    transport = (
        ProspectiveContextCollector(
            kind="odds",
            hours_min=MIN_HOURS,
            hours_max=MAX_HOURS,
            max_requests=max_requests,
            request_interval=(
                request_interval
            ),
            daily_reserve=(
                daily_reserve
            ),
            logger=log,
        )
    )

    # M20 reuses the lower-level paginated transport instead of the
    # collector's full run lifecycle, so keep an explicit logical
    # provider-request counter here.  Every odds page goes through
    # transport._request().
    request_count = 0
    original_request = transport._request

    def counted_request(*args, **kwargs):
        nonlocal request_count

        if request_count >= max_requests:
            raise M20RequestBudgetExhausted()

        # Count the logical provider attempt conservatively before
        # dispatch.  The shared ApiFootballClient still enforces the
        # persistent daily quota/reserve independently.
        request_count += 1

        return original_request(
            *args,
            **kwargs,
        )

    transport._request = counted_request

    reasons = Counter()

    try:
        for candidate in candidates:
            if request_count >= max_requests:
                result[
                    "stop_reason"
                ] = "max_requests"
                break

            # ProspectiveContextCollector's request guard requires
            # the currently active fixture kickoff.  Its normal
            # _collect_fixture() method establishes this invariant
            # before calling _request_all_odds_pages().  M20 reuses
            # the lower-level paginated transport directly, so it
            # must preserve the same contract explicitly.
            transport._active_kickoff = candidate[
                "kickoff"
            ]

            try:
                raw_data, rows = (
                    transport
                    ._request_all_odds_pages(
                        candidate[
                            "fixture_id"
                        ]
                    )
                )

            except M20RequestBudgetExhausted:
                result[
                    "stop_reason"
                ] = "max_requests"
                break

            except QuotaPaused:
                result[
                    "stop_reason"
                ] = "quota_paused"
                break

            finally:
                transport._active_kickoff = None

            captured_at = (
                timezone.now()
            )

            try:
                snapshot, reason = (
                    _save_capture(
                        candidate=(
                            candidate
                        ),
                        raw_data=(
                            raw_data
                        ),
                        rows=rows,
                        captured_at=(
                            captured_at
                        ),
                    )
                )

            except Exception:
                result[
                    "failed"
                ] += 1

                reasons[
                    "validation_error"
                ] += 1

                raise

            reasons[
                reason
            ] += 1

            if reason != "created":
                continue

            result[
                "captured"
            ] += 1

            label = (
                candidate[
                    "horizon"
                ].label
            )

            result[
                "by_horizon"
            ][label][
                "captured"
            ] += 1

            if snapshot.available:
                result[
                    "available"
                ] += 1

                result[
                    "by_horizon"
                ][label][
                    "available"
                ] += 1

            else:
                result[
                    "empty"
                ] += 1

                result[
                    "by_horizon"
                ][label][
                    "empty"
                ] += 1

    finally:
        result[
            "api_requests"
        ] = request_count

        transport.client.close()

    result[
        "capture_reasons"
    ] = dict(
        sorted(
            reasons.items()
        )
    )

    return result
