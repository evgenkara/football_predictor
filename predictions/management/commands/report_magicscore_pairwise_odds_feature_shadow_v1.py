from __future__ import annotations

import json
import math
from collections import defaultdict
from datetime import datetime
from pathlib import Path

from django.core.management.base import BaseCommand

from predictions.services.model_arena.pairwise_odds_feature_shadow_v1 import (
    FEATURE_PATH,
    FREEZE_PATH,
)

from predictions.services.model_arena.unified_market_pairwise_v2_shadow import (
    CANDIDATE_PATH,
    SETTLEMENT_PATH,
)


ARTIFACT_DIR = FEATURE_PATH.parent

INVALIDATION_PATH = (
    ARTIFACT_DIR
    / "invalidations.jsonl"
)

REPORT_JSON_PATH = (
    ARTIFACT_DIR
    / "prospective_report.json"
)

REPORT_TXT_PATH = (
    ARTIFACT_DIR
    / "prospective_report.txt"
)

CHECKPOINTS = (
    100,
    250,
    500,
)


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


def _parse_dt(
    value,
):
    if value is None:
        return None

    return datetime.fromisoformat(
        str(value).replace(
            "Z",
            "+00:00",
        )
    )


def _metric(
    rows: list[dict],
) -> dict:
    wins = sum(
        bool(
            row["settlement"][
                "hit_selected"
            ]
        )
        for row in rows
    )

    n = len(rows)

    return {
        "n": n,
        "wins": wins,
        "losses": n - wins,
        "accuracy": (
            wins / n
            if n
            else None
        ),
    }


def _quantile(
    values,
    q,
):
    xs = sorted(
        float(x)
        for x in values
        if (
            x is not None
            and math.isfinite(
                float(x)
            )
        )
    )

    if not xs:
        return None

    if len(xs) == 1:
        return xs[0]

    pos = (
        len(xs) - 1
    ) * float(q)

    lo = int(
        math.floor(pos)
    )

    hi = int(
        math.ceil(pos)
    )

    if lo == hi:
        return xs[lo]

    weight = pos - lo

    return (
        xs[lo]
        * (1.0 - weight)
        + xs[hi]
        * weight
    )


def _continuous(
    values,
) -> dict:
    xs = [
        float(x)
        for x in values
        if (
            x is not None
            and math.isfinite(
                float(x)
            )
        )
    ]

    return {
        "n": len(xs),

        "median":
            _quantile(
                xs,
                0.50,
            ),

        "p75":
            _quantile(
                xs,
                0.75,
            ),

        "p90":
            _quantile(
                xs,
                0.90,
            ),

        "min":
            min(xs)
            if xs
            else None,

        "max":
            max(xs)
            if xs
            else None,
    }


def _group_metric(
    rows,
    key_func,
) -> dict:
    groups = defaultdict(list)

    for row in rows:
        groups[
            str(
                key_func(row)
            )
        ].append(row)

    return {
        key: _metric(value)
        for key, value
        in sorted(
            groups.items()
        )
    }


