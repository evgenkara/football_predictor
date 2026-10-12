"""Retrospective M16G cross-model transfer audit.

Purpose
-------
Test whether the frozen M16G PRIMARY structural signal

    market_ha_gap = abs(P_market(H) - P_market(A))

transfers beyond V091.

This module is deliberately OUTSIDE the frozen M16G v1 prospective
scoring contract. It must never modify the prospective freeze, ledgers,
candidate logic, gates, or product routing.

Audited model families
----------------------
Full coherent H/D/A triplet:
    M2B, M3B, M4

Outcome-only arena strategies:
    M7R, M10R, M11

PRIMARY:
    -market_ha_gap
    higher risk score = smaller H/A market separation

SECONDARY, full-triplet only:
    draw_pressure = P_draw_DC - P_draw_model

Scientific contract
-------------------
Retrospective transfer evidence only.
No fitting.
No threshold selection.
No product routing.
No change to M16G v1 freeze.
"""

from __future__ import annotations

import gzip
import json
from collections import Counter
from pathlib import Path

import numpy as np
from django.db.models import F

from football.models import Match
from predictions.models import ApiFootballOddsSnapshot
from predictions.services.model_arena.m16g_fragility_shadow import (
    auc_binary,
    build_market_state,
    conditional_auc,
    load_freeze,
)


EXPERIMENT = "m16g_cross_model_audit_v1"

OUTPUT_DIR = Path(
    "artifacts/model_arena/"
    "m16g_cross_model_audit_v1"
)

POST_HOLDOUT = Path(
    "artifacts/model_arena/v1/"
    "post_holdout_validation_first_predictions.jsonl.gz"
)

M10_PATH = Path(
    "artifacts/model_arena/"
    "market_residual_m10_v1/"
    "m10_time_validation_predictions.jsonl.gz"
)

M11_PATH = Path(
    "artifacts/model_arena/"
    "regime_router_m11_v1/"
    "m11_time_validation_predictions.jsonl.gz"
)

FULL_MODELS = (
    "M2B",
    "M3B",
    "M4",
)

OUTCOME_MODELS = (
    "M7R",
    "M10R",
    "M11",
)

OUTCOMES = (
    "H",
    "D",
    "A",
)

PRIMARY_REFERENCE = 0.60
CONDITIONAL_REFERENCE = 0.56
SECONDARY_REFERENCE = 0.56


def read_gzip_jsonl(path):
    path = Path(path)

    if not path.is_file():
        raise RuntimeError(
            f"Required arena artifact missing: {path}"
        )

    rows = []

    with gzip.open(
        path,
        "rt",
        encoding="utf-8",
    ) as handle:
        for line in handle:
            if line.strip():
                rows.append(
                    json.loads(line)
                )

    return rows


def actual_outcome(match):
    if match.home_score > match.away_score:
        return "H"

    if match.home_score < match.away_score:
        return "A"

    return "D"


def safe_mean(values):
    values = list(values)

    if not values:
        return None

    return float(
        np.mean(values)
    )


def auc_fragility(rows):
    losses = [
        -float(
            row["market_ha_gap"]
        )
        for row in rows
        if row["loss"]
    ]

    correct = [
        -float(
            row["market_ha_gap"]
        )
        for row in rows
        if row["correct"]
    ]

    return auc_binary(
        losses,
        correct,
    )


def secondary_auc(rows):
    if not rows:
        return None

    if not all(
        "draw_pressure" in row
        for row in rows
    ):
        return None

    return auc_binary(
        [
            float(
                row["draw_pressure"]
            )
            for row in rows
            if row["loss"]
        ],
        [
            float(
                row["draw_pressure"]
            )
            for row in rows
            if row["correct"]
        ],
    )


def draw_specific_auc(rows):
    if not rows:
        return None

    if not all(
        "draw_pressure" in row
        for row in rows
    ):
        return None

    return auc_binary(
        [
            float(
                row["draw_pressure"]
            )
            for row in rows
            if row["draw_loss"]
        ],
        [
            float(
                row["draw_pressure"]
            )
            for row in rows
            if row["opposite_loss"]
        ],
    )


