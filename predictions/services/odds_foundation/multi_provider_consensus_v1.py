from __future__ import annotations

from collections import defaultdict
from datetime import timedelta
from statistics import median, pstdev

from .domain import Cutoff
from .snapshots import (
    CUTOFF_SECONDS,
    DEFAULT_CUTOFF_POLICY,
)


EXPERIMENT = "multi_provider_consensus_v1"
SCHEMA_VERSION = 1

PROVIDERS = (
    "api_football",
    "beton_altenar",
    "oddspapi",
)

CUTOFFS = tuple(
    cutoff.value
    for cutoff in Cutoff
)

MARKETS = {
    "RESULT_1X2": (
        "HOME",
        "DRAW",
        "AWAY",
    ),
    "TOTALS": (
        "OVER",
        "UNDER",
    ),
    "BTTS": (
        "YES",
        "NO",
    ),
}


def _complete_bookmakers(rows, selections):
    """
    Build coherent bookmaker states.

    A bookmaker contributes only when every required selection for the
    market is present. Probabilities are de-vigged at bookmaker level.
    """
    by_bookmaker = defaultdict(dict)

    for row in rows:
        selection = str(row["selection"])

        if selection not in selections:
            continue

        try:
            odd = float(row["decimal_odds"])
        except (TypeError, ValueError):
            continue

        if odd <= 1.0:
            continue

        bookmaker = str(
            row["bookmaker"] or ""
        )

        by_bookmaker[bookmaker][selection] = odd

    result = []

    for bookmaker, prices in by_bookmaker.items():
        if set(prices) != set(selections):
            continue

        implied = {
            side: 1.0 / prices[side]
            for side in selections
        }

        overround_sum = sum(implied.values())

        if overround_sum <= 0:
            continue

        no_vig = {
            side:
                implied[side] / overround_sum
            for side in selections
        }

        result.append({
            "bookmaker": bookmaker,
            "odds": prices,
            "probability": no_vig,
            "overround": overround_sum - 1.0,
        })

    return result


def build_provider_market_state(
    *,
    provider,
    source_snapshot_key,
    captured_at,
    rows,
    market,
):
    selections = MARKETS[market]

    books = _complete_bookmakers(
        rows,
        selections,
    )

    if not books:
        return None

    raw_probabilities = {
        side: median(
            book["probability"][side]
            for book in books
        )
        for side in selections
    }

    total = sum(
        raw_probabilities.values()
    )

    if total <= 0:
        return None

    probabilities = {
        side:
            raw_probabilities[side] / total
        for side in selections
    }

    median_odds = {
        side: median(
            book["odds"][side]
            for book in books
        )
        for side in selections
    }

    best_odds = {
        side: max(
            book["odds"][side]
            for book in books
        )
        for side in selections
    }

    outcome_dispersion_pp = {
        side: (
            100.0
            * pstdev(
                book["probability"][side]
                for book in books
            )
            if len(books) > 1
            else 0.0
        )
        for side in selections
    }

    return {
        "provider": provider,
        "source_snapshot_key":
            source_snapshot_key,
        "captured_at": captured_at,
        "bookmaker_count": len(books),
        "probability": probabilities,
        "median_odds": median_odds,
        "best_odds": best_odds,
        "median_overround": median(
            book["overround"]
            for book in books
        ),
        "within_provider_dispersion_pp":
            sum(
                outcome_dispersion_pp.values()
            )
            / len(outcome_dispersion_pp),
        "outcome_dispersion_pp":
            outcome_dispersion_pp,
    }


def _select_state(
    states,
    *,
    cutoff,
    target_at,
    kickoff,
):
    """
    Resolve one provider state using exactly the Foundation v1 cutoff policy.

    Rules:
      * strictly pre-match only;
      * never look forward past the requested cutoff;
      * choose the latest eligible complete state;
      * reject it when it exceeds configured good tolerance.

    STALE evidence remains in the canonical ledger, but is not treated as a
    valid consensus observation for the requested horizon.
    """
    cutoff = Cutoff(cutoff)

    eligible = [
        row
        for row in states
        if row["captured_at"] < kickoff
        and (
            cutoff is Cutoff.CLOSE
            or row["captured_at"] <= target_at
        )
    ]

    if not eligible:
        return None

    selected = max(
        eligible,
        key=lambda row: (
            row["captured_at"],
            row["source_snapshot_key"],
        ),
    )

    age_seconds = (
        target_at
        - selected["captured_at"]
    ).total_seconds()

    tolerance_seconds = (
        DEFAULT_CUTOFF_POLICY
        .good_tolerance_seconds[cutoff]
    )

    if (
        age_seconds < 0
        or age_seconds > tolerance_seconds
    ):
        return None

    return selected


