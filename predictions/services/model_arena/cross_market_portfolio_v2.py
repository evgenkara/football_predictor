"""Prospective 1X2 + BTTS + Double Chance portfolio experiment."""

from __future__ import annotations

from collections import Counter, defaultdict
from datetime import date, datetime, timedelta
import json
import math
from pathlib import Path
from zoneinfo import ZoneInfo

from django.core.management.base import CommandError

from .btts_m13_shadow import (
    checked_candidates as checked_btts,
    load_freeze as load_btts_freeze,
    read_jsonl,
    append_jsonl,
)
from .m10r_shadow import load_prospective_freeze
from .m12_shadow import (
    eligible_shadow_rows,
    load_freeze as load_m12_freeze,
)
from .m15_double_chance_shadow import (
    load_freeze as load_m15_freeze,
)
from .prospective_v2 import sha256


ROOT = Path(
    "artifacts/model_arena/cross_market_portfolio_v2"
)

M10_ROOT = Path(
    "artifacts/model_arena/market_residual_m10_v1"
)
M12_ROOT = Path(
    "artifacts/model_arena/daily_selector_m12_v1"
)
M13_ROOT = Path(
    "artifacts/model_arena/btts_m13_v1"
)
M15_ROOT = Path(
    "artifacts/model_arena/double_chance_m15_v1"
)
CANDIDATE_ROOT = Path(
    "artifacts/model_arena/candidate_outcome_v2"
)

EXPERIMENT = "cross_market_daily_portfolio_v2"

TZ = ZoneInfo("Europe/Kyiv")

ARMS = (
    "A_BASE",
    "B_DC_MARKET",
    "C_DC_M15",
)

TOP_K = (
    1, 3, 5, 10, 20,
)

FLOORS = (
    .50, .55, .60, .65, .70, .75,
)

EV_FLOORS = (
    0.00, .02, .05, .10,
)

POLICIES = tuple(
    [f"TOP{k}" for k in TOP_K]
    + [f"P{int(p * 100)}" for p in FLOORS]
    + [f"EV{int(v * 100):02d}" for v in EV_FLOORS]
)

CANDIDATES = "prospective_candidates.jsonl"
SELECTIONS = "prospective_daily_selections.jsonl"
DAYS = "prospective_finalized_days.jsonl"
LIVE = "current_day_status.json"

MARKET_ORDER = {
    "1X2": 0,
    "BTTS": 1,
    "DOUBLE_CHANCE": 2,
}

OUTCOME_ORDER = {
    "H": 0,
    "D": 1,
    "A": 2,
    "YES": 3,
    "NO": 4,
    "1X": 5,
    "12": 6,
    "X2": 7,
}


def aware(value):
    value = (
        datetime.fromisoformat(value)
        if isinstance(value, str)
        else value
    )

    if value.tzinfo is None:
        raise ValueError("Naive timestamp")

    return value


def local_date(value):
    return (
        aware(value)
        .astimezone(TZ)
        .date()
        .isoformat()
    )


