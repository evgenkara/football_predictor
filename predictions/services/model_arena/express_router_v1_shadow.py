from __future__ import annotations

import fcntl
import gzip
import itertools
import json
import os
from collections import Counter, defaultdict
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

from predictions.services.model_arena.express_router_v1 import (
    FREEZE_PATH,
    leg_eligible,
    sha256_file,
)


EXPECTED_FREEZE_SHA256 = (
    "b042f843345a0dd2909abdd1195bf290abeb66e7da50d3c701dd1b48a9cf9afb"
)

PAIRWISE_FREEZE_SHA256 = (
    "7ca9297340a55e14bec880f3e55dd34f331012c4ce09614bc1f59f59d70977e5"
)

PAIRWISE_DIR = Path(
    "artifacts/model_arena/unified_market_pairwise_v2"
)

PAIRWISE_FREEZE_PATH = (
    PAIRWISE_DIR / "prospective_freeze.json"
)

PAIRWISE_CANDIDATE_PATH = (
    PAIRWISE_DIR / "prospective_candidates.jsonl"
)

PAIRWISE_SETTLEMENT_PATH = (
    PAIRWISE_DIR / "prospective_settlements.jsonl"
)

MATRIX_PATH = Path(
    "artifacts/model_arena/"
    "candidate_matrix_v1/"
    "candidate_matrix.jsonl.gz"
)

ARTIFACT_DIR = Path(
    "artifacts/model_arena/express_router_v1"
)

LEG_PATH = (
    ARTIFACT_DIR / "prospective_leg_evaluations.jsonl"
)

EXPRESS_PATH = (
    ARTIFACT_DIR / "prospective_expresses.jsonl"
)

SETTLEMENT_PATH = (
    ARTIFACT_DIR / "prospective_settlements.jsonl"
)

REPORT_JSON_PATH = (
    ARTIFACT_DIR / "prospective_report.json"
)

REPORT_TXT_PATH = (
    ARTIFACT_DIR / "prospective_report.txt"
)

LOCK_PATH = (
    ARTIFACT_DIR / ".prospective.lock"
)

KYIV = ZoneInfo("Europe/Kyiv")

BUILDERS = {
    "PRIMARY_2LEG": 2,
    "SECONDARY_3LEG": 3,
}

LEG_CHECKPOINTS = (
    100,
    250,
    500,
)

EXPRESS_CHECKPOINTS = (
    25,
    50,
    100,
)


def parse_dt(value):
    if value in (None, "", "None"):
        return None

    return datetime.fromisoformat(
        str(value).replace(
            "Z",
            "+00:00",
        )
    )


def read_jsonl(path):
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


def append_jsonl(path, rows):
    if not rows:
        return

    path.parent.mkdir(
        parents=True,
        exist_ok=True,
    )

    with open(
        path,
        "a",
        encoding="utf-8",
    ) as out:
        for row in rows:
            out.write(
                json.dumps(
                    row,
                    ensure_ascii=False,
                    sort_keys=True,
                    separators=(",", ":"),
                )
                + "\n"
            )

        out.flush()
        os.fsync(
            out.fileno()
        )


def read_matrix():
    if not MATRIX_PATH.exists():
        raise RuntimeError(
            f"Candidate Matrix missing: {MATRIX_PATH}"
        )

    result = {}

    with gzip.open(
        MATRIX_PATH,
        "rt",
        encoding="utf-8",
    ) as f:
        for line in f:
            if not line.strip():
                continue

            row = json.loads(line)
            match_id = int(
                row["match_id"]
            )

            if match_id in result:
                raise RuntimeError(
                    f"duplicate matrix match_id={match_id}"
                )

            result[match_id] = row

    return result


