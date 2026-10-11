from __future__ import annotations

import fcntl
import json
import os
from collections import Counter, defaultdict
from datetime import datetime
from pathlib import Path

from django.utils import timezone

from predictions.models import CanonicalOddsQuote
from predictions.services.odds_foundation.multi_provider_consensus_v1 import (
    build_provider_market_state,
)
from predictions.services.model_arena.unified_market_pairwise_v2_shadow import (
    CANDIDATE_PATH,
    EXPECTED_FREEZE_SHA256,
    parse_dt,
)


EXPERIMENT = "pairwise_odds_feature_shadow_v1"
SCHEMA_VERSION = 1

ARTIFACT_DIR = Path(
    "artifacts/model_arena/"
    "pairwise_odds_feature_shadow_v1"
)

FREEZE_PATH = ARTIFACT_DIR / "freeze.json"
FEATURE_PATH = ARTIFACT_DIR / "features.jsonl"
LOCK_PATH = ARTIFACT_DIR / ".prospective.lock"

PROVIDERS = (
    "api_football",
    "beton_altenar",
    "oddspapi",
)

ALIGNMENT_MINUTES = (
    30.0,
    45.0,
    90.0,
)

MARKET_MAP = {
    "1X2": "RESULT_1X2",
    "OU25": "TOTALS",
    "BTTS": "BTTS",
}


def _write_json_atomic(
    path: Path,
    value: dict,
) -> None:
    tmp = Path(str(path) + ".tmp")

    tmp.write_text(
        json.dumps(
            value,
            ensure_ascii=False,
            indent=2,
            sort_keys=True,
        )
        + "\n",
        encoding="utf-8",
    )

    os.replace(tmp, path)


def freeze_shadow() -> dict:
    ARTIFACT_DIR.mkdir(
        parents=True,
        exist_ok=True,
    )

    if FREEZE_PATH.exists():
        raise RuntimeError(
            f"freeze already exists: {FREEZE_PATH}"
        )

    now = timezone.now()

    freeze = {
        "schema_version":
            SCHEMA_VERSION,
        "experiment":
            EXPERIMENT,

        "prospective_start":
            now.isoformat(),

        "pairwise_freeze_sha256":
            EXPECTED_FREEZE_SHA256,

        "status":
            "PROSPECTIVE_ONLY",

        "historical_backfill":
            False,

        "product_use":
            False,

        "automatic_promotion":
            False,

        "threshold_tuning":
            False,

        "markets":
            list(MARKET_MAP),

        "providers":
            list(PROVIDERS),

        "alignment_minutes":
            list(ALIGNMENT_MINUTES),

        "policy": {
            "candidate_source":
                str(CANDIDATE_PATH),

            "candidate_gate":
                "decision_asof > prospective_start",

            "temporal_rule":
                "captured_at <= decision_asof",

            "market_scope":
                "pairwise selected market only",

            "totals_line":
                2.5,

            "api_movement":
                (
                    "last two complete causal "
                    "provider states"
                ),

            "api_beton_disagreement":
                (
                    "latest complete causal state "
                    "from each provider"
                ),

            "alignment_thresholds_are":
                "DESCRIPTIVE_ONLY",

            "checkpoints":
                [100, 250, 500],
        },
    }

    _write_json_atomic(
        FREEZE_PATH,
        freeze,
    )

    return freeze


def load_freeze() -> dict:
    if not FREEZE_PATH.exists():
        raise RuntimeError(
            "Odds Feature Shadow freeze missing"
        )

    freeze = json.loads(
        FREEZE_PATH.read_text(
            encoding="utf-8"
        )
    )

    if (
        freeze.get(
            "pairwise_freeze_sha256"
        )
        != EXPECTED_FREEZE_SHA256
    ):
        raise RuntimeError(
            "Pairwise freeze SHA mismatch"
        )

    return freeze


def _read_jsonl(
    path: Path,
) -> list[dict]:
    if not path.exists():
        return []

    with open(
        path,
        encoding="utf-8",
    ) as f:
        return [
            json.loads(line)
            for line in f
            if line.strip()
        ]