def load_freeze(
    root=ROOT,
    m10_root=M10_ROOT,
    m12_root=M12_ROOT,
    m13_root=M13_ROOT,
    candidate_root=CANDIDATE_ROOT,
):
    root = Path(root)

    path = root / "prospective_freeze.json"
    side = root / "prospective_freeze.sha256"

    if not path.is_file() or not side.is_file():
        raise CommandError(
            "Cross-market v2 freeze missing"
        )

    digest = sha256(path)

    if side.read_text().split()[0] != digest:
        raise CommandError(
            "Cross-market v2 freeze hash mismatch"
        )

    freeze = json.loads(
        path.read_text()
    )

    expected_arms = {
        "A_BASE": {
            "markets": ["1X2", "BTTS"],
            "double_chance_score": None,
        },
        "B_DC_MARKET": {
            "markets": [
                "1X2",
                "BTTS",
                "DOUBLE_CHANCE",
            ],
            "double_chance_score": (
                "market_probability"
            ),
        },
        "C_DC_M15": {
            "markets": [
                "1X2",
                "BTTS",
                "DOUBLE_CHANCE",
            ],
            "double_chance_score": (
                "m15_probability"
            ),
        },
    }

    if (
        freeze.get("experiment") != EXPERIMENT
        or freeze.get("arms") != expected_arms
        or freeze.get("odds")
        != {
            "min_inclusive": 1.4,
            "max_exclusive": 2.5,
        }
        or freeze.get("cross_market_match_limit") != 1
        or freeze.get("ranking") != "highest_probability"
        or freeze.get("top_k") != list(TOP_K)
        or freeze.get("probability_floors") != list(FLOORS)
        or freeze.get("ev_floors") != list(EV_FLOORS)
        or freeze.get("timezone") != "Europe/Kyiv"
        or freeze.get("checkpoints")
        != [50, 100, 250, 500, 1000, 2000]
        or any(
            freeze.get(flag) is not True
            for flag in (
                "no_backfill",
                "no_model_training",
                "no_threshold_optimization",
                "no_product_publication",
            )
        )
    ):
        raise CommandError(
            "Cross-market v2 frozen policy mismatch"
        )

    pinned = {
        "m10r": (
            Path(m10_root)
            / "prospective_freeze.json"
        ),
        "m12": (
            Path(m12_root)
            / "prospective_policy_freeze.json"
        ),
        "m13u": (
            Path(m13_root)
            / "prospective_freeze.json"
        ),
        "m15": (
            M15_ROOT
            / "m15_prospective_freeze.json"
        ),
    }

    for name, path in pinned.items():
        ref = freeze[
            "source_freezes"
        ][name]

        if (
            Path(ref["path"]).resolve()
            != path.resolve()
            or sha256(path)
            != ref["sha256"]
        ):
            raise CommandError(
                f"Cross-market v2 source freeze mismatch: {name}"
            )

    m10, m10_hash = (
        load_prospective_freeze(
            m10_root,
            candidate_root,
        )
    )

    m12, m12_hash = load_m12_freeze(
        m12_root,
        m10_root,
        candidate_root,
    )

    m13, m13_hash = load_btts_freeze(
        m13_root
    )

    m15, m15_hash = load_m15_freeze()

    actual = {
        "m10r": m10_hash,
        "m12": m12_hash,
        "m13u": m13_hash,
        "m15": m15_hash,
    }

    for name, value in actual.items():
        if (
            value
            != freeze[
                "source_freezes"
            ][name]["sha256"]
        ):
            raise CommandError(
                f"Cross-market v2 source freeze changed: {name}"
            )

    return (
        freeze,
        digest,
        (
            m10,
            m10_hash,
            m12,
            m12_hash,
            m13,
            m13_hash,
            m15,
            m15_hash,
        ),
    )


def key(row):
    return (
        row["market"],
        int(row["match_id"]),
        row["outcome"],
    )


def source_name(row):
    if row["market"] == "1X2":
        return "m10r"
    if row["market"] == "BTTS":
        return "m13u"
    return "m15"