def build_report() -> dict:
    freeze = json.loads(
        FREEZE_PATH.read_text(
            encoding="utf-8"
        )
    )

    prospective_start = (
        _parse_dt(
            freeze[
                "prospective_start"
            ]
        )
    )

    features = _read_jsonl(
        FEATURE_PATH
    )

    invalidations = (
        _read_jsonl(
            INVALIDATION_PATH
        )
    )

    invalidated_ids = {
        int(
            row["match_id"]
        )
        for row in invalidations
        if (
            row.get(
                "valid_for_checkpoint"
            )
            is False
        )
    }

    valid_features = [
        row
        for row in features
        if int(
            row["match_id"]
        )
        not in invalidated_ids
    ]

    valid_by_match = {
        int(
            row["match_id"]
        ):
            row
        for row in valid_features
    }

    settlements = (
        _read_jsonl(
            SETTLEMENT_PATH
        )
    )

    settlement_by_match = {
        int(
            row["match_id"]
        ):
            row
        for row in settlements
    }

    joined_finished = []
    void = []

    for match_id, feature in (
        valid_by_match.items()
    ):
        settlement = (
            settlement_by_match.get(
                match_id
            )
        )

        if settlement is None:
            continue

        settlement_type = str(
            settlement.get(
                "settlement_type",
                "",
            )
        ).upper()

        if settlement_type == "VOID":
            void.append(
                {
                    "feature":
                        feature,
                    "settlement":
                        settlement,
                }
            )
            continue

        if settlement_type != "FINISHED":
            continue

        if (
            settlement.get(
                "hit_selected"
            )
            is None
        ):
            continue

        joined_finished.append(
            {
                "feature":
                    feature,
                "settlement":
                    settlement,
            }
        )

    finished_ids = {
        int(
            row["feature"][
                "match_id"
            ]
        )
        for row in joined_finished
    }

    void_ids = {
        int(
            row["feature"][
                "match_id"
            ]
        )
        for row in void
    }

    pending_ids = (
        set(
            valid_by_match
        )
        - finished_ids
        - void_ids
    )

    # Parent Pairwise candidates after the
    # Odds Shadow prospective freeze.
    parent_candidates = (
        _read_jsonl(
            CANDIDATE_PATH
        )
    )

    parent_eligible = [
        row
        for row in parent_candidates
        if (
            _parse_dt(
                row[
                    "decision_asof"
                ]
            )
            > prospective_start
        )
    ]

    recorded_ids = {
        int(
            row["match_id"]
        )
        for row in features
    }

    parent_eligible_ids = {
        int(
            row["match_id"]
        )
        for row in parent_eligible
    }

    waiting_feature_ids = (
        parent_eligible_ids
        - recorded_ids
    )

    # --------------------------------------------------------
    # Frozen descriptive groups.
    # No data-driven threshold discovery.
    # --------------------------------------------------------

    by_market = _group_metric(
        joined_finished,
        lambda row:
            row["feature"][
                "selected_market"
            ],
    )

    api_movement = (
        _group_metric(
            joined_finished,
            lambda row:
                (
                    "AVAILABLE"
                    if row[
                        "feature"
                    ][
                        "api_football"
                    ][
                        "movement_available"
                    ]
                    else "UNAVAILABLE"
                ),
        )
    )

    movement_rows = [
        row
        for row in joined_finished
        if row[
            "feature"
        ][
            "api_football"
        ][
            "movement_available"
        ]
    ]

    def movement_direction(
        row,
    ):
        value = float(
            row[
                "feature"
            ][
                "api_football"
            ][
                "selected_side_move_pp"
            ]
        )

        if value > 0.0:
            return "STRENGTHENED"

        if value < 0.0:
            return "WEAKENED"

        return "FLAT"

    movement_direction_groups = (
        _group_metric(
            movement_rows,
            movement_direction,
        )
    )

    movement_l1 = _continuous(
        row[
            "feature"
        ][
            "api_football"
        ][
            "movement_l1_pp"
        ]
        for row in movement_rows
    )

    selected_side_movement = (
        _continuous(
            row[
                "feature"
            ][
                "api_football"
            ][
                "selected_side_move_pp"
            ]
            for row
            in movement_rows
        )
    )

    beton_coverage = (
        _group_metric(
            joined_finished,
            lambda row:
                (
                    "AVAILABLE"
                    if row[
                        "feature"
                    ][
                        "beton_altenar"
                    ][
                        "available"
                    ]
                    else "UNAVAILABLE"
                ),
        )
    )

    api_beton_coverage = (
        _group_metric(
            joined_finished,
            lambda row:
                (
                    "AVAILABLE"
                    if row[
                        "feature"
                    ][
                        "api_beton"
                    ][
                        "available"
                    ]
                    else "UNAVAILABLE"
                ),
        )
    )

    api_beton_rows = [
        row
        for row in joined_finished
        if row[
            "feature"
        ][
            "api_beton"
        ][
            "available"
        ]
    ]

    alignment = {}

    for minutes in (
        30,
        45,
        90,
    ):
        key = (
            f"align_{minutes}"
        )

        alignment[
            str(minutes)
        ] = _group_metric(
            api_beton_rows,
            lambda row, key=key:
                (
                    "ALIGNED"
                    if row[
                        "feature"
                    ][
                        "api_beton"
                    ][key]
                    else "NOT_ALIGNED"
                ),
        )

    disagreement_abs = (
        _continuous(
            row[
                "feature"
            ][
                "api_beton"
            ][
                "selected_side_abs_pp"
            ]
            for row
            in api_beton_rows
        )
    )

    disagreement_signed = (
        _continuous(
            row[
                "feature"
            ][
                "api_beton"
            ][
                "selected_side_signed_pp"
            ]
            for row
            in api_beton_rows
        )
    )

    disagreement_l1 = (
        _continuous(
            row[
                "feature"
            ][
                "api_beton"
            ][
                "disagreement_l1_pp"
            ]
            for row
            in api_beton_rows
        )
    )

    rank_margin_all = (
        _continuous(
            row[
                "feature"
            ][
                "rank_margin"
            ]
            for row
            in joined_finished
        )
    )

    rank_margin_wins = (
        _continuous(
            row[
                "feature"
            ][
                "rank_margin"
            ]
            for row
            in joined_finished
            if row[
                "settlement"
            ][
                "hit_selected"
            ]
        )
    )

    rank_margin_losses = (
        _continuous(
            row[
                "feature"
            ][
                "rank_margin"
            ]
            for row
            in joined_finished
            if not row[
                "settlement"
            ][
                "hit_selected"
            ]
        )
    )

    checkpoints = {}

    finished_n = len(
        joined_finished
    )

    for n in CHECKPOINTS:
        checkpoints[
            str(n)
        ] = {
            "target": n,
            "finished":
                finished_n,
            "reached":
                finished_n >= n,
        }

    result = {
        "schema_version": 1,

        "experiment":
            "pairwise_odds_feature_shadow_v1",

        "status":
            "PROSPECTIVE_ONLY",

        "scientific_contract": {
            "product_use":
                False,

            "automatic_promotion":
                False,

            "threshold_tuning":
                False,

            "alignment_thresholds":
                [
                    30,
                    45,
                    90,
                ],

            "alignment_thresholds_are":
                "DESCRIPTIVE_ONLY",

            "movement_direction_boundary":
                0.0,

            "movement_direction_is":
                "DESCRIPTIVE_ONLY",
        },

        "prospective_start":
            freeze[
                "prospective_start"
            ],

        "population": {
            "parent_pairwise_eligible":
                len(
                    parent_eligible
                ),

            "feature_rows_total":
                len(features),

            "invalidated":
                len(
                    invalidated_ids
                    & recorded_ids
                ),

            "valid_feature_rows":
                len(
                    valid_features
                ),

            "waiting_feature_rows":
                len(
                    waiting_feature_ids
                ),

            "finished":
                len(
                    joined_finished
                ),

            "void":
                len(void),

            "pending":
                len(
                    pending_ids
                ),
        },

        "overall":
            _metric(
                joined_finished
            ),

        "by_market":
            by_market,

        "api_movement": {
            "availability":
                api_movement,

            "direction":
                movement_direction_groups,

            "movement_l1_pp":
                movement_l1,

            "selected_side_move_pp":
                selected_side_movement,
        },

        "beton": {
            "coverage":
                beton_coverage,
        },

        "api_beton": {
            "coverage":
                api_beton_coverage,

            "alignment":
                alignment,

            "selected_side_abs_pp":
                disagreement_abs,

            "selected_side_signed_pp":
                disagreement_signed,

            "disagreement_l1_pp":
                disagreement_l1,
        },

        "rank_margin": {
            "all":
                rank_margin_all,

            "wins":
                rank_margin_wins,

            "losses":
                rank_margin_losses,
        },

        "checkpoints":
            checkpoints,

        "invalidations":
            invalidations,

        "waiting_match_ids":
            sorted(
                waiting_feature_ids
            ),
    }

    return result


