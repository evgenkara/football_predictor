from __future__ import annotations

import fcntl
import gzip
import json
import os
from collections import Counter
from datetime import datetime
from pathlib import Path

from predictions.services.model_arena.value_router_v1 import (
    FREEZE_PATH,
    route,
    sha256_file,
)


EXPECTED_FREEZE_SHA256 = (
    "aa6e6c9fd1cedc2d0016b27fe1a31e7a6fab10472bec41a312fada558783ef9a"
)

PAIRWISE_FREEZE_SHA256 = (
    "7ca9297340a55e14bec880f3e55dd34f331012c4ce09614bc1f59f59d70977e5"
)

ARTIFACT_DIR = Path(
    "artifacts/model_arena/value_router_v1"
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
    "artifacts/model_arena/candidate_matrix_v1/"
    "candidate_matrix.jsonl.gz"
)

CANDIDATE_PATH = (
    ARTIFACT_DIR / "prospective_candidates.jsonl"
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

CHECKPOINTS = (50, 100, 250)


def parse_dt(value):
    if value is None:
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


def read_matrix():
    if not MATRIX_PATH.exists():
        raise RuntimeError(
            f"Candidate Matrix missing: "
            f"{MATRIX_PATH}"
        )

    with gzip.open(
        MATRIX_PATH,
        "rt",
        encoding="utf-8",
    ) as f:
        rows = [
            json.loads(line)
            for line in f
            if line.strip()
        ]

    result = {}

    for row in rows:
        match_id = int(
            row["match_id"]
        )

        if match_id in result:
            raise RuntimeError(
                f"duplicate matrix match_id="
                f"{match_id}"
            )

        result[match_id] = row

    return result


def load_freeze():
    if not FREEZE_PATH.exists():
        raise RuntimeError(
            "Value Router v1 freeze missing"
        )

    actual = sha256_file(
        FREEZE_PATH
    )

    if actual != EXPECTED_FREEZE_SHA256:
        raise RuntimeError(
            "Value Router v1 freeze SHA changed: "
            f"{actual}"
        )

    if not PAIRWISE_FREEZE_PATH.exists():
        raise RuntimeError(
            "Pairwise v2 freeze missing"
        )

    parent_actual = sha256_file(
        PAIRWISE_FREEZE_PATH
    )

    if parent_actual != PAIRWISE_FREEZE_SHA256:
        raise RuntimeError(
            "Pairwise v2 freeze SHA changed: "
            f"{parent_actual}"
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
            "invalid Value Router freeze status"
        )

    if (
        freeze.get("product_use")
        is not False
    ):
        raise RuntimeError(
            "product_use contract changed"
        )

    if (
        freeze.get("automatic_promotion")
        is not False
    ):
        raise RuntimeError(
            "automatic_promotion contract changed"
        )

    if (
        freeze.get("threshold_tuning")
        is not False
    ):
        raise RuntimeError(
            "threshold_tuning contract changed"
        )

    if (
        freeze.get(
            "parent_selector_freeze_sha256"
        )
        != PAIRWISE_FREEZE_SHA256
    ):
        raise RuntimeError(
            "parent selector freeze mismatch"
        )

    return freeze


def price_from_matrix(
    row,
    market,
    outcome,
):
    if market == "1X2":
        if not row.get(
            "x1_available"
        ):
            raise ValueError(
                "1X2 unavailable"
            )

        expected = row.get(
            "x1_market_predicted_outcome"
        )

        if expected != outcome:
            raise ValueError(
                "1X2 outcome mismatch"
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
                f"invalid 1X2 outcome={outcome}"
            )

        odds = row.get(field)
        books = row.get(
            "x1_bookmaker_count"
        )

    elif market == "OU25":
        expected = row.get(
            "ou25_selected_side"
        )

        if expected != outcome:
            raise ValueError(
                "OU25 outcome mismatch"
            )

        field = {
            "OVER":
                "ou25_odds_over",
            "UNDER":
                "ou25_odds_under",
        }.get(outcome)

        if field is None:
            raise ValueError(
                f"invalid OU25 outcome="
                f"{outcome}"
            )

        odds = row.get(field)
        books = row.get(
            "ou25_bookmaker_count"
        )

    elif market == "BTTS":
        expected = row.get(
            "btts_selected_side"
        )

        if expected != outcome:
            raise ValueError(
                "BTTS outcome mismatch"
            )

        field = {
            "YES":
                "btts_odds_yes",
            "NO":
                "btts_odds_no",
        }.get(outcome)

        if field is None:
            raise ValueError(
                f"invalid BTTS outcome="
                f"{outcome}"
            )

        odds = row.get(field)
        books = row.get(
            "btts_bookmaker_count"
        )

    else:
        raise ValueError(
            f"unknown market={market}"
        )

    if odds is None:
        raise ValueError(
            "selected odds missing"
        )

    odds = float(odds)

    if odds <= 1.0:
        raise ValueError(
            f"invalid odds={odds}"
        )

    return odds, (
        int(books)
        if books is not None
        else None
    )


def rule_name(
    market,
    outcome,
    odds,
):
    if (
        market == "1X2"
        and outcome == "H"
        and 1.40 <= odds < 1.60
    ):
        return (
            "PRIMARY_SINGLE_1X2_HOME"
        )

    if (
        market == "BTTS"
        and outcome == "YES"
        and 1.40 <= odds < 1.60
    ):
        return (
            "PRIMARY_SINGLE_BTTS_YES"
        )

    return "DEFAULT_NO_PICK"


def collect():
    freeze = load_freeze()

    frozen_at = parse_dt(
        freeze["frozen_at"]
    )

    pairwise = read_jsonl(
        PAIRWISE_CANDIDATE_PATH
    )

    matrix = read_matrix()

    ARTIFACT_DIR.mkdir(
        parents=True,
        exist_ok=True,
    )

    counters = Counter()
    new_rows = []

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
            CANDIDATE_PATH
        )

        existing = {
            int(row["match_id"])
            for row in existing_rows
        }

        existing_before = len(
            existing
        )

        for parent in pairwise:
            counters[
                "parent_candidates"
            ] += 1

            match_id = int(
                parent["match_id"]
            )

            if match_id in existing:
                counters[
                    "already_collected"
                ] += 1
                continue

            if (
                parent.get("freeze_sha256")
                != PAIRWISE_FREEZE_SHA256
            ):
                raise RuntimeError(
                    "Pairwise candidate freeze "
                    f"mismatch match={match_id}"
                )

            decision_asof = parse_dt(
                parent.get(
                    "decision_asof"
                )
            )

            kickoff = parse_dt(
                parent.get("kickoff")
            )

            if (
                decision_asof is None
                or kickoff is None
            ):
                counters[
                    "missing_temporal_fields"
                ] += 1
                continue

            # Value Router gets absolutely
            # no historical backfill.
            if decision_asof <= frozen_at:
                counters[
                    "before_or_at_freeze"
                ] += 1
                continue

            if kickoff <= frozen_at:
                counters[
                    "kickoff_before_or_at_freeze"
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

            parent_goal_asof = parse_dt(
                parent.get(
                    "goal_state_asof"
                )
            )

            parent_x1_asof = parse_dt(
                parent.get(
                    "x1_state_asof"
                )
            )

            if (
                goal_asof
                != parent_goal_asof
                or x1_asof
                != parent_x1_asof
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

            try:
                odds, bookmaker_count = (
                    price_from_matrix(
                        state,
                        market,
                        outcome,
                    )
                )
            except ValueError:
                counters[
                    "price_failure"
                ] += 1
                raise

            decision = route(
                selected_market=market,
                selected_outcome=outcome,
                odds=odds,
            )

            candidate = {
                "schema_version": 1,
                "experiment":
                    "value_router_v1",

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

                "decision_asof":
                    decision_asof.isoformat(),

                "goal_state_asof":
                    parent_goal_asof.isoformat(),

                "x1_state_asof":
                    parent_x1_asof.isoformat(),

                "selected_market":
                    market,

                "selected_outcome":
                    outcome,

                "selected_odds":
                    odds,

                "bookmaker_count":
                    bookmaker_count,

                "pairwise_rank_score":
                    parent.get(
                        "rank_score"
                    ),

                "pairwise_rank_margin":
                    parent.get(
                        "rank_margin"
                    ),

                "value_decision":
                    decision,

                "rule_name":
                    rule_name(
                        market,
                        outcome,
                        odds,
                    ),

                "bet_eligible":
                    decision
                    == "PRIMARY_SINGLE",
            }

            new_rows.append(
                candidate
            )

            existing.add(
                match_id
            )

        if new_rows:
            with open(
                CANDIDATE_PATH,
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

    decisions = Counter(
        row["value_decision"]
        for row in new_rows
    )

    rules = Counter(
        row["rule_name"]
        for row in new_rows
    )

    return {
        "parent_candidates":
            len(pairwise),

        "existing":
            existing_before,

        "new":
            len(new_rows),

        "decisions_new":
            dict(decisions),

        "rules_new":
            dict(rules),

        "reasons":
            dict(counters),
    }


def settle():
    load_freeze()

    candidates = read_jsonl(
        CANDIDATE_PATH
    )

    parent_settlements = {
        int(row["match_id"]): row
        for row in read_jsonl(
            PAIRWISE_SETTLEMENT_PATH
        )
    }

    ARTIFACT_DIR.mkdir(
        parents=True,
        exist_ok=True,
    )

    counters = Counter()
    new_rows = []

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

        existing = {
            int(row["match_id"])
            for row in existing_rows
        }

        existing_before = len(
            existing
        )

        for candidate in candidates:
            match_id = int(
                candidate["match_id"]
            )

            if match_id in existing:
                counters[
                    "already_settled"
                ] += 1
                continue

            parent = (
                parent_settlements.get(
                    match_id
                )
            )

            if parent is None:
                counters[
                    "pending_parent"
                ] += 1
                continue

            if (
                parent.get("freeze_sha256")
                != PAIRWISE_FREEZE_SHA256
            ):
                raise RuntimeError(
                    "parent settlement freeze "
                    f"mismatch match={match_id}"
                )

            settlement_type = (
                parent.get(
                    "settlement_type"
                )
            )

            if settlement_type == "VOID":
                settlement = {
                    "schema_version": 1,
                    "experiment":
                        "value_router_v1",

                    "freeze_sha256":
                        EXPECTED_FREEZE_SHA256,

                    "match_id":
                        match_id,

                    "settlement_type":
                        "VOID",

                    "value_decision":
                        candidate[
                            "value_decision"
                        ],

                    "selected_market":
                        candidate[
                            "selected_market"
                        ],

                    "selected_outcome":
                        candidate[
                            "selected_outcome"
                        ],

                    "selected_odds":
                        candidate[
                            "selected_odds"
                        ],

                    "parent_status":
                        parent.get(
                            "status"
                        ),

                    "parent_settled_at":
                        parent.get(
                            "settled_at"
                        ),
                }

                new_rows.append(
                    settlement
                )

                existing.add(
                    match_id
                )

                counters["void"] += 1
                continue

            if (
                settlement_type
                != "FINISHED"
            ):
                counters[
                    "unknown_parent_type"
                ] += 1
                continue

            hit_selected = bool(
                parent[
                    "hit_selected"
                ]
            )

            odds = float(
                candidate[
                    "selected_odds"
                ]
            )

            counterfactual_profit = (
                odds - 1.0
                if hit_selected
                else -1.0
            )

            bet_eligible = bool(
                candidate[
                    "bet_eligible"
                ]
            )

            realized_profit = (
                counterfactual_profit
                if bet_eligible
                else 0.0
            )

            settlement = {
                "schema_version": 1,
                "experiment":
                    "value_router_v1",

                "freeze_sha256":
                    EXPECTED_FREEZE_SHA256,

                "match_id":
                    match_id,

                "settlement_type":
                    "FINISHED",

                "selected_market":
                    candidate[
                        "selected_market"
                    ],

                "selected_outcome":
                    candidate[
                        "selected_outcome"
                    ],

                "selected_odds":
                    odds,

                "value_decision":
                    candidate[
                        "value_decision"
                    ],

                "rule_name":
                    candidate[
                        "rule_name"
                    ],

                "bet_eligible":
                    bet_eligible,

                "hit_selected":
                    hit_selected,

                # Used to evaluate the rejected pool too.
                "counterfactual_profit":
                    counterfactual_profit,

                # Actual frozen Value Router strategy.
                "realized_profit":
                    realized_profit,

                "actual_1x2":
                    parent.get(
                        "actual_1x2"
                    ),

                "actual_ou25":
                    parent.get(
                        "actual_ou25"
                    ),

                "actual_btts":
                    parent.get(
                        "actual_btts"
                    ),

                "parent_settled_at":
                    parent.get(
                        "settled_at"
                    ),
            }

            new_rows.append(
                settlement
            )

            existing.add(
                match_id
            )

            counters[
                "finished"
            ] += 1

        if new_rows:
            with open(
                SETTLEMENT_PATH,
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
        "candidates":
            len(candidates),

        "existing_settlements":
            existing_before,

        "new_settlements":
            len(new_rows),

        **dict(counters),
    }


def performance(rows):
    if not rows:
        return {
            "n": 0,
            "wins": 0,
            "accuracy": None,
            "avg_odds": None,
            "profit": 0.0,
            "roi": None,
        }

    n = len(rows)

    wins = sum(
        bool(row["hit_selected"])
        for row in rows
    )

    odds = [
        float(
            row["selected_odds"]
        )
        for row in rows
    ]

    profit = sum(
        float(
            row[
                "counterfactual_profit"
            ]
        )
        for row in rows
    )

    return {
        "n":
            n,

        "wins":
            wins,

        "accuracy":
            wins / n,

        "avg_odds":
            sum(odds) / n,

        "profit":
            profit,

        "roi":
            profit / n,
    }


def format_metric(value):
    if value is None:
        return "n/a"

    return f"{value:.4f}"


def format_pct(value):
    if value is None:
        return "n/a"

    return f"{value:.2%}"


def report():
    freeze = load_freeze()

    candidates = read_jsonl(
        CANDIDATE_PATH
    )

    settlements = read_jsonl(
        SETTLEMENT_PATH
    )

    finished = [
        row
        for row in settlements
        if row.get(
            "settlement_type"
        ) == "FINISHED"
    ]

    void = [
        row
        for row in settlements
        if row.get(
            "settlement_type"
        ) == "VOID"
    ]

    settled_ids = {
        int(row["match_id"])
        for row in settlements
    }

    pending = [
        row
        for row in candidates
        if int(
            row["match_id"]
        ) not in settled_ids
    ]

    primary_candidates = [
        row
        for row in candidates
        if row.get(
            "value_decision"
        ) == "PRIMARY_SINGLE"
    ]

    no_pick_candidates = [
        row
        for row in candidates
        if row.get(
            "value_decision"
        ) == "NO_PICK"
    ]

    primary_finished = [
        row
        for row in finished
        if row.get(
            "value_decision"
        ) == "PRIMARY_SINGLE"
    ]

    no_pick_finished = [
        row
        for row in finished
        if row.get(
            "value_decision"
        ) == "NO_PICK"
    ]

    primary_perf = performance(
        primary_finished
    )

    rejected_perf = performance(
        no_pick_finished
    )

    by_market = {}

    for market in (
        "1X2",
        "OU25",
        "BTTS",
    ):
        subset = [
            row
            for row in primary_finished
            if row.get(
                "selected_market"
            ) == market
        ]

        by_market[market] = (
            performance(subset)
        )

    checkpoints = {}

    n_primary_finished = (
        len(primary_finished)
    )

    for checkpoint in CHECKPOINTS:
        checkpoints[
            str(checkpoint)
        ] = {
            "settled_primary":
                n_primary_finished,

            "target":
                checkpoint,

            "reached":
                n_primary_finished
                >= checkpoint,

            "status":
                (
                    "REACHED_DESCRIPTIVE_ONLY"
                    if n_primary_finished
                    >= checkpoint
                    else "COLLECTING"
                ),
        }

    payload = {
        "schema_version": 1,
        "experiment":
            "value_router_v1",

        "freeze_sha256":
            EXPECTED_FREEZE_SHA256,

        "frozen_at":
            freeze["frozen_at"],

        "candidates":
            len(candidates),

        "primary_single_candidates":
            len(primary_candidates),

        "no_pick_candidates":
            len(no_pick_candidates),

        "finished":
            len(finished),

        "void":
            len(void),

        "pending":
            len(pending),

        "candidate_coverage":
            (
                len(primary_candidates)
                / len(candidates)
                if candidates
                else None
            ),

        "primary_single":
            primary_perf,

        "no_pick_counterfactual":
            rejected_perf,

        "primary_by_market":
            by_market,

        "checkpoints":
            checkpoints,

        "contract": (
            "PROSPECTIVE ONLY / "
            "NO PRODUCT USE / "
            "NO THRESHOLD TUNING / "
            "NO AUTO PROMOTION"
        ),
    }

    lines = [
        (
            "MAGICSCORE VALUE ROUTER v1 "
            "— PROSPECTIVE"
        ),
        "=" * 100,
        "",
        f"Freeze: {freeze['frozen_at']}",
        (
            "SHA256: "
            f"{EXPECTED_FREEZE_SHA256}"
        ),
        "",
        "POPULATION",
        (
            f"Candidates:       "
            f"{len(candidates)}"
        ),
        (
            f"PRIMARY_SINGLE:  "
            f"{len(primary_candidates)}"
        ),
        (
            f"NO_PICK:         "
            f"{len(no_pick_candidates)}"
        ),
        (
            "Coverage:        "
            + (
                "n/a"
                if not candidates
                else (
                    f"{len(primary_candidates) / len(candidates):.2%}"
                )
            )
        ),
        (
            f"Finished / Void / Pending: "
            f"{len(finished)} / "
            f"{len(void)} / "
            f"{len(pending)}"
        ),
        "",
        "PRIMARY_SINGLE — ACTUAL STRATEGY",
        (
            f"N={primary_perf['n']} "
            f"ACC={format_pct(primary_perf['accuracy'])} "
            f"AVGODDS={format_metric(primary_perf['avg_odds'])} "
            f"PROFIT={primary_perf['profit']:+.2f} "
            f"ROI={format_pct(primary_perf['roi'])}"
        ),
        "",
        "NO_PICK — COUNTERFACTUAL CONTROL",
        (
            f"N={rejected_perf['n']} "
            f"ACC={format_pct(rejected_perf['accuracy'])} "
            f"AVGODDS={format_metric(rejected_perf['avg_odds'])} "
            f"PROFIT={rejected_perf['profit']:+.2f} "
            f"ROI={format_pct(rejected_perf['roi'])}"
        ),
        "",
        "PRIMARY_SINGLE BY MARKET",
    ]

    for market in (
        "1X2",
        "OU25",
        "BTTS",
    ):
        x = by_market[market]

        lines.append(
            f"{market:<5} "
            f"N={x['n']:<4} "
            f"ACC={format_pct(x['accuracy'])} "
            f"ODDS={format_metric(x['avg_odds'])} "
            f"PROFIT={x['profit']:+.2f} "
            f"ROI={format_pct(x['roi'])}"
        )

    lines.extend([
        "",
        "CHECKPOINTS",
    ])

    for checkpoint in CHECKPOINTS:
        cp = checkpoints[
            str(checkpoint)
        ]

        lines.append(
            f"N={checkpoint}: "
            f"{cp['settled_primary']}/"
            f"{checkpoint} "
            f"{cp['status']}"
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

    text = "\n".join(
        lines
    ) + "\n"

    ARTIFACT_DIR.mkdir(
        parents=True,
        exist_ok=True,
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