def load_freeze():
    if not FREEZE_PATH.exists():
        raise RuntimeError(
            "Express Router v1 freeze missing"
        )

    actual = sha256_file(
        FREEZE_PATH
    )

    if actual != EXPECTED_FREEZE_SHA256:
        raise RuntimeError(
            "Express Router freeze SHA changed: "
            f"{actual}"
        )

    if not PAIRWISE_FREEZE_PATH.exists():
        raise RuntimeError(
            "Pairwise v2 freeze missing"
        )

    parent_actual = sha256_file(
        PAIRWISE_FREEZE_PATH
    )

    if (
        parent_actual
        != PAIRWISE_FREEZE_SHA256
    ):
        raise RuntimeError(
            "Pairwise v2 freeze SHA changed"
        )

    freeze = json.loads(
        FREEZE_PATH.read_text(
            encoding="utf-8"
        )
    )

    if (
        freeze.get("status")
        != "PROSPECTIVE_ONLY"
    ):
        raise RuntimeError(
            "invalid freeze status"
        )

    if freeze.get(
        "product_use"
    ) is not False:
        raise RuntimeError(
            "product_use contract changed"
        )

    if freeze.get(
        "threshold_tuning"
    ) is not False:
        raise RuntimeError(
            "threshold_tuning contract changed"
        )

    return freeze


def x1_price(
    matrix_row,
    outcome,
):
    if not matrix_row.get(
        "x1_available"
    ):
        raise ValueError(
            "1X2 unavailable"
        )

    expected = matrix_row.get(
        "x1_market_predicted_outcome"
    )

    if expected != outcome:
        raise ValueError(
            "1X2 selected outcome mismatch"
        )

    field = {
        "H":
            "x1_market_median_odds_home",
        "D":
            "x1_market_median_odds_draw",
        "A":
            "x1_market_median_odds_away",
    }.get(outcome)

    if field is None:
        raise ValueError(
            f"invalid outcome={outcome}"
        )

    odds = matrix_row.get(
        field
    )

    if odds is None:
        raise ValueError(
            "1X2 median odds missing"
        )

    odds = float(odds)

    if odds <= 1:
        raise ValueError(
            f"invalid odds={odds}"
        )

    return odds