def _fmt_acc(
    metric,
):
    if not metric:
        return "-"

    value = metric.get(
        "accuracy"
    )

    if value is None:
        return "-"

    return (
        f"{100.0 * value:.2f}%"
    )


def render_text(
    result,
):
    p = result[
        "population"
    ]

    overall = result[
        "overall"
    ]

    lines = [
        (
            "MAGICSCORE PAIRWISE ODDS "
            "FEATURE SHADOW v1"
        ),
        "=" * 88,
        (
            "PROSPECTIVE ONLY / "
            "NO PRODUCT USE / "
            "NO AUTO PROMOTION / "
            "NO THRESHOLD TUNING"
        ),
        "",
        (
            "Prospective start: "
            f"{result['prospective_start']}"
        ),
        "",
        "POPULATION",
        (
            "Parent Pairwise eligible: "
            f"{p['parent_pairwise_eligible']}"
        ),
        (
            "Feature rows total:       "
            f"{p['feature_rows_total']}"
        ),
        (
            "Invalidated:              "
            f"{p['invalidated']}"
        ),
        (
            "Valid feature rows:       "
            f"{p['valid_feature_rows']}"
        ),
        (
            "Waiting API state:        "
            f"{p['waiting_feature_rows']}"
        ),
        (
            "Finished:                 "
            f"{p['finished']}"
        ),
        (
            "Void:                     "
            f"{p['void']}"
        ),
        (
            "Pending:                  "
            f"{p['pending']}"
        ),
        "",
        "OVERALL",
        (
            f"N={overall['n']} "
            f"W/L={overall['wins']}/"
            f"{overall['losses']} "
            f"ACC={_fmt_acc(overall)}"
        ),
        "",
        "BY MARKET",
    ]

    for key, metric in (
        result[
            "by_market"
        ].items()
    ):
        lines.append(
            f"{key:<8} "
            f"N={metric['n']:<4} "
            f"W/L="
            f"{metric['wins']}/"
            f"{metric['losses']} "
            f"ACC={_fmt_acc(metric)}"
        )

    lines.extend(
        [
            "",
            "API MOVEMENT AVAILABILITY",
        ]
    )

    for key, metric in (
        result[
            "api_movement"
        ][
            "availability"
        ].items()
    ):
        lines.append(
            f"{key:<12} "
            f"N={metric['n']:<4} "
            f"ACC={_fmt_acc(metric)}"
        )

    lines.append("")
    lines.append(
        "API MOVEMENT DIRECTION"
    )

    for key, metric in (
        result[
            "api_movement"
        ][
            "direction"
        ].items()
    ):
        lines.append(
            f"{key:<12} "
            f"N={metric['n']:<4} "
            f"ACC={_fmt_acc(metric)}"
        )

    lines.append("")
    lines.append(
        "BETON COVERAGE"
    )

    for key, metric in (
        result[
            "beton"
        ][
            "coverage"
        ].items()
    ):
        lines.append(
            f"{key:<12} "
            f"N={metric['n']:<4} "
            f"ACC={_fmt_acc(metric)}"
        )

    lines.append("")
    lines.append(
        "API + BETON"
    )

    for key, metric in (
        result[
            "api_beton"
        ][
            "coverage"
        ].items()
    ):
        lines.append(
            f"{key:<12} "
            f"N={metric['n']:<4} "
            f"ACC={_fmt_acc(metric)}"
        )

    lines.append("")
    lines.append(
        "ALIGNMENT — DESCRIPTIVE ONLY"
    )

    for minutes, groups in (
        result[
            "api_beton"
        ][
            "alignment"
        ].items()
    ):
        for key, metric in (
            groups.items()
        ):
            lines.append(
                f"{minutes:>2}m "
                f"{key:<12} "
                f"N={metric['n']:<4} "
                f"ACC={_fmt_acc(metric)}"
            )

    lines.extend(
        [
            "",
            "CHECKPOINTS",
        ]
    )

    for target, row in (
        result[
            "checkpoints"
        ].items()
    ):
        status = (
            "REACHED"
            if row[
                "reached"
            ]
            else "COLLECTING"
        )

        lines.append(
            f"N={target}: "
            f"{row['finished']}/"
            f"{row['target']} "
            f"{status}"
        )

    lines.extend(
        [
            "",
            (
                "Movement magnitude, "
                "provider disagreement and "
                "rank margin are recorded as "
                "continuous descriptive "
                "statistics in JSON."
            ),
            (
                "Any candidate policy requires "
                "a separate frozen confirmatory "
                "experiment."
            ),
        ]
    )

    return "\n".join(
        lines
    ) + "\n"


class Command(BaseCommand):
    help = (
        "Report Pairwise Odds Feature "
        "Shadow v1 prospective diagnostics."
    )

    def handle(
        self,
        *args,
        **options,
    ):
        result = build_report()

        ARTIFACT_DIR.mkdir(
            parents=True,
            exist_ok=True,
        )

        REPORT_JSON_PATH.write_text(
            json.dumps(
                result,
                ensure_ascii=False,
                indent=2,
                sort_keys=True,
            )
            + "\n",
            encoding="utf-8",
        )

        text = render_text(
            result
        )

        REPORT_TXT_PATH.write_text(
            text,
            encoding="utf-8",
        )

        self.stdout.write(
            text
        )