def source_rows(
    m10_rows,
    m13_rows,
    m15_rows,
    source_freezes,
    portfolio_freeze,
    now,
    settled_keys=(),
):
    (
        m10,
        m10_hash,
        m12,
        m12_hash,
        m13,
        m13_hash,
        m15,
        m15_hash,
    ) = source_freezes

    boundary = aware(
        portfolio_freeze["created_at"]
    )

    eligible_m10 = eligible_shadow_rows(
        m10_rows,
        m12,
        m12_hash,
    )

    checked_btts(
        m13_rows,
        m13_hash,
        m13["frozen_at"],
    )

    rows = []
    reasons = Counter()

    # ----------------
    # 1X2 / M10R
    # ----------------
    for item in eligible_m10:
        kickoff = aware(
            item["kickoff"]
        )
        frozen = aware(
            item["candidate_frozen_at"]
        )

        identity = (
            "1X2",
            int(item["match_id"]),
            item["outcome_key"],
        )

        if identity in settled_keys:
            reasons[
                "m10_already_settled"
            ] += 1
            continue

        if (
            kickoff <= boundary
            or kickoff <= now
            or frozen >= kickoff
        ):
            reasons[
                "m10_started_or_before_v2_freeze"
            ] += 1
            continue

        p = float(
            item["m10r_probability"]
        )
        odds = float(
            item["odds"]
        )

        if not (
            math.isfinite(p)
            and 0 <= p <= 1
            and 1.4 <= odds < 2.5
        ):
            raise CommandError(
                "Invalid frozen M10R score"
            )

        rows.append({
            "schema_version": 2,
            "experiment": EXPERIMENT,
            "market": "1X2",
            "match_id": int(
                item["match_id"]
            ),
            "kickoff": item["kickoff"],
            "outcome": item["outcome_key"],
            "frozen_odds": odds,

            "market_probability": float(
                item["market_probability"]
            ),
            "m10r_probability": p,
            "m13u_probability": None,
            "m15_probability": None,

            "source_freeze_sha256": (
                m10_hash
            ),
            "source_created_at": (
                item[
                    "candidate_frozen_at"
                ]
            ),
        })

    # ----------------
    # BTTS / M13U
    # ----------------
    for item in m13_rows:
        if item["band"] != "PRIMARY_140_250":
            reasons[
                "btts_shadow_band"
            ] += 1
            continue

        kickoff = aware(
            item["kickoff"]
        )
        scoring = aware(
            item["scoring_time"]
        )

        identity = (
            "BTTS",
            int(item["match_id"]),
            item["outcome"],
        )

        if identity in settled_keys:
            reasons[
                "btts_already_settled"
            ] += 1
            continue

        if (
            kickoff <= boundary
            or kickoff <= now
            or scoring >= kickoff
        ):
            reasons[
                "btts_started_or_before_v2_freeze"
            ] += 1
            continue

        p = float(
            item["m13u_probability"]
        )
        odds = float(
            item["median_odds"]
        )

        if not (
            math.isfinite(p)
            and 0 <= p <= 1
            and 1.4 <= odds < 2.5
        ):
            raise CommandError(
                "Invalid frozen M13U score"
            )

        rows.append({
            "schema_version": 2,
            "experiment": EXPERIMENT,
            "market": "BTTS",
            "match_id": int(
                item["match_id"]
            ),
            "kickoff": item["kickoff"],
            "outcome": item["outcome"],
            "frozen_odds": odds,

            "market_probability": float(
                item["market_probability"]
            ),
            "m10r_probability": None,
            "m13u_probability": p,
            "m15_probability": None,

            "source_freeze_sha256": (
                m13_hash
            ),
            "source_created_at": (
                item[
                    "candidate_created_at"
                ]
            ),
        })

    # ----------------
    # Double Chance
    # ----------------
    for item in m15_rows:
        if item["band"] != "PRIMARY":
            reasons[
                "dc_shadow_band"
            ] += 1
            continue

        if (
            item.get(
                "freeze_sha256"
            )
            != m15_hash
        ):
            raise CommandError(
                "M15 candidate freeze mismatch"
            )

        kickoff = aware(
            item["kickoff"]
        )
        scoring = aware(
            item["scoring_time"]
        )

        identity = (
            "DOUBLE_CHANCE",
            int(item["match_id"]),
            item["outcome"],
        )

        if identity in settled_keys:
            reasons[
                "dc_already_settled"
            ] += 1
            continue

        if (
            kickoff <= boundary
            or kickoff <= now
            or scoring >= kickoff
        ):
            reasons[
                "dc_started_or_before_v2_freeze"
            ] += 1
            continue

        odds = float(
            item["median_odds"]
        )

        market_p = float(
            item["market_probability"]
        )

        m15_p = float(
            item["m15_probability"]
        )

        if not (
            1.4 <= odds < 2.5
            and math.isfinite(
                market_p
            )
            and math.isfinite(
                m15_p
            )
            and 0 <= market_p <= 1
            and 0 <= m15_p <= 1
        ):
            raise CommandError(
                "Invalid frozen M15 DC score"
            )

        rows.append({
            "schema_version": 2,
            "experiment": EXPERIMENT,
            "market": "DOUBLE_CHANCE",
            "match_id": int(
                item["match_id"]
            ),
            "kickoff": item["kickoff"],
            "outcome": item["outcome"],
            "frozen_odds": odds,

            "market_probability": (
                market_p
            ),
            "m10r_probability": None,
            "m13u_probability": None,
            "m15_probability": m15_p,

            "source_freeze_sha256": (
                m15_hash
            ),
            "source_created_at": (
                item[
                    "candidate_created_at"
                ]
            ),
        })

    rows.sort(
        key=lambda row: (
            row["kickoff"],
            row["match_id"],
            MARKET_ORDER[
                row["market"]
            ],
            OUTCOME_ORDER[
                row["outcome"]
            ],
        )
    )

    return rows, dict(reasons)


def score(row, arm):
    market = row["market"]

    if arm == "A_BASE":
        if market == "DOUBLE_CHANCE":
            return None

    if market == "1X2":
        return float(
            row["m10r_probability"]
        )

    if market == "BTTS":
        return float(
            row["m13u_probability"]
        )

    if market == "DOUBLE_CHANCE":
        if arm == "B_DC_MARKET":
            return float(
                row[
                    "market_probability"
                ]
            )

        if arm == "C_DC_M15":
            return float(
                row[
                    "m15_probability"
                ]
            )

    return None


