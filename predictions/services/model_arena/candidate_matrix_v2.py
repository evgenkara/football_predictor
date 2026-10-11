from __future__ import annotations

import gzip
import json
import math
from collections import Counter, defaultdict
from datetime import datetime
from decimal import Decimal
from pathlib import Path
from statistics import median, pstdev

from predictions.services.odds_foundation.multi_provider_consensus_v1 import (
    CUTOFF_SECONDS,
    DEFAULT_CUTOFF_POLICY,
    MARKETS,
    build_provider_market_state,
)


EXPERIMENT = "candidate_matrix_v2"
SCHEMA_VERSION = 2

ROOT = Path(
    "artifacts/model_arena/"
    "candidate_matrix_v2"
)

FEATURE_PATH = ROOT / "features.jsonl.gz"
TARGET_PATH = ROOT / "targets.jsonl.gz"

REPORT_JSON = ROOT / "report.json"
REPORT_TXT = ROOT / "report.txt"
SCHEMA_PATH = ROOT / "schema.json"


X1_SOURCE = Path(
    "artifacts/model_lab/"
    "m10_v2_market_first/"
    "api_football_t24_m10v2_experts_causal6h.jsonl"
)

M16D_SOURCE = Path(
    "artifacts/model_arena/"
    "goal_distribution_m16d_shadow_v1/"
    "prospective_candidates.jsonl"
)

M13_SOURCE = Path(
    "artifacts/model_arena/"
    "btts_m13_v1/"
    "prospective_candidates.jsonl"
)


PROVIDERS = (
    "api_football",
    "beton_altenar",
    "oddspapi",
)


FINAL_STATUSES = {
    "ft",
    "finished",
    "match finished",
    "full time",
    "completed",
    "ended",
    "after extra time",
    "aet",
    "after penalties",
    "penalties",
    "ap",
}


VOID_STATUSES = {
    "cancelled",
    "canceled",
    "postponed",
    "abandoned",
    "suspended",
    "interrupted",
}


# ============================================================
# BASIC IO
# ============================================================


def parse_dt(value):
    if value is None:
        return None

    return datetime.fromisoformat(
        str(value).replace(
            "Z",
            "+00:00",
        )
    )


def read_jsonl(
    path: Path,
) -> list[dict]:
    if not path.exists():
        raise FileNotFoundError(
            path
        )

    opener = (
        gzip.open
        if path.suffix == ".gz"
        else open
    )

    with opener(
        path,
        "rt",
        encoding="utf-8",
    ) as fh:
        return [
            json.loads(line)
            for line in fh
            if line.strip()
        ]


def write_jsonl_gz(
    path: Path,
    rows: list[dict],
):
    tmp = Path(
        str(path) + ".tmp"
    )

    with gzip.open(
        tmp,
        "wt",
        encoding="utf-8",
    ) as fh:
        for row in rows:
            fh.write(
                json.dumps(
                    row,
                    ensure_ascii=False,
                    sort_keys=True,
                    separators=(
                        ",",
                        ":",
                    ),
                )
                + "\n"
            )

    tmp.replace(path)


def _normalized(
    values: dict,
) -> dict:
    clean = {
        str(k):
            float(v)
        for k, v in values.items()
    }

    total = sum(
        clean.values()
    )

    if (
        not math.isfinite(total)
        or total <= 0.0
    ):
        raise RuntimeError(
            f"Invalid probability vector: "
            f"{values}"
        )

    return {
        key:
            value / total
        for key, value
        in clean.items()
    }


def _latest_valid(
    rows,
    *,
    state_asof_fn,
):
    valid = []

    for row in rows:
        kickoff = parse_dt(
            row.get(
                "kickoff"
            )
        )

        state_asof = (
            state_asof_fn(
                row
            )
        )

        if (
            kickoff is None
            or state_asof is None
            or state_asof >= kickoff
        ):
            continue

        valid.append(
            (
                state_asof,
                row,
            )
        )

    if not valid:
        return None

    return max(
        valid,
        key=lambda item:
            item[0],
    )[1]


# ============================================================
# MODEL STATE — 1X2
# ============================================================


def _x1_state_asof(
    row,
):
    return parse_dt(
        row.get(
            "replay_as_of"
        )
        or row.get(
            "captured_at"
        )
    )


def build_x1_index(
    rows,
):
    grouped = defaultdict(list)

    for row in rows:
        grouped[
            int(
                row["match_id"]
            )
        ].append(row)

    result = {}

    for match_id, group in (
        grouped.items()
    ):
        row = _latest_valid(
            group,
            state_asof_fn=
                _x1_state_asof,
        )

        if row is None:
            continue

        state_asof = (
            _x1_state_asof(
                row
            )
        )

        probability = _normalized(
            {
                "H":
                    row[
                        "v091_p_home"
                    ],
                "D":
                    row[
                        "v091_p_draw"
                    ],
                "A":
                    row[
                        "v091_p_away"
                    ],
            }
        )

        result[match_id] = {
            "source":
                "V091_REPLAY",

            "state_asof":
                state_asof,

            "kickoff":
                parse_dt(
                    row[
                        "kickoff"
                    ]
                ),

            "captured_at":
                parse_dt(
                    row.get(
                        "captured_at"
                    )
                ),

            "snapshot_id":
                row.get(
                    "snapshot_id"
                ),

            "probability":
                probability,

            "selection":
                row.get(
                    "v091_predicted_outcome"
                ),

            "confidence":
                float(
                    row[
                        "v091_confidence"
                    ]
                ),

            "high_confidence":
                bool(
                    row[
                        "v091_high_confidence"
                    ]
                ),

            "rich_eligible":
                bool(
                    row.get(
                        "m10v2_rich_eligible",
                        False,
                    )
                ),

            "history_n":
                row.get(
                    "m10v2_history_n"
                ),

            "result_embargo_hours":
                row.get(
                    "m10v2_result_embargo_hours"
                ),

            "source_age_hours":
                row.get(
                    "source_age_hours"
                ),
        }

    return result