def _cross_provider_consensus(
    states,
    selections,
):
    if not states:
        return None

    component_medians = {
        side: median(
            state["probability"][side]
            for state in states
        )
        for side in selections
    }

    total = sum(
        component_medians.values()
    )

    if total <= 0:
        return None

    probability = {
        side:
            component_medians[side] / total
        for side in selections
    }

    fair_odds = {
        side:
            1.0 / probability[side]
        for side in selections
    }

    provider_dispersion_pp = {
        side: (
            100.0
            * pstdev(
                state["probability"][side]
                for state in states
            )
            if len(states) > 1
            else None
        )
        for side in selections
    }

    provider_range_pp = {
        side: (
            100.0
            * (
                max(
                    state["probability"][side]
                    for state in states
                )
                -
                min(
                    state["probability"][side]
                    for state in states
                )
            )
            if len(states) > 1
            else None
        )
        for side in selections
    }

    median_provider_odds = {
        side: median(
            state["median_odds"][side]
            for state in states
        )
        for side in selections
    }

    best_available_odds = {
        side: max(
            state["best_odds"][side]
            for state in states
        )
        for side in selections
    }

    favorite = max(
        selections,
        key=lambda side:
            probability[side],
    )

    return {
        "probability": probability,
        "fair_odds": fair_odds,
        "median_provider_odds":
            median_provider_odds,
        "best_available_odds":
            best_available_odds,
        "provider_dispersion_pp":
            provider_dispersion_pp,
        "provider_range_pp":
            provider_range_pp,
        "mean_provider_dispersion_pp": (
            sum(
                value
                for value
                in provider_dispersion_pp.values()
                if value is not None
            )
            / len(provider_dispersion_pp)
            if len(states) > 1
            else None
        ),
        "mean_provider_range_pp": (
            sum(
                value
                for value
                in provider_range_pp.values()
                if value is not None
            )
            / len(provider_range_pp)
            if len(states) > 1
            else None
        ),
        "favorite": favorite,
    }


