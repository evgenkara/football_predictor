"""M20B prospective market-timeline research.

Outcome-free by design.

Reads only immutable M20 odds observations:
    M20_T24
    M20_T6
    M20_T1

The first version studies the API-Football 1X2 / Match Winner market.
No match results, ROI, settlements or outcome labels are accessed here.
"""

from __future__ import annotations

from collections.abc import Iterator
from math import isfinite
from statistics import median, pstdev


EXPERIMENT = "odds_microstructure_v2"
SCHEMA_VERSION = 1

ERA_START = "2026-09-21T08:41:57.297004+00:00"

LABELS = (
    "M20_T24",
    "M20_T6",
    "M20_T1",
)

TARGET_HOURS = {
    "M20_T24": 24.0,
    "M20_T6": 6.0,
    "M20_T1": 1.0,
}

OUTCOMES = (
    "HOME",
    "DRAW",
    "AWAY",
)

PAIR_SPECS = (
    ("M20_T24", "M20_T6"),
    ("M20_T6", "M20_T1"),
    ("M20_T24", "M20_T1"),
)


def _float(value):
    try:
        result = float(value)
    except (TypeError, ValueError):
        return None

    if (
        not isfinite(result)
        or result <= 1.0
    ):
        return None

    return result


def _response_items(raw) -> Iterator[dict]:
    """Yield API-Football odds response rows from common persisted shapes."""

    if isinstance(raw, list):
        for item in raw:
            yield from _response_items(item)
        return

    if not isinstance(raw, dict):
        return

    response = raw.get("response")

    if isinstance(response, list):
        for item in response:
            if isinstance(item, dict):
                yield item
        return

    if isinstance(response, dict):
        yield response
        return

    if isinstance(raw.get("bookmakers"), list):
        yield raw
        return

    # Defensive support for persisted paginated wrappers.
    for key in (
        "pages",
        "payloads",
        "data",
    ):
        child = raw.get(key)

        if isinstance(child, (list, dict)):
            yield from _response_items(child)


def extract_1x2_bookmakers(raw_data):
    """Return one complete 1X2 quote per bookmaker.

    Output probabilities are no-vig at bookmaker level.
    """

    bookmakers = {}

    for response in _response_items(raw_data):
        for bookmaker in response.get(
            "bookmakers",
            [],
        ):
            if not isinstance(bookmaker, dict):
                continue

            bookmaker_id = bookmaker.get("id")
            bookmaker_name = str(
                bookmaker.get("name") or ""
            ).strip()

            key = (
                str(bookmaker_id)
                if bookmaker_id is not None
                else bookmaker_name
            )

            if not key:
                continue

            complete = None

            for bet in bookmaker.get(
                "bets",
                [],
            ):
                if not isinstance(bet, dict):
                    continue

                bet_id = bet.get("id")
                bet_name = str(
                    bet.get("name") or ""
                ).strip().lower()

                if (
                    str(bet_id) != "1"
                    and bet_name
                    not in {
                        "match winner",
                        "match winner 1x2",
                        "1x2",
                    }
                ):
                    continue

                odds = {}

                for value in bet.get(
                    "values",
                    [],
                ):
                    if not isinstance(value, dict):
                        continue

                    name = str(
                        value.get("value") or ""
                    ).strip().lower()

                    outcome = {
                        "home": "HOME",
                        "draw": "DRAW",
                        "away": "AWAY",
                    }.get(name)

                    if outcome is None:
                        continue

                    odd = _float(
                        value.get("odd")
                    )

                    if odd is not None:
                        odds[outcome] = odd

                if set(odds) != set(OUTCOMES):
                    continue

                implied = {
                    outcome:
                        1.0 / odds[outcome]
                    for outcome in OUTCOMES
                }

                total = sum(
                    implied.values()
                )

                if total <= 0:
                    continue

                probabilities = {
                    outcome:
                        implied[outcome] / total
                    for outcome in OUTCOMES
                }

                complete = {
                    "bookmaker_id":
                        bookmaker_id,
                    "bookmaker_name":
                        bookmaker_name,
                    "odds":
                        odds,
                    "no_vig":
                        probabilities,
                    "overround":
                        total - 1.0,
                }

                break

            if complete is not None:
                bookmakers[key] = complete

    return list(
        bookmakers.values()
    )