# ============================================================
# MODEL STATE — M16D / OU2.5
# ============================================================


def _model_output_asof(
    row,
):
    values = [
        parse_dt(
            row.get(
                "captured_at"
            )
        ),
        parse_dt(
            row.get(
                "scoring_time"
            )
        ),
        parse_dt(
            row.get(
                "candidate_created_at"
            )
        ),
    ]

    values = [
        value
        for value in values
        if value is not None
    ]

    return (
        max(values)
        if values
        else None
    )


def build_m16d_index(
    rows,
):
    grouped = defaultdict(list)

    for row in rows:
        grouped[
            int(
                row["match_id"]
            )
        ].append(row)

    result = {}

    for match_id, group in (
        grouped.items()
    ):
        row = _latest_valid(
            group,
            state_asof_fn=
                _model_output_asof,
        )

        if row is None:
            continue

        probability = _normalized(
            {
                "OVER":
                    row[
                        "m16d_over_25"
                    ],
                "UNDER":
                    row[
                        "m16d_under_25"
                    ],
            }
        )

        joint_probability = (
            _normalized(
                {
                    "OVER":
                        row[
                            "joint_over_25"
                        ],
                    "UNDER":
                        row[
                            "joint_under_25"
                        ],
                }
            )
        )

        legacy_market = (
            _normalized(
                {
                    "OVER":
                        row[
                            "market_over_25"
                        ],
                    "UNDER":
                        row[
                            "market_under_25"
                        ],
                }
            )
        )

        result[match_id] = {
            "source":
                "M16D",

            "state_asof":
                _model_output_asof(
                    row
                ),

            "kickoff":
                parse_dt(
                    row[
                        "kickoff"
                    ]
                ),

            "captured_at":
                parse_dt(
                    row.get(
                        "captured_at"
                    )
                ),

            "scoring_time":
                parse_dt(
                    row.get(
                        "scoring_time"
                    )
                ),

            "snapshot_id":
                row.get(
                    "snapshot_id"
                ),

            "freeze_sha256":
                row.get(
                    "m16d_freeze_sha256"
                ),

            "probability":
                probability,

            "joint_probability":
                joint_probability,

            "legacy_market_probability":
                legacy_market,

            "lambda":
                float(
                    row[
                        "m16d_lambda"
                    ]
                ),

            "m2b_lambda_home":
                float(
                    row[
                        "m2b_lambda_home"
                    ]
                ),

            "m2b_lambda_away":
                float(
                    row[
                        "m2b_lambda_away"
                    ]
                ),

            "m2b_lambda_balance":
                float(
                    row[
                        "m2b_lambda_balance"
                    ]
                ),
        }

    return result


# ============================================================
# MODEL STATE — M13 / BTTS
# ============================================================


def _binary_probability_from_group(
    group,
    field,
):
    """
    M13 candidate rows contain the probability of the
    row's own outcome.

    YES and NO are therefore two side-specific model
    outputs. They must be read directly and normalized
    as a pair.

    We never synthesize a missing opposite side as
    1-p because M13 side-specific outputs are not
    guaranteed to be exact complements.
    """
    by_side = {}

    for row in group:
        outcome = str(
            row.get(
                "outcome",
                "",
            )
        ).upper()

        if outcome not in {
            "YES",
            "NO",
        }:
            continue

        value = row.get(
            field
        )

        if value is None:
            continue

        p_side = float(
            value
        )

        if (
            not math.isfinite(
                p_side
            )
            or p_side < 0.0
            or p_side > 1.0
        ):
            continue

        by_side[
            outcome
        ] = p_side

    if set(
        by_side
    ) != {
        "YES",
        "NO",
    }:
        return None

    return _normalized(
        by_side
    )