def collect():
    from django.utils import timezone

    freeze = load_freeze()

    frozen_at = parse_dt(
        freeze["frozen_at"]
    )

    now = timezone.now()

    parents = read_jsonl(
        PAIRWISE_CANDIDATE_PATH
    )

    matrix = read_matrix()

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

        existing_legs = (
            read_jsonl(
                LEG_PATH
            )
        )

        evaluated_ids = {
            int(row["match_id"])
            for row in existing_legs
        }

        new_legs = []

        # -----------------------------------------------
        # Evaluate every new Pairwise decision.
        # Rejected decisions are preserved too.
        # -----------------------------------------------

        for parent in parents:
            counters[
                "parent_candidates"
            ] += 1

            match_id = int(
                parent["match_id"]
            )

            if match_id in evaluated_ids:
                counters[
                    "already_evaluated"
                ] += 1
                continue

            if (
                parent.get("freeze_sha256")
                != PAIRWISE_FREEZE_SHA256
            ):
                raise RuntimeError(
                    "Pairwise candidate freeze mismatch "
                    f"match={match_id}"
                )

            decision_asof = parse_dt(
                parent.get(
                    "decision_asof"
                )
            )

            kickoff = parse_dt(
                parent.get(
                    "kickoff"
                )
            )

            if (
                decision_asof is None
                or kickoff is None
            ):
                counters[
                    "missing_temporal"
                ] += 1
                continue

            # No backfill.
            if decision_asof <= frozen_at:
                counters[
                    "before_or_at_freeze"
                ] += 1
                continue

            if kickoff <= frozen_at:
                counters[
                    "kickoff_before_freeze"
                ] += 1
                continue

            if decision_asof >= kickoff:
                counters[
                    "temporal_failure"
                ] += 1
                continue

            state = matrix.get(
                match_id
            )

            if state is None:
                counters[
                    "missing_matrix"
                ] += 1
                continue

            goal_asof = parse_dt(
                state.get(
                    "feature_asof"
                )
            )

            x1_asof = parse_dt(
                state.get(
                    "x1_t24_captured_at"
                )
            )

            if (
                goal_asof
                != parse_dt(
                    parent.get(
                        "goal_state_asof"
                    )
                )
                or
                x1_asof
                != parse_dt(
                    parent.get(
                        "x1_state_asof"
                    )
                )
            ):
                counters[
                    "state_mismatch"
                ] += 1
                continue

            market = str(
                parent[
                    "selected_market"
                ]
            )

            outcome = str(
                parent[
                    "selected_outcome"
                ]
            )

            odds = None

            if market != "1X2":
                reason = (
                    "REJECT_MARKET"
                )
                eligible = False

            elif outcome not in {
                "H",
                "A",
            }:
                reason = (
                    "REJECT_SIDE"
                )
                eligible = False

            else:
                odds = x1_price(
                    state,
                    outcome,
                )

                eligible = leg_eligible(
                    selected_market=market,
                    selected_outcome=outcome,
                    odds=odds,
                )

                reason = (
                    "ELIGIBLE"
                    if eligible
                    else "REJECT_ODDS"
                )

            kyiv_date = (
                kickoff
                .astimezone(KYIV)
                .date()
                .isoformat()
            )

            row = {
                "schema_version": 1,
                "experiment":
                    "express_router_v1",

                "freeze_sha256":
                    EXPECTED_FREEZE_SHA256,

                "parent_selector":
                    "unified_market_pairwise_v2",

                "parent_selector_freeze_sha256":
                    PAIRWISE_FREEZE_SHA256,

                "match_id":
                    match_id,

                "kickoff":
                    kickoff.isoformat(),

                "kyiv_date":
                    kyiv_date,

                "decision_asof":
                    decision_asof.isoformat(),

                "selected_market":
                    market,

                "selected_outcome":
                    outcome,

                "selected_odds":
                    odds,

                "eligible":
                    bool(eligible),

                "reason":
                    reason,

                "evaluated_at":
                    now.isoformat(),
            }

            new_legs.append(
                row
            )

            evaluated_ids.add(
                match_id
            )

            counters[
                reason
            ] += 1

        append_jsonl(
            LEG_PATH,
            new_legs,
        )

        all_legs = (
            existing_legs
            + new_legs
        )

        eligible_legs = [
            row
            for row in all_legs
            if row.get(
                "eligible"
            )
        ]

        # -----------------------------------------------
        # Build each strategy at most once per Kyiv day.
        # FIRST CAUSAL OPPORTUNITY.
        # Once written, composition is immutable.
        # -----------------------------------------------

        existing_expresses = (
            read_jsonl(
                EXPRESS_PATH
            )
        )

        existing_keys = {
            (
                row["strategy"],
                row["kyiv_date"],
            )
            for row
            in existing_expresses
        }

        by_day = defaultdict(list)

        for leg in eligible_legs:
            by_day[
                leg["kyiv_date"]
            ].append(
                leg
            )

        new_expresses = []

        for day, day_legs in sorted(
            by_day.items()
        ):
            day_legs = sorted(
                day_legs,
                key=lambda row: (
                    parse_dt(
                        row["kickoff"]
                    ),
                    int(
                        row["match_id"]
                    ),
                ),
            )

            for strategy, size in (
                BUILDERS.items()
            ):
                key = (
                    strategy,
                    day,
                )

                if key in existing_keys:
                    continue

                if len(
                    day_legs
                ) < size:
                    continue

                chosen = None
                chosen_odds = None

                for combo in itertools.combinations(
                    day_legs,
                    size,
                ):
                    combined_odds = 1.0

                    for leg in combo:
                        combined_odds *= float(
                            leg[
                                "selected_odds"
                            ]
                        )

                    if (
                        combined_odds
                        < 1.40
                    ):
                        continue

                    earliest_kickoff = min(
                        parse_dt(
                            leg[
                                "kickoff"
                            ]
                        )
                        for leg in combo
                    )

                    # No retrospective construction.
                    if now >= earliest_kickoff:
                        counters[
                            f"{strategy}_first_combo_expired"
                        ] += 1

                        # Frozen chronological rule:
                        # do not skip to a later combo.
                        chosen = None
                        break

                    chosen = combo
                    chosen_odds = (
                        combined_odds
                    )
                    break

                if chosen is None:
                    continue

                express = {
                    "schema_version": 1,
                    "experiment":
                        "express_router_v1",

                    "freeze_sha256":
                        EXPECTED_FREEZE_SHA256,

                    "strategy":
                        strategy,

                    "kyiv_date":
                        day,

                    "leg_count":
                        size,

                    "combined_odds":
                        chosen_odds,

                    "built_at":
                        now.isoformat(),

                    "selection_policy":
                        (
                            "FIRST_CAUSAL_OPPORTUNITY_"
                            "KICKOFF_THEN_MATCH_ID"
                        ),

                    "legs": [
                        {
                            "match_id":
                                int(
                                    leg[
                                        "match_id"
                                    ]
                                ),

                            "kickoff":
                                leg[
                                    "kickoff"
                                ],

                            "decision_asof":
                                leg[
                                    "decision_asof"
                                ],

                            "selected_market":
                                leg[
                                    "selected_market"
                                ],

                            "selected_outcome":
                                leg[
                                    "selected_outcome"
                                ],

                            "odds":
                                float(
                                    leg[
                                        "selected_odds"
                                    ]
                                ),
                        }
                        for leg in chosen
                    ],
                }

                new_expresses.append(
                    express
                )

                existing_keys.add(
                    key
                )

                counters[
                    f"built_{strategy}"
                ] += 1

        append_jsonl(
            EXPRESS_PATH,
            new_expresses,
        )

    return {
        "parent_candidates":
            len(parents),

        "new_leg_evaluations":
            len(new_legs),

        "eligible_new":
            sum(
                row["eligible"]
                for row in new_legs
            ),

        "new_expresses":
            len(new_expresses),

        "reasons":
            dict(counters),
    }


