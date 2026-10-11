from __future__ import annotations

import fcntl
import json
import os
from collections import Counter
from datetime import datetime
from pathlib import Path

import gzip
import joblib

from predictions.services.model_arena.unified_market_pairwise_v2 import (
    FREEZE_PATH,
    MODEL_PATH,
    SOURCE,
    TRAINING_ROWS_PATH,
    predict_matrix_row,
    sha256_file,
)


EXPECTED_FREEZE_SHA256 = (
    "7ca9297340a55e14bec880f3e55dd34f331012c4ce09614bc1f59f59d70977e5"
)

ARTIFACT_DIR = Path(
    "artifacts/model_arena/"
    "unified_market_pairwise_v2"
)

MATRIX_PATH = Path(
    "artifacts/model_arena/"
    "candidate_matrix_v1/"
    "candidate_matrix.jsonl.gz"
)

CANDIDATE_PATH = (
    ARTIFACT_DIR
    / "prospective_candidates.jsonl"
)

LOCK_PATH = (
    ARTIFACT_DIR
    / ".prospective.lock"
)


def parse_dt(value):
    if value is None:
        return None

    return datetime.fromisoformat(
        str(value).replace(
            "Z",
            "+00:00",
        )
    )


def load_freeze():
    if not FREEZE_PATH.exists():
        raise RuntimeError(
            "Pairwise v2 freeze missing"
        )

    actual_freeze_sha = (
        sha256_file(
            FREEZE_PATH
        )
    )

    if actual_freeze_sha != (
        EXPECTED_FREEZE_SHA256
    ):
        raise RuntimeError(
            "Pairwise v2 freeze SHA changed: "
            f"{actual_freeze_sha}"
        )

    freeze = json.loads(
        FREEZE_PATH.read_text(
            encoding="utf-8"
        )
    )

    checks = {
        "source":
            (
                SOURCE,
                freeze[
                    "source_sha256"
                ],
            ),
        "training":
            (
                TRAINING_ROWS_PATH,
                freeze[
                    "training_rows_sha256"
                ],
            ),
        "model":
            (
                MODEL_PATH,
                freeze[
                    "model_sha256"
                ],
            ),
    }

    for label, (
        path,
        expected,
    ) in checks.items():
        if not path.exists():
            raise RuntimeError(
                f"{label} artifact missing: "
                f"{path}"
            )

        actual = sha256_file(
            path
        )

        if actual != expected:
            raise RuntimeError(
                f"{label} SHA changed: "
                f"expected={expected} "
                f"actual={actual}"
            )

    if (
        freeze.get("status")
        != "PROSPECTIVE_ONLY"
    ):
        raise RuntimeError(
            "invalid freeze status"
        )

    if freeze.get(
        "no_pick_enabled"
    ) is not False:
        raise RuntimeError(
            "NO_PICK must remain disabled"
        )

    if freeze.get(
        "threshold_tuning"
    ) is not False:
        raise RuntimeError(
            "threshold tuning contract changed"
        )

    return freeze


def read_matrix():
    if not MATRIX_PATH.exists():
        raise RuntimeError(
            f"matrix missing: "
            f"{MATRIX_PATH}"
        )

    with gzip.open(
        MATRIX_PATH,
        "rt",
        encoding="utf-8",
    ) as f:
        return [
            json.loads(line)
            for line in f
            if line.strip()
        ]


def existing_match_ids():
    if not CANDIDATE_PATH.exists():
        return set()

    result = set()

    with open(
        CANDIDATE_PATH,
        encoding="utf-8",
    ) as f:
        for line in f:
            if not line.strip():
                continue

            row = json.loads(line)

            result.add(
                int(
                    row["match_id"]
                )
            )

    return result


def selected_outcome(
    row,
    market,
):
    if market == "1X2":
        return row[
            "x1_market_predicted_outcome"
        ]

    if market == "OU25":
        return row[
            "ou25_selected_side"
        ]

    if market == "BTTS":
        return row[
            "btts_selected_side"
        ]

    raise ValueError(market)