def build_m13_index(
    rows,
):
    by_snapshot = defaultdict(list)

    for row in rows:
        key = (
            int(
                row[
                    "match_id"
                ]
            ),
            int(
                row[
                    "snapshot_id"
                ]
            ),
        )

        by_snapshot[
            key
        ].append(row)

    per_match = defaultdict(list)

    for (
        match_id,
        snapshot_id,
    ), group in (
        by_snapshot.items()
    ):
        first = group[0]

        kickoff = parse_dt(
            first[
                "kickoff"
            ]
        )

        state_asof = max(
            value
            for value in (
                _model_output_asof(
                    row
                )
                for row in group
            )
            if value is not None
        )

        if (
            kickoff is None
            or state_asof >= kickoff
        ):
            continue

        model_probability = (
            _binary_probability_from_group(
                group,
                "m13u_probability",
            )
        )

        if model_probability is None:
            continue

        m2b_probability = (
            _binary_probability_from_group(
                group,
                "m2b_btts_probability",
            )
        )

        market_probability = (
            _binary_probability_from_group(
                group,
                "market_probability",
            )
        )

        state = {
            "source":
                "M13U",

            "state_asof":
                state_asof,

            "kickoff":
                kickoff,

            "captured_at":
                parse_dt(
                    first.get(
                        "captured_at"
                    )
                ),

            "scoring_time":
                parse_dt(
                    first.get(
                        "scoring_time"
                    )
                ),

            "snapshot_id":
                snapshot_id,

            "freeze_sha256":
                first.get(
                    "m13_freeze_sha256"
                ),

            "probability":
                model_probability,

            "probability_semantics":
                "SIDE_SPECIFIC_PAIR_NORMALIZED",

            "m2b_probability":
                m2b_probability,

            "legacy_market_probability":
                market_probability,

            "bookmaker_count":
                int(
                    first[
                        "bookmaker_count"
                    ]
                ),

            "source_outcomes":
                sorted({
                    str(
                        row.get(
                            "outcome"
                        )
                    )
                    for row in group
                }),
        }

        per_match[
            match_id
        ].append(state)

    result = {}

    for match_id, states in (
        per_match.items()
    ):
        result[
            match_id
        ] = max(
            states,
            key=lambda state:
                state[
                    "state_asof"
                ],
        )

    return result


# ============================================================
# CANONICAL ODDS MARKET STATE
# ============================================================


def _resolve_market_roles():
    roles = {}

    for market, selections in (
        MARKETS.items()
    ):
        sides = {
            str(side).upper()
            for side in selections
        }

        if (
            len(sides) == 3
            and (
                "D" in sides
                or "DRAW" in sides
            )
        ):
            roles[
                "1X2"
            ] = market

        elif sides == {
            "YES",
            "NO",
        }:
            roles[
                "BTTS"
            ] = market

        elif sides == {
            "OVER",
            "UNDER",
        }:
            roles[
                "OU25"
            ] = market

    missing = (
        {
            "1X2",
            "OU25",
            "BTTS",
        }
        - set(roles)
    )

    if missing:
        raise RuntimeError(
            "Cannot resolve canonical "
            f"market roles: {missing}; "
            f"MARKETS={MARKETS}"
        )

    return roles


def _cross_provider(
    provider_states,
):
    if not provider_states:
        return None

    sides = tuple(
        provider_states[
            0
        ][
            "probability"
        ].keys()
    )

    raw = {
        side:
            median(
                state[
                    "probability"
                ][side]
                for state
                in provider_states
            )
        for side in sides
    }

    probability = (
        _normalized(
            raw
        )
    )

    median_provider_odds = {
        side:
            median(
                state[
                    "median_odds"
                ][side]
                for state
                in provider_states
            )
        for side in sides
    }

    best_available_odds = {
        side:
            max(
                state[
                    "best_odds"
                ][side]
                for state
                in provider_states
            )
        for side in sides
    }

    if len(
        provider_states
    ) > 1:
        dispersion = {
            side:
                100.0
                * pstdev(
                    state[
                        "probability"
                    ][side]
                    for state
                    in provider_states
                )
            for side in sides
        }

        ranges = {
            side:
                100.0
                * (
                    max(
                        state[
                            "probability"
                        ][side]
                        for state
                        in provider_states
                    )
                    -
                    min(
                        state[
                            "probability"
                        ][side]
                        for state
                        in provider_states
                    )
                )
            for side in sides
        }

    else:
        dispersion = {
            side: None
            for side in sides
        }

        ranges = {
            side: None
            for side in sides
        }

    return {
        "probability":
            probability,

        "median_provider_odds":
            median_provider_odds,

        "best_available_odds":
            best_available_odds,

        "provider_dispersion_pp":
            dispersion,

        "provider_range_pp":
            ranges,

        "mean_provider_dispersion_pp":
            (
                sum(
                    dispersion.values()
                )
                / len(
                    dispersion
                )
                if len(
                    provider_states
                ) > 1
                else None
            ),

        "mean_provider_range_pp":
            (
                sum(
                    ranges.values()
                )
                / len(
                    ranges
                )
                if len(
                    provider_states
                ) > 1
                else None
            ),
    }


def _freshness_policy(
    *,
    decision_asof,
    kickoff,
):
    """
    Map an arbitrary decision_asof onto the nearest
    already-frozen Odds Foundation horizon.

    Only the existing Foundation freshness tolerance
    is reused. No new threshold is fitted here.
    """
    horizon_seconds = max(
        0.0,
        (
            kickoff
            - decision_asof
        ).total_seconds(),
    )

    cutoff = min(
        CUTOFF_SECONDS,
        key=lambda item: (
            abs(
                float(
                    CUTOFF_SECONDS[
                        item
                    ]
                )
                - horizon_seconds
            ),
            float(
                CUTOFF_SECONDS[
                    item
                ]
            ),
        ),
    )

    tolerance_seconds = (
        DEFAULT_CUTOFF_POLICY
        .good_tolerance_seconds[
            cutoff
        ]
    )

    label = getattr(
        cutoff,
        "value",
        str(cutoff),
    )

    return (
        str(label),
        float(
            tolerance_seconds
        ),
    )