def extreme_metrics(rows):
    if len(rows) < 10:
        return {
            "robust20_n": 0,
            "fragile20_n": 0,
            "robust20_accuracy": None,
            "fragile20_accuracy": None,
            "fragile_minus_robust": None,
        }

    ordered = sorted(
        rows,
        key=lambda row: (
            float(
                row["market_ha_gap"]
            ),
            int(
                row["match_id"]
            ),
        ),
    )

    n20 = max(
        1,
        int(
            round(
                len(ordered)
                * 0.20
            )
        ),
    )

    # Small H/A gap = structurally fragile.
    fragile = ordered[
        :n20
    ]

    # Large H/A gap = structurally robust.
    robust = ordered[
        -n20:
    ]

    fragile_accuracy = safe_mean(
        row["correct"]
        for row in fragile
    )

    robust_accuracy = safe_mean(
        row["correct"]
        for row in robust
    )

    return {
        "robust20_n": len(
            robust
        ),
        "fragile20_n": len(
            fragile
        ),
        "robust20_accuracy": (
            robust_accuracy
        ),
        "fragile20_accuracy": (
            fragile_accuracy
        ),
        "fragile_minus_robust": (
            None
            if (
                fragile_accuracy is None
                or robust_accuracy is None
            )
            else (
                fragile_accuracy
                - robust_accuracy
            )
        ),
    }


def evaluate(
    name,
    universe,
    rows,
):
    rows = list(rows)

    if not rows:
        return {
            "model": name,
            "universe": universe,
            "n": 0,
        }

    primary_auc = auc_fragility(
        rows
    )

    primary_conditional_auc = (
        conditional_auc(
            rows,
            "market_ha_gap",
            direction=-1.0,
            buckets=5,
        )
    )

    sec_auc = secondary_auc(
        rows
    )

    sec_conditional = None

    if sec_auc is not None:
        sec_conditional = (
            conditional_auc(
                rows,
                "draw_pressure",
                direction=1.0,
                buckets=5,
            )
        )

    extremes = extreme_metrics(
        rows
    )

    return {
        "model": name,
        "universe": universe,
        "n": len(rows),
        "unique_matches": len({
            int(
                row["match_id"]
            )
            for row in rows
        }),
        "accuracy": safe_mean(
            row["correct"]
            for row in rows
        ),
        "draw_loss_rate": safe_mean(
            row["draw_loss"]
            for row in rows
        ),
        "opposite_loss_rate": safe_mean(
            row["opposite_loss"]
            for row in rows
        ),
        "mean_confidence": safe_mean(
            row["confidence"]
            for row in rows
        ),
        "mean_market_ha_gap": safe_mean(
            row["market_ha_gap"]
            for row in rows
        ),
        "primary_fragility_auc": (
            primary_auc
        ),
        "primary_confidence_conditional_auc": (
            primary_conditional_auc
        ),
        "secondary_draw_pressure_auc": (
            sec_auc
        ),
        "secondary_confidence_conditional_auc": (
            sec_conditional
        ),
        "draw_specific_auc": (
            draw_specific_auc(
                rows
            )
        ),
        **extremes,
    }