def settle():
    from django.utils import timezone

    load_freeze()

    expresses = read_jsonl(
        EXPRESS_PATH
    )

    parent_settlements = {
        int(row["match_id"]):
            row
        for row in read_jsonl(
            PAIRWISE_SETTLEMENT_PATH
        )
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

        existing_rows = read_jsonl(
            SETTLEMENT_PATH
        )

        existing_keys = {
            (
                row["strategy"],
                row["kyiv_date"],
            )
            for row in existing_rows
        }

        new_rows = []

        for express in expresses:
            key = (
                express["strategy"],
                express["kyiv_date"],
            )

            if key in existing_keys:
                counters[
                    "already_settled"
                ] += 1
                continue

            leg_results = []
            pending = False
            void = False

            for leg in express[
                "legs"
            ]:
                match_id = int(
                    leg["match_id"]
                )

                parent = (
                    parent_settlements.get(
                        match_id
                    )
                )

                if parent is None:
                    pending = True
                    break

                settlement_type = (
                    parent.get(
                        "settlement_type"
                    )
                )

                if (
                    settlement_type
                    == "VOID"
                ):
                    void = True

                elif (
                    settlement_type
                    != "FINISHED"
                ):
                    pending = True
                    break

                leg_results.append({
                    "match_id":
                        match_id,

                    "settlement_type":
                        settlement_type,

                    "hit":
                        (
                            bool(
                                parent[
                                    "hit_selected"
                                ]
                            )
                            if settlement_type
                            == "FINISHED"
                            else None
                        ),
                })

            if pending:
                counters[
                    "pending"
                ] += 1
                continue

            if void:
                row = {
                    "schema_version": 1,
                    "experiment":
                        "express_router_v1",

                    "freeze_sha256":
                        EXPECTED_FREEZE_SHA256,

                    "strategy":
                        express[
                            "strategy"
                        ],

                    "kyiv_date":
                        express[
                            "kyiv_date"
                        ],

                    "settlement_type":
                        "VOID",

                    "combined_odds":
                        express[
                            "combined_odds"
                        ],

                    "legs":
                        leg_results,

                    "settled_at":
                        timezone.now().isoformat(),
                }

                new_rows.append(
                    row
                )

                existing_keys.add(
                    key
                )

                counters[
                    "void"
                ] += 1
                continue

            hit = all(
                leg["hit"]
                for leg
                in leg_results
            )

            combined_odds = float(
                express[
                    "combined_odds"
                ]
            )

            profit = (
                combined_odds - 1.0
                if hit
                else -1.0
            )

            row = {
                "schema_version": 1,
                "experiment":
                    "express_router_v1",

                "freeze_sha256":
                    EXPECTED_FREEZE_SHA256,

                "strategy":
                    express[
                        "strategy"
                    ],

                "kyiv_date":
                    express[
                        "kyiv_date"
                    ],

                "settlement_type":
                    "FINISHED",

                "combined_odds":
                    combined_odds,

                "hit":
                    bool(hit),

                "profit":
                    profit,

                "legs":
                    leg_results,

                "settled_at":
                    timezone.now().isoformat(),
            }

            new_rows.append(
                row
            )

            existing_keys.add(
                key
            )

            counters[
                "finished"
            ] += 1

        append_jsonl(
            SETTLEMENT_PATH,
            new_rows,
        )

    return {
        "expresses":
            len(expresses),

        "new_settlements":
            len(new_rows),

        **dict(counters),
    }


def performance(rows):
    if not rows:
        return {
            "n": 0,
            "wins": 0,
            "hit_rate": None,
            "avg_odds": None,
            "profit": 0.0,
            "roi": None,
        }

    n = len(rows)

    wins = sum(
        bool(row["hit"])
        for row in rows
    )

    profit = sum(
        float(row["profit"])
        for row in rows
    )

    avg_odds = (
        sum(
            float(
                row[
                    "combined_odds"
                ]
            )
            for row in rows
        )
        / n
    )

    return {
        "n":
            n,

        "wins":
            wins,

        "hit_rate":
            wins / n,

        "avg_odds":
            avg_odds,

        "profit":
            profit,

        "roi":
            profit / n,
    }


def report():
    load_freeze()

    legs = read_jsonl(
        LEG_PATH
    )

    expresses = read_jsonl(
        EXPRESS_PATH
    )

    settlements = read_jsonl(
        SETTLEMENT_PATH
    )

    eligible = [
        row
        for row in legs
        if row.get("eligible")
    ]

    parent_settlements = {
        int(row["match_id"]):
            row
        for row in read_jsonl(
            PAIRWISE_SETTLEMENT_PATH
        )
        if row.get(
            "settlement_type"
        ) == "FINISHED"
    }

    eligible_settled = [
        row
        for row in eligible
        if int(
            row["match_id"]
        ) in parent_settlements
    ]

    leg_wins = sum(
        bool(
            parent_settlements[
                int(row["match_id"])
            ][
                "hit_selected"
            ]
        )
        for row in eligible_settled
    )

    leg_profit = sum(
        (
            float(
                row[
                    "selected_odds"
                ]
            )
            - 1.0
        )
        if parent_settlements[
            int(row["match_id"])
        ][
            "hit_selected"
        ]
        else -1.0
        for row in eligible_settled
    )

    leg_n = len(
        eligible_settled
    )

    leg_metrics = {
        "n":
            leg_n,

        "wins":
            leg_wins,

        "accuracy":
            (
                leg_wins / leg_n
                if leg_n
                else None
            ),

        "profit":
            leg_profit,

        "roi":
            (
                leg_profit / leg_n
                if leg_n
                else None
            ),
    }

    finished = [
        row
        for row in settlements
        if row.get(
            "settlement_type"
        ) == "FINISHED"
    ]

    by_strategy = {}

    for strategy in BUILDERS:
        subset = [
            row
            for row in finished
            if row[
                "strategy"
            ] == strategy
        ]

        by_strategy[
            strategy
        ] = performance(
            subset
        )

    payload = {
        "schema_version": 1,

        "experiment":
            "express_router_v1",

        "freeze_sha256":
            EXPECTED_FREEZE_SHA256,

        "leg_evaluations":
            len(legs),

        "eligible_legs":
            len(eligible),

        "leg_coverage":
            (
                len(eligible)
                / len(legs)
                if legs
                else None
            ),

        "eligible_leg_performance":
            leg_metrics,

        "expresses":
            len(expresses),

        "settlements":
            len(settlements),

        "strategies":
            by_strategy,

        "contract":
            (
                "PROSPECTIVE ONLY / "
                "NO PRODUCT USE / "
                "NO THRESHOLD TUNING / "
                "NO AUTO PROMOTION"
            ),
    }

    def pct(value):
        if value is None:
            return "n/a"

        return (
            f"{value:.2%}"
        )

    def num(value):
        if value is None:
            return "n/a"

        return (
            f"{value:.3f}"
        )

    lines = [
        (
            "MAGICSCORE EXPRESS ROUTER v1 "
            "— PROSPECTIVE"
        ),
        "=" * 100,
        "",
        "LEG ROUTER",
        (
            f"Evaluated: {len(legs)}"
        ),
        (
            f"Eligible:  {len(eligible)}"
        ),
        (
            "Coverage:  "
            + (
                pct(
                    len(eligible)
                    / len(legs)
                )
                if legs
                else "n/a"
            )
        ),
        (
            f"Settled eligible: "
            f"{leg_metrics['n']}"
        ),
        (
            f"ACC={pct(leg_metrics['accuracy'])} "
            f"PROFIT={leg_metrics['profit']:+.2f} "
            f"ROI={pct(leg_metrics['roi'])}"
        ),
        "",
        "EXPRESS STRATEGIES",
    ]

    for strategy in (
        "PRIMARY_2LEG",
        "SECONDARY_3LEG",
    ):
        x = by_strategy[
            strategy
        ]

        lines.append(
            f"{strategy:<16} "
            f"N={x['n']:<4} "
            f"HIT={pct(x['hit_rate'])} "
            f"ODDS={num(x['avg_odds'])} "
            f"PROFIT={x['profit']:+.2f} "
            f"ROI={pct(x['roi'])}"
        )

    lines.extend([
        "",
        "CHECKPOINTS",
    ])

    for cp in (
        EXPRESS_CHECKPOINTS
    ):
        n2 = by_strategy[
            "PRIMARY_2LEG"
        ]["n"]

        lines.append(
            f"PRIMARY N={cp}: "
            f"{n2}/{cp} "
            + (
                "REACHED"
                if n2 >= cp
                else "COLLECTING"
            )
        )

    for cp in (
        LEG_CHECKPOINTS
    ):
        lines.append(
            f"LEGS N={cp}: "
            f"{leg_n}/{cp} "
            + (
                "REACHED"
                if leg_n >= cp
                else "COLLECTING"
            )
        )

    lines.extend([
        "",
        (
            "PROSPECTIVE ONLY / "
            "NO PRODUCT USE / "
            "NO THRESHOLD TUNING / "
            "NO AUTO PROMOTION"
        ),
    ])

    text = (
        "\n".join(lines)
        + "\n"
    )

    REPORT_JSON_PATH.write_text(
        json.dumps(
            payload,
            indent=2,
            ensure_ascii=False,
            sort_keys=True,
        )
        + "\n",
        encoding="utf-8",
    )

    REPORT_TXT_PATH.write_text(
        text,
        encoding="utf-8",
    )

    return payload, text