def _ledger_side(
    candidate: dict,
) -> str:
    market = candidate[
        "selected_market"
    ]

    outcome = str(
        candidate["selected_outcome"]
    ).upper()

    if market == "1X2":
        return {
            "H": "HOME",
            "D": "DRAW",
            "A": "AWAY",
            "HOME": "HOME",
            "DRAW": "DRAW",
            "AWAY": "AWAY",
        }[outcome]

    if market == "OU25":
        if outcome not in (
            "OVER",
            "UNDER",
        ):
            raise ValueError(
                f"bad OU25 outcome: {outcome}"
            )

        return outcome

    if market == "BTTS":
        if outcome not in (
            "YES",
            "NO",
        ):
            raise ValueError(
                f"bad BTTS outcome: {outcome}"
            )

        return outcome

    raise ValueError(
        f"unknown market: {market}"
    )


def _provider_payload(
    provider_states: list[dict],
    *,
    decision_asof: datetime,
    selected_side: str,
    include_movement: bool,
) -> dict:
    causal = sorted(
        (
            state
            for state in provider_states
            if state["captured_at"]
            <= decision_asof
        ),
        key=lambda state: (
            state["captured_at"],
            state.get(
                "source_snapshot_key",
                "",
            ),
        ),
    )

    if not causal:
        return {
            "available": False,
            "snapshot_count": 0,
            "captured_at": None,
            "age_min": None,
            "selected_probability": None,
            "probability": None,
            "movement_available": False,
            "previous_captured_at": None,
            "snapshot_interval_min": None,
            "movement_l1_pp": None,
            "selected_side_move_pp": None,
        }

    current = causal[-1]

    probability = {
        str(side):
            float(value)
        for side, value
        in current[
            "probability"
        ].items()
    }

    if selected_side not in probability:
        raise RuntimeError(
            "selected side missing from "
            f"provider probability: "
            f"{selected_side} "
            f"{probability}"
        )

    result = {
        "available": True,

        "snapshot_count":
            len(causal),

        "captured_at":
            current[
                "captured_at"
            ].isoformat(),

        "age_min":
            (
                decision_asof
                - current[
                    "captured_at"
                ]
            ).total_seconds()
            / 60.0,

        "source_snapshot_key":
            current.get(
                "source_snapshot_key"
            ),

        "selected_probability":
            probability[
                selected_side
            ],

        "probability":
            probability,

        "movement_available":
            False,

        "previous_captured_at":
            None,

        "snapshot_interval_min":
            None,

        "movement_l1_pp":
            None,

        "selected_side_move_pp":
            None,
    }

    if (
        not include_movement
        or len(causal) < 2
    ):
        return result

    previous = causal[-2]

    prev_probability = {
        str(side):
            float(value)
        for side, value
        in previous[
            "probability"
        ].items()
    }

    common = (
        set(probability)
        & set(prev_probability)
    )

    if (
        selected_side not in common
        or common != set(probability)
    ):
        return result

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
        current["captured_at"]
        - previous["captured_at"]
    ).total_seconds() / 60.0

    result[
        "movement_l1_pp"
    ] = 100.0 * sum(
        abs(
            probability[side]
            - prev_probability[side]
        )
        for side in sorted(common)
    )

    result[
        "selected_side_move_pp"
    ] = 100.0 * (
        probability[selected_side]
        - prev_probability[
            selected_side
        ]
    )

    return result


def _api_beton_payload(
    api: dict,
    beton: dict,
    *,
    selected_side: str,
) -> dict:
    base = {
        "available": False,

        "capture_span_min":
            None,

        "selected_side_signed_pp":
            None,

        "selected_side_abs_pp":
            None,

        "disagreement_l1_pp":
            None,

        "align_30":
            False,

        "align_45":
            False,

        "align_90":
            False,
    }

    if (
        not api["available"]
        or not beton["available"]
    ):
        return base

    api_dt = parse_dt(
        api["captured_at"]
    )

    beton_dt = parse_dt(
        beton["captured_at"]
    )

    span = abs(
        (
            api_dt - beton_dt
        ).total_seconds()
    ) / 60.0

    api_p = api["probability"]
    beton_p = beton["probability"]

    common = (
        set(api_p)
        & set(beton_p)
    )

    if (
        selected_side not in common
        or common != set(api_p)
    ):
        return base

    signed = 100.0 * (
        beton_p[selected_side]
        - api_p[selected_side]
    )

    l1 = 100.0 * sum(
        abs(
            beton_p[side]
            - api_p[side]
        )
        for side in sorted(common)
    )

    return {
        "available": True,

        "capture_span_min":
            span,

        "selected_side_signed_pp":
            signed,

        "selected_side_abs_pp":
            abs(signed),

        "disagreement_l1_pp":
            l1,

        "align_30":
            span <= 30.0,

        "align_45":
            span <= 45.0,

        "align_90":
            span <= 90.0,
    }