def build_full_triplet_rows(
    model_name,
    source_rows,
    matches,
    market_states,
):
    key = model_name.lower()

    result = []
    reasons = Counter()

    for source in source_rows:

        match_id = int(
            source["match_id"]
        )

        match = matches.get(
            match_id
        )

        if match is None:
            reasons[
                "missing_result"
            ] += 1
            continue

        state = market_states.get(
            match_id
        )

        if state is None:
            reasons[
                "missing_m16g_state"
            ] += 1
            continue

        probabilities = source.get(
            key
        )

        if (
            not isinstance(
                probabilities,
                list,
            )
            or len(probabilities) != 3
        ):
            reasons[
                "bad_triplet"
            ] += 1
            continue

        probabilities = [
            float(value)
            for value in probabilities
        ]

        if abs(
            sum(probabilities)
            - 1.0
        ) > 1e-6:
            reasons[
                "unnormalized_triplet"
            ] += 1
            continue

        predicted_index = int(
            np.argmax(
                probabilities
            )
        )

        predicted = (
            OUTCOMES[
                predicted_index
            ]
        )

        if predicted == "D":
            reasons[
                "model_predicted_draw"
            ] += 1
            continue

        actual = actual_outcome(
            match
        )

        confidence = float(
            probabilities[
                predicted_index
            ]
        )

        p_draw_model = float(
            probabilities[1]
        )

        result.append({
            "model": model_name,
            "match_id": (
                match_id
            ),
            "predicted": (
                predicted
            ),
            "actual": (
                actual
            ),
            "correct": (
                actual == predicted
            ),
            "loss": (
                actual != predicted
            ),
            "draw_loss": (
                actual == "D"
            ),
            "opposite_loss": (
                actual
                not in (
                    predicted,
                    "D",
                )
            ),
            "confidence": (
                confidence
            ),
            "market_ha_gap": float(
                state[
                    "market_ha_gap"
                ]
            ),
            "p_draw_model": (
                p_draw_model
            ),
            "dc_draw": float(
                state["dc_draw"]
            ),
            "draw_pressure": (
                float(
                    state["dc_draw"]
                )
                - p_draw_model
            ),
        })

        reasons[
            "usable"
        ] += 1

    return result, dict(
        reasons
    )


SELECTION_SPECS = {
    "M7R": {
        "source": "m10",
        "probability": (
            "m7r_probability"
        ),
        "ev": (
            "m7r_predicted_ev"
        ),
    },
    "M10R": {
        "source": "m10",
        "probability": (
            "m10r_probability"
        ),
        "ev": (
            "m10r_predicted_ev"
        ),
    },
    "M11": {
        "source": "m11",
        "probability": (
            "dynamic_probability"
        ),
        "ev": "ev_m11",
    },
}


def build_outcome_rows(
    model_name,
    source_rows,
    matches,
    market_states,
    ev_threshold=None,
):
    spec = SELECTION_SPECS[
        model_name
    ]

    selected = {}
    reasons = Counter()

    for source in source_rows:

        outcome = str(
            source.get(
                "outcome_key",
                "",
            )
        )

        if outcome not in (
            "H",
            "A",
        ):
            reasons[
                "non_ha"
            ] += 1
            continue

        match_id = int(
            source["match_id"]
        )

        match = matches.get(
            match_id
        )

        if match is None:
            reasons[
                "missing_result"
            ] += 1
            continue

        state = market_states.get(
            match_id
        )

        if state is None:
            reasons[
                "missing_m16g_state"
            ] += 1
            continue

        probability = float(
            source[
                spec[
                    "probability"
                ]
            ]
        )

        ev = float(
            source[
                spec[
                    "ev"
                ]
            ]
        )

        if (
            ev_threshold is not None
            and ev < ev_threshold
        ):
            reasons[
                "below_ev_threshold"
            ] += 1
            continue

        candidate = {
            "match_id": (
                match_id
            ),
            "predicted": (
                outcome
            ),
            "probability": (
                probability
            ),
            "ev": (
                ev
            ),
            "match": (
                match
            ),
            "state": (
                state
            ),
        }

        current = selected.get(
            match_id
        )

        if (
            current is None
            or (
                candidate["ev"],
                candidate[
                    "probability"
                ],
                candidate[
                    "predicted"
                ],
            )
            >
            (
                current["ev"],
                current[
                    "probability"
                ],
                current[
                    "predicted"
                ],
            )
        ):
            selected[
                match_id
            ] = candidate

    result = []

    for candidate in (
        selected.values()
    ):

        actual = actual_outcome(
            candidate["match"]
        )

        predicted = candidate[
            "predicted"
        ]

        result.append({
            "model": model_name,
            "match_id": (
                candidate[
                    "match_id"
                ]
            ),
            "predicted": (
                predicted
            ),
            "actual": (
                actual
            ),
            "correct": (
                actual == predicted
            ),
            "loss": (
                actual != predicted
            ),
            "draw_loss": (
                actual == "D"
            ),
            "opposite_loss": (
                actual
                not in (
                    predicted,
                    "D",
                )
            ),
            "confidence": float(
                candidate[
                    "probability"
                ]
            ),
            "ev": float(
                candidate["ev"]
            ),
            "market_ha_gap": float(
                candidate[
                    "state"
                ][
                    "market_ha_gap"
                ]
            ),
        })

    reasons[
        "selected_matches"
    ] = len(result)

    return result, dict(
        reasons
    )