def _provider_payload(
    states,
    *,
    decision_asof,
    kickoff,
):
    causal = sorted(
        (
            state
            for state in states
            if state[
                "captured_at"
            ] <= decision_asof
        ),
        key=lambda state: (
            state[
                "captured_at"
            ],
            str(
                state.get(
                    "source_snapshot_key"
                )
                or ""
            ),
        ),
    )

    if not causal:
        return {
            "available":
                False,

            "causal_available":
                False,

            "fresh":
                False,

            "stale":
                False,

            "freshness_cutoff":
                None,

            "freshness_tolerance_min":
                None,
        }

    current = causal[-1]

    age_seconds = (
        decision_asof
        - current[
            "captured_at"
        ]
    ).total_seconds()

    (
        freshness_cutoff,
        tolerance_seconds,
    ) = _freshness_policy(
        decision_asof=
            decision_asof,
        kickoff=
            kickoff,
    )

    fresh = (
        age_seconds >= 0.0
        and age_seconds
        <= tolerance_seconds
    )

    result = {
        # "available" means eligible for the
        # equal-provider market consensus.
        "available":
            fresh,

        # Causal but stale evidence remains
        # visible for diagnostics / future research.
        "causal_available":
            True,

        "fresh":
            fresh,

        "stale":
            not fresh,

        "freshness_cutoff":
            freshness_cutoff,

        "freshness_tolerance_min":
            tolerance_seconds
            / 60.0,

        "captured_at":
            current[
                "captured_at"
            ].isoformat(),

        "source_snapshot_key":
            current.get(
                "source_snapshot_key"
            ),

        "age_min":
            age_seconds
            / 60.0,

        "bookmaker_count":
            current[
                "bookmaker_count"
            ],

        "probability":
            current[
                "probability"
            ],

        "median_odds":
            current[
                "median_odds"
            ],

        "best_odds":
            current[
                "best_odds"
            ],

        "median_overround":
            current[
                "median_overround"
            ],

        "within_provider_dispersion_pp":
            current[
                "within_provider_dispersion_pp"
            ],

        "movement_available":
            False,

        "previous_captured_at":
            None,

        "snapshot_interval_min":
            None,

        "movement_l1_pp":
            None,

        "movement_pp":
            None,

        "bookmaker_count_changed":
            None,
    }

    # Stale states remain observable but never
    # participate in consensus or movement features.
    if not fresh:
        return result

    # Movement requires TWO fresh causal states.
    previous_candidates = [
        state
        for state in causal[:-1]
        if (
            decision_asof
            - state[
                "captured_at"
            ]
        ).total_seconds()
        <= tolerance_seconds
    ]

    if not previous_candidates:
        return result

    previous = (
        previous_candidates[
            -1
        ]
    )

    current_p = current[
        "probability"
    ]

    previous_p = previous[
        "probability"
    ]

    if set(
        current_p
    ) != set(
        previous_p
    ):
        return result

    movement = {
        side:
            100.0
            * (
                current_p[side]
                - previous_p[side]
            )
        for side in current_p
    }

    result[
        "movement_available"
    ] = True

    result[
        "previous_captured_at"
    ] = previous[
        "captured_at"
    ].isoformat()

    result[
        "snapshot_interval_min"
    ] = (
        current[
            "captured_at"
        ]
        - previous[
            "captured_at"
        ]
    ).total_seconds() / 60.0

    result[
        "movement_pp"
    ] = movement

    result[
        "movement_l1_pp"
    ] = sum(
        abs(value)
        for value in movement.values()
    )

    result[
        "bookmaker_count_changed"
    ] = (
        current[
            "bookmaker_count"
        ]
        != previous[
            "bookmaker_count"
        ]
    )

    return result