def score_ev(row, arm):
    p = score(row, arm)

    if p is None:
        return None

    return (
        p
        * float(
            row["frozen_odds"]
        )
        - 1.0
    )


def check_observed(
    rows,
    freeze,
    digest,
):
    seen = set()
    boundary = aware(
        freeze["created_at"]
    )

    for row in rows:
        identity = key(row)

        if (
            identity in seen
            or row.get(
                "portfolio_freeze_sha256"
            )
            != digest
        ):
            raise CommandError(
                "Duplicate/wrong-freeze v2 candidate"
            )

        seen.add(
            identity
        )

        source = source_name(
            row
        )

        if (
            row[
                "source_freeze_sha256"
            ]
            != freeze[
                "source_freezes"
            ][source]["sha256"]
        ):
            raise CommandError(
                "v2 candidate source freeze mismatch"
            )

        observed = aware(
            row[
                "portfolio_observed_at"
            ]
        )

        kickoff = aware(
            row["kickoff"]
        )

        if not (
            boundary
            <= observed
            < kickoff
        ):
            raise CommandError(
                "v2 candidate temporal guard failed"
            )

        if (
            aware(
                row[
                    "source_created_at"
                ]
            )
            >= kickoff
        ):
            raise CommandError(
                "v2 candidate source temporal guard failed"
            )

        odds = float(
            row["frozen_odds"]
        )

        if not (
            math.isfinite(
                odds
            )
            and 1.4 <= odds < 2.5
        ):
            raise CommandError(
                "v2 candidate odds guard failed"
            )

        for arm in ARMS:
            p = score(
                row,
                arm,
            )

            if p is None:
                continue

            if not (
                math.isfinite(p)
                and 0 <= p <= 1
            ):
                raise CommandError(
                    "v2 candidate probability guard failed"
                )

    return seen


def observe(
    root,
    existing,
    source,
    freeze,
    digest,
    now,
):
    seen = check_observed(
        existing,
        freeze,
        digest,
    )

    new = []

    for row in source:
        if key(row) in seen:
            continue

        new.append({
            **row,
            "portfolio_observed_at": (
                now.isoformat()
            ),
            "portfolio_freeze_sha256": (
                digest
            ),
        })

    check_observed(
        existing + new,
        freeze,
        digest,
    )

    append_jsonl(
        Path(root) / CANDIDATES,
        new,
    )

    return (
        existing + new,
        new,
    )


def candidate_rank(
    row,
    arm,
):
    return (
        -score(row, arm),
        -score_ev(row, arm),
        MARKET_ORDER[
            row["market"]
        ],
        OUTCOME_ORDER[
            row["outcome"]
        ],
    )


def daily_rank(
    row,
    arm,
):
    return (
        -score(row, arm),
        -score_ev(row, arm),
        int(row["match_id"]),
        MARKET_ORDER[
            row["market"]
        ],
        OUTCOME_ORDER[
            row["outcome"]
        ],
    )


def decisions(
    rows,
    arm,
    market=None,
):
    groups = defaultdict(
        list
    )

    for row in rows:
        if (
            market is not None
            and row["market"]
            != market
        ):
            continue

        if score(
            row,
            arm,
        ) is None:
            continue

        groups[
            int(
                row["match_id"]
            )
        ].append(
            row
        )

    return sorted(
        (
            min(
                items,
                key=lambda row: (
                    candidate_rank(
                        row,
                        arm,
                    )
                ),
            )
            for items in groups.values()
        ),
        key=lambda row: (
            row["kickoff"],
            row["match_id"],
        ),
    )


def by_day(
    rows,
    arm,
):
    output = defaultdict(
        list
    )

    for row in rows:
        output[
            local_date(
                row["kickoff"]
            )
        ].append(
            row
        )

    for day in output:
        output[
            day
        ].sort(
            key=lambda row: (
                daily_rank(
                    row,
                    arm,
                )
            )
        )

    return output


def policy_picks(
    rows,
    arm,
    policy,
):
    if policy.startswith(
        "TOP"
    ):
        return (
            rows[
                :int(
                    policy.removeprefix(
                        "TOP"
                    )
                )
            ],
            "TOP_K",
        )

    if policy.startswith(
        "P"
    ):
        floor = (
            int(
                policy.removeprefix(
                    "P"
                )
            )
            / 100
        )

        return (
            [
                row
                for row in rows
                if score(
                    row,
                    arm,
                )
                >= floor
            ],
            "PROBABILITY_FLOOR",
        )

    floor = (
        int(
            policy.removeprefix(
                "EV"
            )
        )
        / 100
    )

    return (
        [
            row
            for row in rows
            if score_ev(
                row,
                arm,
            )
            >= floor
        ],
        "EV_FLOOR",
    )