def collect():
    freeze = load_freeze()

    frozen_at = parse_dt(
        freeze["frozen_at"]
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

        existing = (
            existing_match_ids()
        )

        model = joblib.load(
            MODEL_PATH
        )

        for row in matrix:
            counters[
                "matrix_rows"
            ] += 1

            match_id = int(
                row["match_id"]
            )

            if match_id in existing:
                counters[
                    "already_collected"
                ] += 1
                continue

            if not bool(
                row.get(
                    "x1_available"
                )
            ):
                counters[
                    "missing_1x2"
                ] += 1
                continue

            kickoff = parse_dt(
                row.get("kickoff")
            )

            goal_asof = parse_dt(
                row.get(
                    "feature_asof"
                )
            )

            x1_asof = parse_dt(
                row.get(
                    "x1_t24_captured_at"
                )
            )

            if (
                kickoff is None
                or goal_asof is None
                or x1_asof is None
            ):
                counters[
                    "missing_temporal_fields"
                ] += 1
                continue

            decision_asof = max(
                goal_asof,
                x1_asof,
            )

            # No historical backfill.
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

            # All features must genuinely exist
            # before kickoff.
            if decision_asof >= kickoff:
                counters[
                    "temporal_failure"
                ] += 1
                continue

            try:
                prediction = (
                    predict_matrix_row(
                        model,
                        row,
                    )
                )
            except Exception:
                counters[
                    "scoring_failure"
                ] += 1
                raise

            market = prediction[
                "selected_market"
            ]

            candidate = {
                "schema_version": 1,
                "experiment":
                    "unified_market_pairwise_v2",

                "freeze_sha256":
                    EXPECTED_FREEZE_SHA256,

                "match_id":
                    match_id,

                "kickoff":
                    kickoff.isoformat(),

                "goal_state_asof":
                    goal_asof.isoformat(),

                "x1_state_asof":
                    x1_asof.isoformat(),

                "decision_asof":
                    decision_asof.isoformat(),

                "hours_to_kickoff":
                    (
                        kickoff
                        - decision_asof
                    ).total_seconds()
                    / 3600.0,

                "selected_market":
                    market,

                "selected_outcome":
                    selected_outcome(
                        row,
                        market,
                    ),

                # Required for frozen static comparators.
                # These are audit/output fields, not model features.
                "outcome_1x2":
                    row[
                        "x1_market_predicted_outcome"
                    ],

                "outcome_ou25":
                    row[
                        "ou25_selected_side"
                    ],

                "outcome_btts":
                    row[
                        "btts_selected_side"
                    ],

                "rank_score":
                    prediction[
                        "rank_score"
                    ],

                "rank_margin":
                    prediction[
                        "rank_margin"
                    ],

                "scores":
                    prediction[
                        "scores"
                    ],

                "pair_probabilities":
                    prediction[
                        "pair_probabilities"
                    ],

                # Frozen input state retained
                # for full audit/reproduction.
                "x1_market_support":
                    float(
                        row[
                            "x1_market_confidence"
                        ]
                    ),

                "x1_market_margin":
                    float(
                        row[
                            "x1_market_margin"
                        ]
                    ),

                "x1_market_v091_agree":
                    bool(
                        row[
                            "x1_market_v091_agree"
                        ]
                    ),

                "x1_bookmaker_count":
                    int(
                        row[
                            "x1_bookmaker_count"
                        ]
                    ),

                "ou25_model_support":
                    float(
                        row[
                            "ou25_model_support"
                        ]
                    ),

                "ou25_market_support":
                    float(
                        row[
                            "ou25_market_support"
                        ]
                    ),

                "ou25_gap":
                    float(
                        row[
                            "ou25_gap"
                        ]
                    ),

                "ou25_abs_disagreement":
                    float(
                        row[
                            "ou25_abs_disagreement"
                        ]
                    ),

                "ou25_bookmaker_count":
                    int(
                        row[
                            "ou25_bookmaker_count"
                        ]
                    ),

                "btts_model_support":
                    float(
                        row[
                            "btts_model_support"
                        ]
                    ),

                "btts_market_support":
                    float(
                        row[
                            "btts_market_support"
                        ]
                    ),

                "btts_gap":
                    float(
                        row[
                            "btts_gap"
                        ]
                    ),

                "btts_abs_disagreement":
                    float(
                        row[
                            "btts_abs_disagreement"
                        ]
                    ),

                "btts_bookmaker_count":
                    int(
                        row[
                            "btts_bookmaker_count"
                        ]
                    ),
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
                for candidate in new_rows:
                    out.write(
                        json.dumps(
                            candidate,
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

    counts = Counter(
        row["selected_market"]
        for row in new_rows
    )

    return {
        "matrix_rows":
            counters[
                "matrix_rows"
            ],
        "existing":
            len(
                existing
            )
            - len(
                new_rows
            ),
        "new":
            len(
                new_rows
            ),
        "selected_new":
            dict(
                sorted(
                    counts.items()
                )
            ),
        "reasons":
            dict(
                sorted(
                    counters.items()
                )
            ),
    }


SETTLEMENT_PATH = (
    ARTIFACT_DIR
    / "prospective_settlements.jsonl"
)

REPORT_JSON_PATH = (
    ARTIFACT_DIR
    / "prospective_report.json"
)

REPORT_TXT_PATH = (
    ARTIFACT_DIR
    / "prospective_report.txt"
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


def read_candidates():
    if not CANDIDATE_PATH.exists():
        return []

    with open(
        CANDIDATE_PATH,
        encoding="utf-8",
    ) as f:
        return [
            json.loads(line)
            for line in f
            if line.strip()
        ]


def read_settlements():
    if not SETTLEMENT_PATH.exists():
        return []

    with open(
        SETTLEMENT_PATH,
        encoding="utf-8",
    ) as f:
        return [
            json.loads(line)
            for line in f
            if line.strip()
        ]


def settle():
    load_freeze()

    from django.utils import timezone
    from football.models import Match

    candidates = read_candidates()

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

        existing_rows = (
            read_settlements()
        )

        existing = {
            int(r["match_id"])
            for r in existing_rows
        }

        pending_candidates = [
            row
            for row in candidates
            if int(row["match_id"])
            not in existing
        ]

        ids = [
            int(row["match_id"])
            for row in pending_candidates
        ]

        matches = (
            Match.objects.filter(
                id__in=ids
            ).in_bulk()
        )

        new_rows = []

        for candidate in pending_candidates:
            match_id = int(
                candidate["match_id"]
            )

            match = matches.get(
                match_id
            )

            if match is None:
                counters[
                    "missing_match"
                ] += 1
                continue

            status = str(
                match.status or ""
            ).strip().lower()

            if status in VOID_STATUSES:
                settlement = {
                    "schema_version": 1,
                    "experiment":
                        "unified_market_pairwise_v2",
                    "freeze_sha256":
                        EXPECTED_FREEZE_SHA256,
                    "match_id":
                        match_id,
                    "settlement_type":
                        "VOID",
                    "status":
                        str(match.status),
                    "settled_at":
                        timezone.now().isoformat(),
                }

                new_rows.append(
                    settlement
                )

                counters["void"] += 1
                continue

            if status not in FINAL_STATUSES:
                counters[
                    "pending_status"
                ] += 1
                continue

            if (
                match.home_score is None
                or match.away_score is None
            ):
                counters[
                    "missing_score"
                ] += 1
                continue

            home = int(
                match.home_score
            )
            away = int(
                match.away_score
            )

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
                if home > 0 and away > 0
                else "NO"
            )

            outcome_1x2 = (
                candidate[
                    "outcome_1x2"
                ]
            )
            outcome_ou25 = (
                candidate[
                    "outcome_ou25"
                ]
            )
            outcome_btts = (
                candidate[
                    "outcome_btts"
                ]
            )

            hits = {
                "1X2":
                    outcome_1x2
                    == actual_1x2,
                "OU25":
                    outcome_ou25
                    == actual_ou25,
                "BTTS":
                    outcome_btts
                    == actual_btts,
            }

            selected_market = (
                candidate[
                    "selected_market"
                ]
            )

            settlement = {
                "schema_version": 1,
                "experiment":
                    "unified_market_pairwise_v2",

                "freeze_sha256":
                    EXPECTED_FREEZE_SHA256,

                "match_id":
                    match_id,

                "settlement_type":
                    "FINISHED",

                "status":
                    str(match.status),

                "home_score":
                    home,
                "away_score":
                    away,

                "actual_1x2":
                    actual_1x2,
                "actual_ou25":
                    actual_ou25,
                "actual_btts":
                    actual_btts,

                "selected_market":
                    selected_market,

                "selected_outcome":
                    candidate[
                        "selected_outcome"
                    ],

                "hit_selected":
                    bool(
                        hits[
                            selected_market
                        ]
                    ),

                "hit_1x2":
                    bool(
                        hits["1X2"]
                    ),

                "hit_ou25":
                    bool(
                        hits["OU25"]
                    ),

                "hit_btts":
                    bool(
                        hits["BTTS"]
                    ),

                "settled_at":
                    timezone.now().isoformat(),
            }

            new_rows.append(
                settlement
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
                            separators=(",", ":"),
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
            len(existing),
        "new_settlements":
            len(new_rows),
        "finished_new":
            counters["finished"],
        "void_new":
            counters["void"],
        "pending_status":
            counters[
                "pending_status"
            ],
        "missing_score":
            counters[
                "missing_score"
            ],
        "missing_match":
            counters[
                "missing_match"
            ],
    }


def _accuracy(rows, key):
    if not rows:
        return None

    return sum(
        bool(row[key])
        for row in rows
    ) / len(rows)


def _paired(rows, comparator_key):
    from scipy.stats import binomtest

    wins = 0
    losses = 0
    ties = 0

    for row in rows:
        selector = bool(
            row["hit_selected"]
        )
        comparator = bool(
            row[comparator_key]
        )

        if selector and not comparator:
            wins += 1
        elif comparator and not selector:
            losses += 1
        else:
            ties += 1

    discordant = (
        wins + losses
    )

    p = (
        float(
            binomtest(
                wins,
                discordant,
                p=0.5,
                alternative="two-sided",
            ).pvalue
        )
        if discordant
        else 1.0
    )

    return {
        "wins": wins,
        "losses": losses,
        "ties": ties,
        "discordant": discordant,
        "p_value": p,
    }


def _summary(rows):
    selected_acc = (
        _accuracy(
            rows,
            "hit_selected",
        )
    )

    static = {
        "1X2":
            _accuracy(
                rows,
                "hit_1x2",
            ),
        "OU25":
            _accuracy(
                rows,
                "hit_ou25",
            ),
        "BTTS":
            _accuracy(
                rows,
                "hit_btts",
            ),
    }

    best_market = None
    best_static = None

    valid = {
        k: v
        for k, v in static.items()
        if v is not None
    }

    if valid:
        best_market = max(
            valid,
            key=valid.get,
        )
        best_static = valid[
            best_market
        ]

    return {
        "n": len(rows),

        "selector_accuracy":
            selected_acc,

        "static_accuracy":
            static,

        "best_static_market":
            best_market,

        "best_static_accuracy":
            best_static,

        "gain_vs_best_static":
            (
                selected_acc
                - best_static
                if (
                    selected_acc
                    is not None
                    and best_static
                    is not None
                )
                else None
            ),

        "paired_vs_1x2":
            _paired(
                rows,
                "hit_1x2",
            ),

        "paired_vs_ou25":
            _paired(
                rows,
                "hit_ou25",
            ),

        "paired_vs_btts":
            _paired(
                rows,
                "hit_btts",
            ),
    }


def report():
    freeze = load_freeze()

    candidates = (
        read_candidates()
    )

    settlements = (
        read_settlements()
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

    candidate_by_id = {
        int(row["match_id"]):
            row
        for row in candidates
    }

    # Preserve candidate ledger order.
    finished_by_id = {
        int(row["match_id"]):
            row
        for row in finished
    }

    ordered_finished = [
        finished_by_id[
            int(candidate["match_id"])
        ]
        for candidate in candidates
        if int(
            candidate["match_id"]
        ) in finished_by_id
    ]

    overall = _summary(
        ordered_finished
    )

    chosen_market = {}

    for market in (
        "1X2",
        "OU25",
        "BTTS",
    ):
        subset = [
            row
            for row in ordered_finished
            if row[
                "selected_market"
            ] == market
        ]

        chosen_market[market] = {
            "n": len(subset),
            "accuracy":
                _accuracy(
                    subset,
                    "hit_selected",
                ),
        }

    checkpoints = {}

    for checkpoint in freeze[
        "checkpoints"
    ]:
        if len(
            ordered_finished
        ) >= checkpoint:
            checkpoints[
                str(checkpoint)
            ] = {
                "status":
                    "COMPLETE",
                **_summary(
                    ordered_finished[
                        :checkpoint
                    ]
                ),
            }
        else:
            checkpoints[
                str(checkpoint)
            ] = {
                "status":
                    "COLLECTING",
                "settled":
                    len(
                        ordered_finished
                    ),
                "remaining":
                    checkpoint
                    - len(
                        ordered_finished
                    ),
            }

    result = {
        "schema_version": 1,
        "experiment":
            "unified_market_pairwise_v2",

        "freeze_sha256":
            EXPECTED_FREEZE_SHA256,

        "candidates":
            len(candidates),

        "settlements":
            len(settlements),

        "finished":
            len(ordered_finished),

        "void":
            len(void),

        "pending":
            len(candidates)
            - len(settlements),

        "overall":
            overall,

        "selected_market":
            chosen_market,

        "checkpoints":
            checkpoints,

        "contract": {
            "product_use":
                False,
            "automatic_promotion":
                False,
            "no_pick_enabled":
                False,
            "threshold_tuning":
                False,
        },
    }

    REPORT_JSON_PATH.write_text(
        json.dumps(
            result,
            indent=2,
            ensure_ascii=False,
            sort_keys=True,
        )
        + "\n",
        encoding="utf-8",
    )

    lines = [
        "MAGICSCORE UNIFIED MARKET PAIRWISE v2 — PROSPECTIVE",
        "=" * 100,
        "",
        f"Candidates:  {result['candidates']}",
        f"Settlements: {result['settlements']}",
        f"Finished:    {result['finished']}",
        f"Void:        {result['void']}",
        f"Pending:     {result['pending']}",
        "",
    ]

    if overall["n"]:
        lines += [
            "OVERALL",
            (
                f"N={overall['n']} "
                f"SELECTOR="
                f"{overall['selector_accuracy']:.4f}"
            ),
            (
                "STATIC="
                + json.dumps(
                    overall[
                        "static_accuracy"
                    ],
                    sort_keys=True,
                )
            ),
            (
                f"BEST_STATIC="
                f"{overall['best_static_market']} "
                f"{overall['best_static_accuracy']:.4f} "
                f"GAIN="
                f"{overall['gain_vs_best_static']:+.4f}"
            ),
            "",
            "SELECTED MARKET",
        ]

        for market in (
            "1X2",
            "OU25",
            "BTTS",
        ):
            item = chosen_market[
                market
            ]

            accuracy = (
                "n/a"
                if item[
                    "accuracy"
                ] is None
                else (
                    f"{item['accuracy']:.4f}"
                )
            )

            lines.append(
                f"{market:<5} "
                f"N={item['n']:<4} "
                f"ACC={accuracy}"
            )

        lines += [
            "",
            "PAIRED",
        ]

        for label, key in (
            (
                "1X2",
                "paired_vs_1x2",
            ),
            (
                "OU25",
                "paired_vs_ou25",
            ),
            (
                "BTTS",
                "paired_vs_btts",
            ),
        ):
            item = overall[key]

            lines.append(
                f"{label:<5} "
                f"W/L/T="
                f"{item['wins']}/"
                f"{item['losses']}/"
                f"{item['ties']} "
                f"p={item['p_value']:.6g}"
            )

        lines.append("")

    lines.append(
        "CHECKPOINTS"
    )

    for cp, item in (
        checkpoints.items()
    ):
        if item["status"] == (
            "COMPLETE"
        ):
            lines.append(
                f"N={cp}: COMPLETE "
                f"SEL="
                f"{item['selector_accuracy']:.4f} "
                f"BEST="
                f"{item['best_static_accuracy']:.4f} "
                f"GAIN="
                f"{item['gain_vs_best_static']:+.4f}"
            )
        else:
            lines.append(
                f"N={cp}: "
                f"{item['settled']}/{cp} "
                f"COLLECTING"
            )

    lines += [
        "",
        (
            "PROSPECTIVE ONLY / "
            "NO PRODUCT USE / "
            "NO NO_PICK / "
            "NO THRESHOLD TUNING"
        ),
    ]

    REPORT_TXT_PATH.write_text(
        "\n".join(lines)
        + "\n",
        encoding="utf-8",
    )

    return result