def build_market_payload(
    states_by_provider,
    *,
    decision_asof,
    kickoff,
):
    providers = {}

    fresh_states = []
    fresh_providers = []
    causal_providers = []

    for provider in PROVIDERS:
        provider_states = (
            states_by_provider.get(
                provider,
                [],
            )
        )

        payload = _provider_payload(
            provider_states,
            decision_asof=
                decision_asof,
            kickoff=
                kickoff,
        )

        providers[
            provider
        ] = payload

        if payload.get(
            "causal_available"
        ):
            causal_providers.append(
                provider
            )

        if not payload.get(
            "available"
        ):
            continue

        causal = sorted(
            (
                state
                for state
                in provider_states
                if state[
                    "captured_at"
                ] <= decision_asof
            ),
            key=lambda state: (
                state[
                    "captured_at"
                ],
                str(
                    state.get(
                        "source_snapshot_key"
                    )
                    or ""
                ),
            ),
        )

        fresh_states.append(
            causal[-1]
        )

        fresh_providers.append(
            provider
        )

    if not fresh_states:
        return {
            "available":
                False,

            "provider_count":
                0,

            "causal_provider_count":
                len(
                    causal_providers
                ),

            "source_set":
                "",

            "causal_source_set":
                "+".join(
                    causal_providers
                ),

            "providers":
                providers,

            "consensus":
                None,

            "capture_span_min":
                None,
        }

    cross = _cross_provider(
        fresh_states
    )

    captures = [
        parse_dt(
            providers[
                provider
            ][
                "captured_at"
            ]
        )
        for provider
        in fresh_providers
    ]

    capture_span_min = (
        (
            max(captures)
            - min(captures)
        ).total_seconds()
        / 60.0
        if len(captures) > 1
        else None
    )

    return {
        "available":
            True,

        "provider_count":
            len(
                fresh_providers
            ),

        "causal_provider_count":
            len(
                causal_providers
            ),

        "source_set":
            "+".join(
                fresh_providers
            ),

        "causal_source_set":
            "+".join(
                causal_providers
            ),

        "providers":
            providers,

        "consensus":
            cross,

        "capture_span_min":
            capture_span_min,
    }


def build_canonical_state_index(
    feature_rows,
):
    from predictions.models import (
        CanonicalOddsQuote,
    )

    roles = (
        _resolve_market_roles()
    )

    ids = [
        int(
            row[
                "match_id"
            ]
        )
        for row in feature_rows
    ]

    if not ids:
        return {}, roles

    max_decision = max(
        parse_dt(
            row[
                "decision_asof"
            ]
        )
        for row in feature_rows
    )

    qs = (
        CanonicalOddsQuote.objects
        .filter(
            match_id__in=ids,
            captured_at__lte=
                max_decision,
            period="FULL_TIME",
            team_scope="NONE",
        )
        .values(
            "match_id",
            "provider",
            "bookmaker",
            "source_snapshot_key",
            "captured_at",
            "market_family",
            "line",
            "selection",
            "decimal_odds",
        )
        .order_by(
            "match_id",
            "captured_at",
            "id",
        )
    )

    raw_by_match = defaultdict(
        list
    )

    totals_market = roles[
        "OU25"
    ]

    accepted_markets = set(
        roles.values()
    )

    for row in qs:
        market = str(
            row[
                "market_family"
            ]
        )

        if market not in (
            accepted_markets
        ):
            continue

        if market == (
            totals_market
        ):
            line = row.get(
                "line"
            )

            if (
                line is None
                or Decimal(
                    str(line)
                )
                != Decimal(
                    "2.5"
                )
            ):
                continue

        raw_by_match[
            int(
                row[
                    "match_id"
                ]
            )
        ].append(row)

    state_index = {}

    for match_id, rows in (
        raw_by_match.items()
    ):
        snapshot_groups = (
            defaultdict(list)
        )

        for row in rows:
            key = (
                str(
                    row[
                        "market_family"
                    ]
                ),
                str(
                    row[
                        "provider"
                    ]
                ),
                str(
                    row.get(
                        "source_snapshot_key"
                    )
                    or ""
                ),
                row[
                    "captured_at"
                ],
            )

            snapshot_groups[
                key
            ].append(row)

        state_index[
            match_id
        ] = defaultdict(
            lambda:
                defaultdict(list)
        )

        for (
            market,
            provider,
            source_key,
            captured_at,
        ), group in (
            snapshot_groups.items()
        ):
            if market not in MARKETS:
                continue

            state = (
                build_provider_market_state(
                    provider=
                        provider,
                    source_snapshot_key=
                        source_key,
                    captured_at=
                        captured_at,
                    rows=
                        group,
                    market=
                        market,
                )
            )

            if state is None:
                continue

            state_index[
                match_id
            ][
                market
            ][
                provider
            ].append(state)

    return (
        state_index,
        roles,
    )


# ============================================================
# FEATURE MATRIX
# ============================================================