def collect() -> dict:
    freeze = load_freeze()

    prospective_start = parse_dt(
        freeze[
            "prospective_start"
        ]
    )

    if not CANDIDATE_PATH.exists():
        return {
            "pairwise_candidates": 0,
            "eligible": 0,
            "existing": 0,
            "new": 0,
            "counters": {},
        }

    ARTIFACT_DIR.mkdir(
        parents=True,
        exist_ok=True,
    )

    counters = Counter()

    with open(
        LOCK_PATH,
        "a+",
        encoding="utf-8",
    ) as lock:
        fcntl.flock(
            lock.fileno(),
            fcntl.LOCK_EX,
        )

        candidates = _read_jsonl(
            CANDIDATE_PATH
        )

        existing_rows = _read_jsonl(
            FEATURE_PATH
        )

        existing_ids = {
            int(row["match_id"])
            for row in existing_rows
        }

        eligible = []

        for candidate in candidates:
            counters[
                "pairwise_candidates"
            ] += 1

            match_id = int(
                candidate["match_id"]
            )

            if match_id in existing_ids:
                counters[
                    "already_collected"
                ] += 1
                continue

            decision_asof = parse_dt(
                candidate[
                    "decision_asof"
                ]
            )

            if (
                decision_asof
                <= prospective_start
            ):
                counters[
                    "before_or_at_shadow_freeze"
                ] += 1
                continue

            eligible.append(
                candidate
            )

        if not eligible:
            return {
                "pairwise_candidates":
                    len(candidates),

                "eligible":
                    0,

                "existing":
                    len(existing_rows),

                "new":
                    0,

                "counters":
                    dict(counters),
            }

        decision_by_match = {
            int(candidate["match_id"]):
                parse_dt(
                    candidate[
                        "decision_asof"
                    ]
                )
            for candidate in eligible
        }

        market_by_match = {
            int(candidate["match_id"]):
                MARKET_MAP[
                    candidate[
                        "selected_market"
                    ]
                ]
            for candidate in eligible
        }

        match_ids = set(
            decision_by_match
        )

        max_decision = max(
            decision_by_match.values()
        )

        qs = (
            CanonicalOddsQuote.objects
            .filter(
                match_id__in=match_ids,
                provider__in=PROVIDERS,
                captured_at__lte=
                    max_decision,
                period="FULL_TIME",
                team_scope="NONE",
                market_family__in=(
                    "RESULT_1X2",
                    "TOTALS",
                    "BTTS",
                ),
            )
            .values(
                "match_id",
                "provider",
                "source_snapshot_key",
                "captured_at",
                "bookmaker",
                "market_family",
                "line",
                "selection",
                "decimal_odds",
            )
            .order_by(
                "match_id",
                "provider",
                "captured_at",
                "source_snapshot_key",
                "bookmaker",
                "selection",
            )
        )

        groups = defaultdict(list)

        for quote in qs.iterator(
            chunk_size=10000
        ):
            match_id = int(
                quote["match_id"]
            )

            decision_asof = (
                decision_by_match[
                    match_id
                ]
            )

            if (
                quote["captured_at"]
                > decision_asof
            ):
                continue

            market = str(
                quote[
                    "market_family"
                ]
            )

            if (
                market
                != market_by_match[
                    match_id
                ]
            ):
                continue

            if market == "TOTALS":
                line = quote["line"]

                if (
                    line is None
                    or abs(
                        float(line) - 2.5
                    ) > 1e-9
                ):
                    continue

            key = (
                match_id,
                str(
                    quote["provider"]
                ),
                str(
                    quote[
                        "source_snapshot_key"
                    ]
                    or ""
                ),
                quote["captured_at"],
                market,
            )

            groups[key].append(
                quote
            )

        states = defaultdict(
            lambda: defaultdict(list)
        )

        for (
            match_id,
            provider,
            snapshot_key,
            captured_at,
            market,
        ), quote_rows in groups.items():

            state = (
                build_provider_market_state(
                    provider=provider,
                    source_snapshot_key=
                        snapshot_key,
                    captured_at=
                        captured_at,
                    rows=quote_rows,
                    market=market,
                )
            )

            if state is not None:
                states[
                    match_id
                ][provider].append(
                    state
                )

        new_rows = []

        for candidate in eligible:
            match_id = int(
                candidate["match_id"]
            )

            decision_asof = (
                decision_by_match[
                    match_id
                ]
            )

            selected_side = (
                _ledger_side(
                    candidate
                )
            )

            api = _provider_payload(
                states[
                    match_id
                ]["api_football"],
                decision_asof=
                    decision_asof,
                selected_side=
                    selected_side,
                include_movement=True,
            )

            # API-Football is the mandatory operational
            # baseline for this prospective shadow.
            #
            # If canonical materialization is temporarily
            # behind, do NOT append a permanently incomplete
            # feature row. Leave this Pairwise candidate
            # unrecorded so the next cycle can retry it.
            if not api["available"]:
                counters[
                    "waiting_api_state"
                ] += 1
                continue

            beton = _provider_payload(
                states[
                    match_id
                ]["beton_altenar"],
                decision_asof=
                    decision_asof,
                selected_side=
                    selected_side,
                include_movement=False,
            )

            oddspapi = (
                _provider_payload(
                    states[
                        match_id
                    ]["oddspapi"],
                    decision_asof=
                        decision_asof,
                    selected_side=
                        selected_side,
                    include_movement=False,
                )
            )

            api_beton = (
                _api_beton_payload(
                    api,
                    beton,
                    selected_side=
                        selected_side,
                )
            )

            row = {
                "schema_version":
                    SCHEMA_VERSION,

                "experiment":
                    EXPERIMENT,

                "pairwise_freeze_sha256":
                    EXPECTED_FREEZE_SHA256,

                "match_id":
                    match_id,

                "kickoff":
                    candidate[
                        "kickoff"
                    ],

                "decision_asof":
                    candidate[
                        "decision_asof"
                    ],

                "hours_to_kickoff":
                    float(
                        candidate[
                            "hours_to_kickoff"
                        ]
                    ),

                "collected_at":
                    timezone.now().isoformat(),

                "selected_market":
                    candidate[
                        "selected_market"
                    ],

                "selected_outcome":
                    candidate[
                        "selected_outcome"
                    ],

                "ledger_market":
                    market_by_match[
                        match_id
                    ],

                "ledger_selection":
                    selected_side,

                "rank_score":
                    float(
                        candidate[
                            "rank_score"
                        ]
                    ),

                "rank_margin":
                    float(
                        candidate[
                            "rank_margin"
                        ]
                    ),

                "api_football":
                    api,

                "beton_altenar":
                    beton,

                "oddspapi":
                    oddspapi,

                "api_beton":
                    api_beton,
            }

            new_rows.append(row)

            counters[
                "api_available"
            ] += 1

            if api[
                "movement_available"
            ]:
                counters[
                    "api_movement"
                ] += 1

            if beton["available"]:
                counters[
                    "beton_available"
                ] += 1

            if oddspapi[
                "available"
            ]:
                counters[
                    "oddspapi_available"
                ] += 1

            if api_beton[
                "available"
            ]:
                counters[
                    "api_beton"
                ] += 1

            if api_beton[
                "align_30"
            ]:
                counters[
                    "align_30"
                ] += 1

            if api_beton[
                "align_45"
            ]:
                counters[
                    "align_45"
                ] += 1

            if api_beton[
                "align_90"
            ]:
                counters[
                    "align_90"
                ] += 1

        if new_rows:
            with open(
                FEATURE_PATH,
                "a",
                encoding="utf-8",
            ) as out:
                for row in new_rows:
                    out.write(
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

                out.flush()
                os.fsync(
                    out.fileno()
                )

        return {
            "pairwise_candidates":
                len(candidates),

            "eligible":
                len(eligible),

            "existing":
                len(existing_rows),

            "new":
                len(new_rows),

            "counters":
                dict(counters),
        }