def build_1x2_consensus(raw_data):
    """Build coherent median no-vig consensus across bookmakers."""

    rows = extract_1x2_bookmakers(
        raw_data
    )

    if not rows:
        return None

    median_probabilities = {
        outcome: median(
            row["no_vig"][outcome]
            for row in rows
        )
        for outcome in OUTCOMES
    }

    # Component medians do not necessarily sum exactly to one.
    total = sum(
        median_probabilities.values()
    )

    consensus = {
        outcome:
            median_probabilities[outcome]
            / total
        for outcome in OUTCOMES
    }

    median_odds = {
        outcome: median(
            row["odds"][outcome]
            for row in rows
        )
        for outcome in OUTCOMES
    }

    outcome_dispersion_pp = {
        outcome:
            (
                100.0
                * pstdev(
                    row["no_vig"][outcome]
                    for row in rows
                )
                if len(rows) > 1
                else 0.0
            )
        for outcome in OUTCOMES
    }

    favorite = max(
        OUTCOMES,
        key=lambda outcome:
            consensus[outcome],
    )

    return {
        "bookmaker_count":
            len(rows),

        "median_odds":
            median_odds,

        "probability":
            consensus,

        "median_overround":
            median(
                row["overround"]
                for row in rows
            ),

        "dispersion_pp":
            sum(
                outcome_dispersion_pp.values()
            ) / len(OUTCOMES),

        "outcome_dispersion_pp":
            outcome_dispersion_pp,

        "favorite":
            favorite,
    }


def build_snapshot_row(snapshot):
    """Normalize one immutable M20 capture without accessing results."""

    label = snapshot["snapshot_label"]

    if label not in TARGET_HOURS:
        raise ValueError(
            f"Unexpected M20 label: {label}"
        )

    kickoff = snapshot["kickoff"]
    captured_at = snapshot["captured_at"]

    hours_to_kickoff = (
        kickoff - captured_at
    ).total_seconds() / 3600.0

    timing_error_minutes = (
        hours_to_kickoff
        - TARGET_HOURS[label]
    ) * 60.0

    market = None

    if snapshot["available"]:
        market = build_1x2_consensus(
            snapshot["raw_data"]
        )

    return {
        "snapshot_id":
            snapshot["id"],

        "match_id":
            snapshot["match_id"],

        "fixture_id":
            snapshot["fixture_id"],

        "snapshot_label":
            label,

        "kickoff":
            kickoff.isoformat(),

        "captured_at":
            captured_at.isoformat(),

        "source_updated_at":
            (
                snapshot["source_updated_at"]
                .isoformat()
                if snapshot[
                    "source_updated_at"
                ]
                else None
            ),

        "available":
            bool(snapshot["available"]),

        "hours_to_kickoff":
            hours_to_kickoff,

        "timing_error_minutes":
            timing_error_minutes,

        "abs_timing_error_minutes":
            abs(timing_error_minutes),

        "market_complete":
            market is not None,

        "market":
            market,
    }


def build_movement_row(
    early,
    late,
):
    """Compare two complete market observations for the same match."""

    if (
        not early.get("market_complete")
        or not late.get("market_complete")
    ):
        return None

    if early["match_id"] != late["match_id"]:
        raise ValueError(
            "Movement rows must share match_id"
        )

    p0 = early["market"][
        "probability"
    ]
    p1 = late["market"][
        "probability"
    ]

    delta_pp = {
        outcome:
            100.0
            * (
                p1[outcome]
                - p0[outcome]
            )
        for outcome in OUTCOMES
    }

    # Total-variation distance expressed in percentage points.
    movement_pp = (
        50.0
        * sum(
            abs(
                p1[outcome]
                - p0[outcome]
            )
            for outcome in OUTCOMES
        )
    )

    return {
        "match_id":
            early["match_id"],

        "fixture_id":
            early["fixture_id"],

        "early_label":
            early["snapshot_label"],

        "late_label":
            late["snapshot_label"],

        "early_captured_at":
            early["captured_at"],

        "late_captured_at":
            late["captured_at"],

        "early_bookmakers":
            early["market"][
                "bookmaker_count"
            ],

        "late_bookmakers":
            late["market"][
                "bookmaker_count"
            ],

        "early_overround":
            early["market"][
                "median_overround"
            ],

        "late_overround":
            late["market"][
                "median_overround"
            ],

        "early_dispersion_pp":
            early["market"][
                "dispersion_pp"
            ],

        "late_dispersion_pp":
            late["market"][
                "dispersion_pp"
            ],

        "early_favorite":
            early["market"][
                "favorite"
            ],

        "late_favorite":
            late["market"][
                "favorite"
            ],

        "favorite_flip":
            (
                early["market"]["favorite"]
                != late["market"]["favorite"]
            ),

        "delta_probability_pp":
            delta_pp,

        "movement_pp":
            movement_pp,
    }