def inventory(
    rows,
    day,
    arm,
):
    markets = {
        market: {
            int(
                row["match_id"]
            )
            for row in rows
            if (
                row["market"]
                == market
                and local_date(
                    row["kickoff"]
                )
                == day
                and score(
                    row,
                    arm,
                )
                is not None
            )
        }
        for market in (
            "1X2",
            "BTTS",
            "DOUBLE_CHANCE",
        )
    }

    union = set().union(
        *markets.values()
    )

    return {
        "eligible_1x2_matches": len(
            markets["1X2"]
        ),
        "eligible_btts_matches": len(
            markets["BTTS"]
        ),
        "eligible_dc_matches": len(
            markets[
                "DOUBLE_CHANCE"
            ]
        ),
        "union_matches": len(
            union
        ),
        "one_pick_decisions": len(
            union
        ),
    }


def selection_rows(
    day,
    arm,
    policy,
    ranked,
    finalized_at,
    digest,
):
    picks, kind = policy_picks(
        ranked,
        arm,
        policy,
    )

    weakest = min(
        (
            score(
                row,
                arm,
            )
            for row in picks
        ),
        default=None,
    )

    result = []

    for i, row in enumerate(
        picks,
        1,
    ):
        p = score(
            row,
            arm,
        )

        result.append({
            "schema_version": 2,
            "experiment": EXPERIMENT,
            "arm": arm,
            "policy": policy,
            "policy_type": kind,

            "local_date": day,
            "local_weekday": (
                date.fromisoformat(
                    day
                ).strftime(
                    "%A"
                )
            ),

            "finalized_at": (
                finalized_at
            ),
            "rank_in_day": i,

            "match_id": (
                row["match_id"]
            ),
            "kickoff": (
                row["kickoff"]
            ),
            "market": (
                row["market"]
            ),
            "outcome": (
                row["outcome"]
            ),

            "frozen_odds": (
                row["frozen_odds"]
            ),

            "probability": p,
            "predicted_ev": (
                p
                * row["frozen_odds"]
                - 1.0
            ),

            "market_probability": (
                row[
                    "market_probability"
                ]
            ),
            "m10r_probability": (
                row[
                    "m10r_probability"
                ]
            ),
            "m13u_probability": (
                row[
                    "m13u_probability"
                ]
            ),
            "m15_probability": (
                row[
                    "m15_probability"
                ]
            ),

            "daily_available_union_matches": (
                len(
                    ranked
                )
            ),

            "daily_weakest_selected_probability": (
                weakest
            ),

            "source_freeze_sha256": (
                row[
                    "source_freeze_sha256"
                ]
            ),

            "portfolio_freeze_sha256": (
                digest
            ),
        })

    return result