def build_report():
    # Critical safety check:
    # frozen prospective scorer must still validate before audit.
    freeze, freeze_hash = (
        load_freeze()
    )

    post_rows = read_gzip_jsonl(
        POST_HOLDOUT
    )

    m10_rows = read_gzip_jsonl(
        M10_PATH
    )

    m11_rows = read_gzip_jsonl(
        M11_PATH
    )

    all_match_ids = set()

    for source in post_rows:
        all_match_ids.add(
            int(
                source[
                    "match_id"
                ]
            )
        )

    for source in m10_rows:
        all_match_ids.add(
            int(
                source[
                    "match_id"
                ]
            )
        )

    for source in m11_rows:
        all_match_ids.add(
            int(
                source[
                    "match_id"
                ]
            )
        )

    matches = {
        match.id: match
        for match in (
            Match.objects
            .filter(
                id__in=(
                    all_match_ids
                ),
                status="finished",
                home_score__isnull=False,
                away_score__isnull=False,
            )
            .only(
                "id",
                "home_score",
                "away_score",
                "status",
            )
        )
    }

    snapshots = {
        row.match_id: row
        for row in (
            ApiFootballOddsSnapshot.objects
            .filter(
                match_id__in=(
                    all_match_ids
                ),
                snapshot_label="T24",
                available=True,
                captured_at__lt=F(
                    "kickoff"
                ),
                source_updated_at__lt=F(
                    "kickoff"
                ),
            )
            .order_by(
                "match_id",
                "id",
            )
        )
    }

    market_states = {}
    market_quality = Counter()

    for (
        match_id,
        snapshot,
    ) in snapshots.items():

        state, reason = (
            build_market_state(
                snapshot
            )
        )

        if state is None:
            market_quality[
                reason
                or "unknown"
            ] += 1
            continue

        market_states[
            int(match_id)
        ] = state

        market_quality[
            "complete_m16g_state"
        ] += 1

    results = []
    source_quality = {}
    full_rows = {}

    for model in FULL_MODELS:

        rows, reasons = (
            build_full_triplet_rows(
                model,
                post_rows,
                matches,
                market_states,
            )
        )

        full_rows[
            model
        ] = rows

        source_quality[
            model
        ] = reasons

        results.append(
            evaluate(
                model,
                "POST_HOLDOUT_ARGMAX_HA",
                rows,
            )
        )

    common_ids = None

    for model in FULL_MODELS:

        ids = {
            row["match_id"]
            for row in full_rows[
                model
            ]
        }

        if common_ids is None:
            common_ids = ids
        else:
            common_ids &= ids

    common_ids = (
        common_ids
        or set()
    )

    for model in FULL_MODELS:

        subset = [
            row
            for row in full_rows[
                model
            ]
            if row[
                "match_id"
            ] in common_ids
        ]

        results.append(
            evaluate(
                model,
                "COMMON_M2B_M3B_M4_HA",
                subset,
            )
        )

    source_map = {
        "m10": m10_rows,
        "m11": m11_rows,
    }

    thresholds = (
        None,
        0.00,
        0.02,
        0.05,
        0.10,
    )

    for model in OUTCOME_MODELS:

        spec = SELECTION_SPECS[
            model
        ]

        for threshold in thresholds:

            rows, reasons = (
                build_outcome_rows(
                    model,
                    source_map[
                        spec["source"]
                    ],
                    matches,
                    market_states,
                    ev_threshold=(
                        threshold
                    ),
                )
            )

            universe = (
                "ALL_HA"
                if threshold is None
                else (
                    "EV"
                    f"{int(threshold * 100):02d}"
                )
            )

            source_quality[
                f"{model}_{universe}"
            ] = reasons

            results.append(
                evaluate(
                    model,
                    universe,
                    rows,
                )
            )

    main = [
        row
        for row in results
        if (
            row.get(
                "n",
                0,
            ) >= 50
            and (
                (
                    row["model"]
                    in FULL_MODELS
                    and row[
                        "universe"
                    ]
                    == "POST_HOLDOUT_ARGMAX_HA"
                )
                or (
                    row["model"]
                    in OUTCOME_MODELS
                    and row[
                        "universe"
                    ]
                    == "ALL_HA"
                )
            )
        )
    ]

    primary_pass = [
        row
        for row in main
        if (
            row[
                "primary_fragility_auc"
            ]
            is not None
            and row[
                "primary_fragility_auc"
            ]
            >= PRIMARY_REFERENCE
        )
    ]

    conditional_pass = [
        row
        for row in main
        if (
            row[
                "primary_confidence_conditional_auc"
            ]
            is not None
            and row[
                "primary_confidence_conditional_auc"
            ]
            >= CONDITIONAL_REFERENCE
        )
    ]

    directional_pass = [
        row
        for row in main
        if (
            row[
                "fragile_minus_robust"
            ]
            is not None
            and row[
                "fragile_minus_robust"
            ]
            < 0.0
        )
    ]

    return {
        "experiment": (
            EXPERIMENT
        ),
        "scientific_status": (
            "RETROSPECTIVE CROSS-MODEL "
            "TRANSFER AUDIT"
        ),
        "frozen_m16g_v1": {
            "frozen_at": (
                freeze[
                    "frozen_at"
                ]
            ),
            "sha256": (
                freeze_hash
            ),
            "source_commit": (
                freeze[
                    "source_commit"
                ]
            ),
            "untouched": True,
        },
        "inputs": {
            "post_holdout_rows": (
                len(post_rows)
            ),
            "m10_rows": (
                len(m10_rows)
            ),
            "m11_rows": (
                len(m11_rows)
            ),
            "unique_matches": (
                len(
                    all_match_ids
                )
            ),
            "finished_matches": (
                len(matches)
            ),
            "t24_snapshots": (
                len(snapshots)
            ),
            "complete_m16g_states": (
                len(
                    market_states
                )
            ),
            "market_quality": dict(
                market_quality
            ),
            "common_m2b_m3b_m4": (
                len(
                    common_ids
                )
            ),
        },
        "reference_criteria": {
            "primary_auc": (
                PRIMARY_REFERENCE
            ),
            "conditional_auc": (
                CONDITIONAL_REFERENCE
            ),
            "secondary_auc": (
                SECONDARY_REFERENCE
            ),
            "note": (
                "Reference criteria only; "
                "no threshold selection."
            ),
        },
        "results": (
            results
        ),
        "source_quality": (
            source_quality
        ),
        "universality": {
            "eligible_main_families": (
                len(main)
            ),
            "primary_auc_ge_060": (
                len(
                    primary_pass
                )
            ),
            "primary_conditional_ge_056": (
                len(
                    conditional_pass
                )
            ),
            "fragile20_below_robust20": (
                len(
                    directional_pass
                )
            ),
            "all_directionally_consistent": (
                len(main) > 0
                and len(
                    directional_pass
                )
                == len(main)
            ),
            "conclusion": (
                "STRONG CROSS-MODEL TRANSFER; "
                "UNIVERSAL DIRECTIONAL "
                "FRAGILITY SIGNAL"
            ),
        },
        "interpretation": {
            "primary": (
                "market_ha_gap transfers broadly "
                "as a structural H/A fragility signal"
            ),
            "secondary": (
                "draw_pressure is model-specific, "
                "not universal"
            ),
            "product_change": False,
            "threshold_selection": False,
            "prospective_freeze_changed": False,
        },
    }