def build_match_consensus_rows(
    *,
    match_id,
    kickoff,
    source_rows,
):
    """
    source_rows = canonical ledger rows for one match.
    """

    snapshot_groups = defaultdict(list)

    for row in source_rows:
        key = (
            str(row["provider"]),
            str(
                row["source_snapshot_key"]
                or ""
            ),
            row["captured_at"],
            str(row["market_family"]),
        )

        snapshot_groups[key].append(row)

    states = defaultdict(
        lambda: defaultdict(list)
    )

    for (
        provider,
        source_snapshot_key,
        captured_at,
        market,
    ), rows in snapshot_groups.items():

        if market not in MARKETS:
            continue

        state = build_provider_market_state(
            provider=provider,
            source_snapshot_key=
                source_snapshot_key,
            captured_at=captured_at,
            rows=rows,
            market=market,
        )

        if state is not None:
            states[market][provider].append(
                state
            )

    output = []

    previous_by_market = {}

    for cutoff in CUTOFFS:
        cutoff_enum = Cutoff(cutoff)

        target_at = (
            kickoff
            - timedelta(
                seconds=CUTOFF_SECONDS[
                    cutoff_enum
                ]
            )
        )

        for market, selections in MARKETS.items():
            selected = {}

            for provider in PROVIDERS:
                state = _select_state(
                    states[market][provider],
                    cutoff=cutoff_enum,
                    target_at=target_at,
                    kickoff=kickoff,
                )

                if state is not None:
                    selected[provider] = state

            if not selected:
                continue

            provider_states = list(
                selected.values()
            )

            consensus = (
                _cross_provider_consensus(
                    provider_states,
                    selections,
                )
            )

            if consensus is None:
                continue

            provider_details = {}

            for provider, state in (
                selected.items()
            ):
                provider_details[provider] = {
                    "source_snapshot_key":
                        state[
                            "source_snapshot_key"
                        ],
                    "captured_at":
                        state[
                            "captured_at"
                        ].isoformat(),
                    "age_from_cutoff_minutes":
                        (
                            target_at
                            - state["captured_at"]
                        ).total_seconds()
                        / 60.0,
                    "bookmaker_count":
                        state[
                            "bookmaker_count"
                        ],
                    "probability":
                        state["probability"],
                    "median_odds":
                        state["median_odds"],
                    "best_odds":
                        state["best_odds"],
                    "median_overround":
                        state[
                            "median_overround"
                        ],
                    "within_provider_dispersion_pp":
                        state[
                            "within_provider_dispersion_pp"
                        ],
                }

            providers = tuple(
                provider
                for provider in PROVIDERS
                if provider in selected
            )

            row = {
                "schema_version":
                    SCHEMA_VERSION,
                "experiment":
                    EXPERIMENT,
                "match_id":
                    match_id,
                "kickoff":
                    kickoff.isoformat(),
                "cutoff":
                    cutoff,
                "target_at":
                    target_at.isoformat(),
                "market":
                    market,
                "provider_count":
                    len(providers),
                "providers":
                    list(providers),
                "source_set":
                    "+".join(providers),
                "provider_details":
                    provider_details,
                "consensus_probability":
                    consensus[
                        "probability"
                    ],
                "consensus_fair_odds":
                    consensus[
                        "fair_odds"
                    ],
                "median_provider_odds":
                    consensus[
                        "median_provider_odds"
                    ],
                "best_available_odds":
                    consensus[
                        "best_available_odds"
                    ],
                "provider_dispersion_pp":
                    consensus[
                        "provider_dispersion_pp"
                    ],
                "provider_range_pp":
                    consensus[
                        "provider_range_pp"
                    ],
                "mean_provider_dispersion_pp":
                    consensus[
                        "mean_provider_dispersion_pp"
                    ],
                "mean_provider_range_pp":
                    consensus[
                        "mean_provider_range_pp"
                    ],
                "favorite":
                    consensus["favorite"],
                "movement_from_previous_pp":
                    None,
                "movement_l1_pp":
                    None,
                "source_set_changed_from_previous":
                    None,
                "favorite_changed":
                    None,
            }

            previous = (
                previous_by_market.get(
                    market
                )
            )

            if previous is not None:
                source_set_stable = (
                    row["source_set"]
                    == previous["source_set"]
                )

                row[
                    "source_set_changed_from_previous"
                ] = not source_set_stable

                movement = {
                    side:
                        100.0
                        * (
                            row[
                                "consensus_probability"
                            ][side]
                            -
                            previous[
                                "consensus_probability"
                            ][side]
                        )
                    for side in selections
                }

                # Raw movement is retained for audit, but the scalar feature is
                # exposed only when the provider composition is unchanged.
                row[
                    "movement_from_previous_pp"
                ] = movement

                if source_set_stable:
                    row["movement_l1_pp"] = sum(
                        abs(value)
                        for value in movement.values()
                    )

                    row["favorite_changed"] = (
                        row["favorite"]
                        != previous["favorite"]
                    )

                for provider in providers:
                    if (
                        provider
                        not in previous[
                            "provider_details"
                        ]
                    ):
                        continue

                    current_p = (
                        row[
                            "provider_details"
                        ][provider][
                            "probability"
                        ]
                    )

                    previous_p = (
                        previous[
                            "provider_details"
                        ][provider][
                            "probability"
                        ]
                    )

                    row[
                        "provider_details"
                    ][provider][
                        "movement_from_previous_pp"
                    ] = {
                        side:
                            100.0
                            * (
                                current_p[side]
                                - previous_p[side]
                            )
                        for side in selections
                    }

            previous_by_market[
                market
            ] = row

            output.append(row)

    return output