def build_features():
    x1_rows = read_jsonl(
        X1_SOURCE
    )

    m16d_rows = read_jsonl(
        M16D_SOURCE
    )

    m13_rows = read_jsonl(
        M13_SOURCE
    )

    x1 = build_x1_index(
        x1_rows
    )

    ou25 = build_m16d_index(
        m16d_rows
    )

    btts = build_m13_index(
        m13_rows
    )

    common_ids = sorted(
        set(x1)
        & set(ou25)
        & set(btts)
    )

    counters = Counter()
    rows = []

    for match_id in common_ids:
        x = x1[
            match_id
        ]

        o = ou25[
            match_id
        ]

        b = btts[
            match_id
        ]

        kickoffs = {
            state[
                "kickoff"
            ]
            for state in (
                x,
                o,
                b,
            )
        }

        if len(kickoffs) != 1:
            counters[
                "kickoff_mismatch"
            ] += 1
            continue

        kickoff = next(
            iter(
                kickoffs
            )
        )

        state_times = [
            x[
                "state_asof"
            ],
            o[
                "state_asof"
            ],
            b[
                "state_asof"
            ],
        ]

        decision_asof = max(
            state_times
        )

        earliest_asof = min(
            state_times
        )

        if decision_asof >= kickoff:
            counters[
                "joint_temporal_failure"
            ] += 1
            continue

        span_h = (
            decision_asof
            - earliest_asof
        ).total_seconds() / 3600.0

        hours_to_kickoff = (
            kickoff
            - decision_asof
        ).total_seconds() / 3600.0

        row = {
            "schema_version":
                SCHEMA_VERSION,

            "experiment":
                EXPERIMENT,

            "match_id":
                match_id,

            "kickoff":
                kickoff.isoformat(),

            "decision_asof":
                decision_asof.isoformat(),

            "hours_to_kickoff":
                hours_to_kickoff,

            "temporal": {
                "model_state_span_hours":
                    span_h,

                "x1_age_at_decision_hours":
                    (
                        decision_asof
                        - x[
                            "state_asof"
                        ]
                    ).total_seconds()
                    / 3600.0,

                "ou25_age_at_decision_hours":
                    (
                        decision_asof
                        - o[
                            "state_asof"
                        ]
                    ).total_seconds()
                    / 3600.0,

                "btts_age_at_decision_hours":
                    (
                        decision_asof
                        - b[
                            "state_asof"
                        ]
                    ).total_seconds()
                    / 3600.0,

                "aligned_1h":
                    span_h <= 1.0,

                "aligned_3h":
                    span_h <= 3.0,

                "aligned_6h":
                    span_h <= 6.0,

                "aligned_12h":
                    span_h <= 12.0,

                "aligned_24h":
                    span_h <= 24.0,
            },

            "models": {
                "1X2": {
                    **{
                        key:
                            (
                                value.isoformat()
                                if isinstance(
                                    value,
                                    datetime,
                                )
                                else value
                            )
                        for key, value
                        in x.items()
                    }
                },

                "OU25": {
                    **{
                        key:
                            (
                                value.isoformat()
                                if isinstance(
                                    value,
                                    datetime,
                                )
                                else value
                            )
                        for key, value
                        in o.items()
                    }
                },

                "BTTS": {
                    **{
                        key:
                            (
                                value.isoformat()
                                if isinstance(
                                    value,
                                    datetime,
                                )
                                else value
                            )
                        for key, value
                        in b.items()
                    }
                },
            },

            "markets":
                {},

            "quality": {
                "temporal_valid":
                    True,

                "all_model_states_available":
                    True,
            },
        }

        rows.append(row)

    source_report = {
        "x1_source_rows":
            len(x1_rows),

        "x1_states":
            len(x1),

        "m16d_source_rows":
            len(m16d_rows),

        "m16d_states":
            len(ou25),

        "m13_source_rows":
            len(m13_rows),

        "m13_states":
            len(btts),

        "three_model_intersection":
            len(common_ids),
    }

    return (
        rows,
        counters,
        source_report,
    )


def attach_market_states(
    rows,
):
    (
        canonical,
        roles,
    ) = build_canonical_state_index(
        rows
    )

    market_coverage = Counter()
    provider_coverage = Counter()
    stale_provider_coverage = Counter()

    for row in rows:
        match_id = int(
            row[
                "match_id"
            ]
        )

        decision_asof = parse_dt(
            row[
                "decision_asof"
            ]
        )

        match_states = (
            canonical.get(
                match_id,
                {},
            )
        )

        for role in (
            "1X2",
            "OU25",
            "BTTS",
        ):
            market_key = (
                roles[
                    role
                ]
            )

            payload = (
                build_market_payload(
                    match_states.get(
                        market_key,
                        {},
                    ),
                    decision_asof=
                        decision_asof,
                    kickoff=
                        parse_dt(
                            row[
                                "kickoff"
                            ]
                        ),
                )
            )

            row[
                "markets"
            ][role] = payload

            if payload[
                "available"
            ]:
                market_coverage[
                    role
                ] += 1

            for provider in (
                PROVIDERS
            ):
                provider_state = (
                    payload[
                        "providers"
                    ].get(
                        provider,
                        {
                            "available":
                                False
                        },
                    )
                )

                if provider_state.get(
                    "available"
                ):
                    provider_coverage[
                        f"{role}:"
                        f"{provider}"
                    ] += 1

                elif provider_state.get(
                    "stale"
                ):
                    stale_provider_coverage[
                        f"{role}:"
                        f"{provider}"
                    ] += 1

        row[
            "quality"
        ][
            "market_1x2_available"
        ] = row[
            "markets"
        ][
            "1X2"
        ][
            "available"
        ]

        row[
            "quality"
        ][
            "market_ou25_available"
        ] = row[
            "markets"
        ][
            "OU25"
        ][
            "available"
        ]

        row[
            "quality"
        ][
            "market_btts_available"
        ] = row[
            "markets"
        ][
            "BTTS"
        ][
            "available"
        ]

    return {
        "market_coverage":
            dict(
                sorted(
                    market_coverage.items()
                )
            ),

        "provider_coverage":
            dict(
                sorted(
                    provider_coverage.items()
                )
            ),

        "stale_provider_coverage":
            dict(
                sorted(
                    stale_provider_coverage.items()
                )
            ),

        "canonical_roles":
            roles,
    }


# ============================================================
# TARGETS — PHYSICALLY SEPARATE
# ============================================================