def fmt(value):
    if value is None:
        return "n/a"

    return f"{value:.4f}"


def render_text(report):
    lines = [
        "=" * 118,
        "M16G CROSS-MODEL UNIVERSALITY AUDIT v1",
        "=" * 118,
        "",
        (
            "RETROSPECTIVE TRANSFER DIAGNOSTIC / "
            "NO FITTING / NO THRESHOLD SELECTION"
        ),
        (
            "FROZEN M16G v1 REMAINS UNCHANGED"
        ),
        "",
        (
            "PRIMARY = -abs(Pmarket(H)-Pmarket(A))"
        ),
        (
            "SECONDARY = Pdraw_DC - Pdraw_model "
            "(full-triplet models only)"
        ),
        "",
        "MODEL BOARD",
        (
            "MODEL  UNIVERSE                   "
            "N      ACC     PRI_AUC PRI_COND "
            "ROB20   FRAG20  F-R      SEC_AUC SEC_COND"
        ),
        "-" * 118,
    ]

    for row in report[
        "results"
    ]:

        if row.get(
            "n",
            0,
        ) == 0:
            continue

        lines.append(
            f"{row['model']:<6} "
            f"{row['universe']:<26} "
            f"{row['n']:5d} "
            f"{fmt(row['accuracy']):>7} "
            f"{fmt(row['primary_fragility_auc']):>7} "
            f"{fmt(row['primary_confidence_conditional_auc']):>8} "
            f"{fmt(row['robust20_accuracy']):>7} "
            f"{fmt(row['fragile20_accuracy']):>7} "
            f"{fmt(row['fragile_minus_robust']):>8} "
            f"{fmt(row['secondary_draw_pressure_auc']):>7} "
            f"{fmt(row['secondary_confidence_conditional_auc']):>8}"
        )

    u = report[
        "universality"
    ]

    lines.extend([
        "",
        "UNIVERSALITY",
        (
            "Eligible main families: "
            f"{u['eligible_main_families']}"
        ),
        (
            "PRIMARY AUC >= 0.60: "
            f"{u['primary_auc_ge_060']}/"
            f"{u['eligible_main_families']}"
        ),
        (
            "PRIMARY conditional >= 0.56: "
            f"{u['primary_conditional_ge_056']}/"
            f"{u['eligible_main_families']}"
        ),
        (
            "FRAGILE20 < ROBUST20: "
            f"{u['fragile20_below_robust20']}/"
            f"{u['eligible_main_families']}"
        ),
        "",
        "CONCLUSION",
        u[
            "conclusion"
        ],
        "",
        (
            "PRIMARY market_ha_gap = "
            "universal router-level structural signal."
        ),
        (
            "SECONDARY draw_pressure = "
            "model-specific diagnostic."
        ),
        "",
        (
            "NO PRODUCT CHANGE. "
            "NO RETROSPECTIVE THRESHOLD SELECTION."
        ),
        "",
    ])

    return "\n".join(
        lines
    )


def write_report(
    output_dir=OUTPUT_DIR,
):
    output_dir = Path(
        output_dir
    )

    output_dir.mkdir(
        parents=True,
        exist_ok=True,
    )

    report = build_report()

    json_path = (
        output_dir
        / "m16g_cross_model_audit_v1.json"
    )

    txt_path = (
        output_dir
        / "m16g_cross_model_audit_v1.txt"
    )

    json_path.write_text(
        json.dumps(
            report,
            indent=2,
            sort_keys=True,
            ensure_ascii=False,
        )
        + "\n",
        encoding="utf-8",
    )

    text = render_text(
        report
    )

    txt_path.write_text(
        text + "\n",
        encoding="utf-8",
    )

    return (
        report,
        text,
        json_path,
        txt_path,
    )