def finalize(
    root,
    observed,
    freeze,
    digest,
    now,
):
    root = Path(root)

    days = read_jsonl(
        root / DAYS
    )

    selections = read_jsonl(
        root / SELECTIONS
    )

    today = date.fromisoformat(
        local_date(
            now
        )
    )

    first = date.fromisoformat(
        local_date(
            freeze[
                "created_at"
            ]
        )
    )

    markers = {
        row["local_date"]: row
        for row in days
    }

    if (
        len(markers)
        != len(days)
        or any(
            date.fromisoformat(
                day
            )
            >= today
            for day in markers
        )
    ):
        raise CommandError(
            "Invalid v2 finalized day ledger"
        )

    keys = [
        (
            row["arm"],
            row["policy"],
            row["local_date"],
            row["match_id"],
        )
        for row in selections
    ]

    if (
        len(set(keys))
        != len(keys)
        or any(
            row.get(
                "portfolio_freeze_sha256"
            )
            != digest
            for row in (
                days
                + selections
            )
        )
    ):
        raise CommandError(
            "Duplicate/wrong-freeze v2 selection"
        )

    ranked_by_arm = {
        arm: by_day(
            decisions(
                observed,
                arm,
            ),
            arm,
        )
        for arm in ARMS
    }

    new_days = []

    for marker in days:
        day = marker[
            "local_date"
        ]

        expected = []

        for arm in ARMS:
            ranked = (
                ranked_by_arm[
                    arm
                ].get(
                    day,
                    [],
                )
            )

            for policy in POLICIES:
                expected.extend(
                    selection_rows(
                        day,
                        arm,
                        policy,
                        ranked,
                        marker[
                            "finalized_at"
                        ],
                        digest,
                    )
                )

        present = [
            row
            for row in selections
            if row[
                "local_date"
            ]
            == day
        ]

        if present != expected:
            raise CommandError(
                "Finalized v2 portfolio day changed"
            )

    for offset in range(
        (
            today
            - first
        ).days
    ):
        day = (
            first
            + timedelta(
                days=offset
            )
        ).isoformat()

        if day in markers:
            continue

        present = [
            row
            for row in selections
            if row[
                "local_date"
            ]
            == day
        ]

        stamp = (
            present[0][
                "finalized_at"
            ]
            if present
            else now.isoformat()
        )

        records = []

        for arm in ARMS:
            ranked = (
                ranked_by_arm[
                    arm
                ].get(
                    day,
                    [],
                )
            )

            for policy in POLICIES:
                records.extend(
                    selection_rows(
                        day,
                        arm,
                        policy,
                        ranked,
                        stamp,
                        digest,
                    )
                )

        if (
            present
            and present
            != records
        ):
            raise CommandError(
                "Incomplete v2 portfolio day changed"
            )

        if not present:
            append_jsonl(
                root
                / SELECTIONS,
                records,
            )

            selections.extend(
                records
            )

        policy_counts = {
            arm: {
                policy: sum(
                    row["arm"]
                    == arm
                    and row["policy"]
                    == policy
                    for row in records
                )
                for policy in POLICIES
            }
            for arm in ARMS
        }

        marker = {
            "schema_version": 2,
            "experiment": EXPERIMENT,
            "local_date": day,
            "finalized_at": stamp,
            "local_weekday": (
                date.fromisoformat(
                    day
                ).strftime(
                    "%A"
                )
            ),
            "inventory": {
                arm: inventory(
                    observed,
                    day,
                    arm,
                )
                for arm in ARMS
            },
            "policy_counts": (
                policy_counts
            ),
            "portfolio_freeze_sha256": (
                digest
            ),
        }

        append_jsonl(
            root / DAYS,
            [marker],
        )

        days.append(
            marker
        )

        new_days.append(
            day
        )

    live_day = today.isoformat()

    arms = {}

    for arm in ARMS:
        ranked = (
            ranked_by_arm[
                arm
            ].get(
                live_day,
                [],
            )
        )

        details = {}

        for policy in POLICIES:
            picks, _ = policy_picks(
                ranked,
                arm,
                policy,
            )

            composition = Counter(
                row["market"]
                for row in picks
            )

            details[
                policy
            ] = {
                "n": len(
                    picks
                ),
                "one_x_two": (
                    composition[
                        "1X2"
                    ]
                ),
                "btts": (
                    composition[
                        "BTTS"
                    ]
                ),
                "double_chance": (
                    composition[
                        "DOUBLE_CHANCE"
                    ]
                ),
                "weakest_probability": (
                    min(
                        (
                            score(
                                row,
                                arm,
                            )
                            for row in picks
                        ),
                        default=None,
                    )
                ),
            }

        arms[arm] = {
            **inventory(
                observed,
                live_day,
                arm,
            ),
            "policies": details,
        }

    live = {
        "schema_version": 2,
        "experiment": EXPERIMENT,
        "status": (
            "LIVE_NOT_FINALIZED"
        ),
        "local_date": (
            live_day
        ),
        "arms": arms,
        "portfolio_freeze_sha256": (
            digest
        ),
    }

    temporary = root / (
        LIVE + ".tmp"
    )

    temporary.write_text(
        json.dumps(
            live,
            sort_keys=True,
            indent=2,
        )
        + "\n"
    )

    temporary.replace(
        root / LIVE
    )

    return (
        live,
        new_days,
        days,
        selections,
    )


def checkpoint(
    n,
    points=(
        50, 100, 250,
        500, 1000, 2000,
    ),
):
    next_point = next(
        (
            point
            for point in points
            if n < point
        ),
        None,
    )

    return {
        "next": next_point,
        "progress": (
            f"{n}/{next_point}"
            if next_point
            else "complete"
        ),
        "status": (
            "INSUFFICIENT PROSPECTIVE SAMPLE"
            if n < points[0]
            else "DESCRIPTIVE"
        ),
    }