def build_targets(
    feature_rows,
):
    from football.models import (
        Match,
    )

    ids = [
        int(
            row[
                "match_id"
            ]
        )
        for row in feature_rows
    ]

    kickoff_by_match = {
        int(
            row[
                "match_id"
            ]
        ):
            row[
                "kickoff"
            ]
        for row in feature_rows
    }

    matches = (
        Match.objects.filter(
            id__in=ids
        ).values(
            "id",
            "status",
            "home_score",
            "away_score",
        )
    )

    targets = []
    counters = Counter()

    for match in matches:
        match_id = int(
            match[
                "id"
            ]
        )

        status = str(
            match.get(
                "status"
            )
            or ""
        ).strip().lower()

        if status in (
            VOID_STATUSES
        ):
            counters[
                "void"
            ] += 1
            continue

        if status not in (
            FINAL_STATUSES
        ):
            counters[
                "pending"
            ] += 1
            continue

        home = match.get(
            "home_score"
        )

        away = match.get(
            "away_score"
        )

        if (
            home is None
            or away is None
        ):
            counters[
                "finished_missing_score"
            ] += 1
            continue

        home = int(home)
        away = int(away)

        if home > away:
            actual_1x2 = "H"

        elif home < away:
            actual_1x2 = "A"

        else:
            actual_1x2 = "D"

        actual_ou25 = (
            "OVER"
            if home + away > 2.5
            else "UNDER"
        )

        actual_btts = (
            "YES"
            if (
                home > 0
                and away > 0
            )
            else "NO"
        )

        targets.append(
            {
                "schema_version":
                    SCHEMA_VERSION,

                "experiment":
                    (
                        "candidate_matrix_v2_"
                        "targets"
                    ),

                "match_id":
                    match_id,

                "kickoff":
                    kickoff_by_match[
                        match_id
                    ],

                "status":
                    str(
                        match.get(
                            "status"
                        )
                    ),

                "home_goals":
                    home,

                "away_goals":
                    away,

                "total_goals":
                    home + away,

                "actual_1x2":
                    actual_1x2,

                "actual_ou25":
                    actual_ou25,

                "actual_btts":
                    actual_btts,
            }
        )

        counters[
            "settled"
        ] += 1

    missing_matches = (
        len(ids)
        - len(
            list(matches)
        )
    )

    if missing_matches:
        counters[
            "missing_match"
        ] += (
            missing_matches
        )

    # Stable artifact ordering is part of the
    # reproducibility contract.
    targets.sort(
        key=lambda row: (
            row["kickoff"],
            int(
                row["match_id"]
            ),
        )
    )

    return (
        targets,
        counters,
    )


# ============================================================
# INTEGRITY
# ============================================================


FORBIDDEN_FEATURE_KEYS = {
    "actual_1x2",
    "actual_ou25",
    "actual_btts",
    "home_goals",
    "away_goals",
    "total_goals",
    "target_hit",
    "settled",
}


def _walk_keys(
    value,
):
    if isinstance(
        value,
        dict,
    ):
        for key, child in (
            value.items()
        ):
            yield str(key)
            yield from _walk_keys(
                child
            )

    elif isinstance(
        value,
        list,
    ):
        for child in value:
            yield from _walk_keys(
                child
            )


def validate_features(
    rows,
):
    seen = set()

    for row in rows:
        key = (
            int(
                row[
                    "match_id"
                ]
            ),
            row[
                "decision_asof"
            ],
        )

        if key in seen:
            raise RuntimeError(
                "Duplicate Candidate Matrix "
                f"v2 key: {key}"
            )

        seen.add(key)

        kickoff = parse_dt(
            row[
                "kickoff"
            ]
        )

        decision = parse_dt(
            row[
                "decision_asof"
            ]
        )

        if (
            decision is None
            or kickoff is None
            or decision >= kickoff
        ):
            raise RuntimeError(
                "Temporal failure: "
                f"{key}"
            )

        keys = set(
            _walk_keys(
                row
            )
        )

        leakage = (
            keys
            & FORBIDDEN_FEATURE_KEYS
        )

        if leakage:
            raise RuntimeError(
                "Target leakage fields "
                "inside feature matrix: "
                f"{key} {leakage}"
            )

        for market in (
            row[
                "markets"
            ].values()
        ):
            for provider in (
                market.get(
                    "providers",
                    {}
                ).values()
            ):
                if not provider.get(
                    "available"
                ):
                    continue

                captured = parse_dt(
                    provider[
                        "captured_at"
                    ]
                )

                if captured > decision:
                    raise RuntimeError(
                        "Post-decision odds "
                        f"detected: {key} "
                        f"{captured} > "
                        f"{decision}"
                    )


# ============================================================
# REPORT / RUN
# ============================================================


def build_schema():
    return {
        "schema_version":
            SCHEMA_VERSION,

        "experiment":
            EXPERIMENT,

        "feature_key": [
            "match_id",
            "decision_asof",
        ],

        "contract": {
            "targets_physically_separate":
                True,

            "all_feature_state_times_lte_decision_asof":
                True,

            "decision_asof_lt_kickoff":
                True,

            "beton_required":
                False,

            "oddspapi_required":
                False,

            "canonical_market_required":
                False,

            "one_row_per_match_decision_state":
                True,
        },

        "feature_sections": [
            "identity",
            "temporal",
            "models",
            "markets",
            "quality",
        ],

        "markets": [
            "1X2",
            "OU25",
            "BTTS",
        ],

        "providers": list(
            PROVIDERS
        ),
    }


def run():
    ROOT.mkdir(
        parents=True,
        exist_ok=True,
    )

    (
        features,
        build_counters,
        source_report,
    ) = build_features()

    market_report = (
        attach_market_states(
            features
        )
    )

    validate_features(
        features
    )

    (
        targets,
        target_counters,
    ) = build_targets(
        features
    )

    write_jsonl_gz(
        FEATURE_PATH,
        features,
    )

    write_jsonl_gz(
        TARGET_PATH,
        targets,
    )

    schema = build_schema()

    SCHEMA_PATH.write_text(
        json.dumps(
            schema,
            ensure_ascii=False,
            indent=2,
            sort_keys=True,
        )
        + "\n",
        encoding="utf-8",
    )

    aligned = Counter()

    for row in features:
        temporal = row[
            "temporal"
        ]

        for key in (
            "aligned_1h",
            "aligned_3h",
            "aligned_6h",
            "aligned_12h",
            "aligned_24h",
        ):
            if temporal[
                key
            ]:
                aligned[
                    key
                ] += 1

    report = {
        "experiment":
            EXPERIMENT,

        "schema_version":
            SCHEMA_VERSION,

        "sources":
            source_report,

        "matrix": {
            "rows":
                len(features),

            "targets":
                len(targets),

            "target_coverage":
                (
                    len(targets)
                    / len(features)
                    if features
                    else 0.0
                ),
        },

        "temporal": {
            "build_counters":
                dict(
                    sorted(
                        build_counters.items()
                    )
                ),

            "alignment":
                dict(
                    sorted(
                        aligned.items()
                    )
                ),
        },

        "markets":
            market_report,

        "targets":
            dict(
                sorted(
                    target_counters.items()
                )
            ),

        "integrity": {
            "duplicate_keys":
                0,

            "post_decision_odds":
                0,

            "target_fields_in_features":
                0,

            "status":
                "PASS",
        },
    }

    REPORT_JSON.write_text(
        json.dumps(
            report,
            ensure_ascii=False,
            indent=2,
            sort_keys=True,
        )
        + "\n",
        encoding="utf-8",
    )

    matrix = report[
        "matrix"
    ]

    lines = [
        "MAGICSCORE CANDIDATE MATRIX v2",
        "=" * 88,
        "",
        "ARCHITECTURE",
        (
            "Features and targets are "
            "physically separated."
        ),
        (
            "BETON/OddsPapi are optional "
            "features, never coverage gates."
        ),
        "",
        "SOURCE STATES",
        (
            "1X2 states: "
            f"{source_report['x1_states']}"
        ),
        (
            "OU25 states: "
            f"{source_report['m16d_states']}"
        ),
        (
            "BTTS states: "
            f"{source_report['m13_states']}"
        ),
        (
            "3-market intersection: "
            f"{source_report['three_model_intersection']}"
        ),
        "",
        "MATRIX",
        (
            "Feature rows: "
            f"{matrix['rows']}"
        ),
        (
            "Settled targets: "
            f"{matrix['targets']}"
        ),
        (
            "Target coverage: "
            f"{matrix['target_coverage']:.2%}"
        ),
        "",
        "TEMPORAL ALIGNMENT",
    ]

    for key in (
        "aligned_1h",
        "aligned_3h",
        "aligned_6h",
        "aligned_12h",
        "aligned_24h",
    ):
        count = aligned[
            key
        ]

        rate = (
            count
            / len(features)
            if features
            else 0.0
        )

        lines.append(
            f"{key:<14} "
            f"{count:>6} "
            f"({rate:.2%})"
        )

    lines.extend(
        [
            "",
            "CANONICAL MARKET COVERAGE",
        ]
    )

    for role in (
        "1X2",
        "OU25",
        "BTTS",
    ):
        count = (
            market_report[
                "market_coverage"
            ].get(
                role,
                0,
            )
        )

        rate = (
            count
            / len(features)
            if features
            else 0.0
        )

        lines.append(
            f"{role:<8} "
            f"{count:>6} "
            f"({rate:.2%})"
        )

    lines.extend(
        [
            "",
            "PROVIDER COVERAGE",
        ]
    )

    for key, count in (
        market_report[
            "provider_coverage"
        ].items()
    ):
        rate = (
            count
            / len(features)
            if features
            else 0.0
        )

        lines.append(
            f"{key:<28} "
            f"{count:>6} "
            f"({rate:.2%})"
        )

    lines.extend(
        [
            "",
            "INTEGRITY",
            "duplicate_keys:           0",
            "post_decision_odds:       0",
            "target_fields_in_features: 0",
            "STATUS: PASS",
        ]
    )

    REPORT_TXT.write_text(
        "\n".join(
            lines
        )
        + "\n",
        encoding="utf-8",
    )

    return report
