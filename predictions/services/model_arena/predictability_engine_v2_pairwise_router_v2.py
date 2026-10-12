from __future__ import annotations

import hashlib
import json
from collections import Counter, defaultdict
from pathlib import Path
from statistics import pstdev

import numpy as np

from predictions.services.model_arena.predictability_engine_v2_baseline import (
    TARGET_PATH,
    build_long_rows,
    make_folds,
    read_jsonl_gz,
    verify_freeze,
    write_jsonl_gz,
)

from predictions.services.model_arena.predictability_engine_v2_pairwise_router import (
    MARKETS,
    PAIR_TEMPORAL,
    context_features,
    pair_metrics,
    pipeline,
    score_match,
    selector_by_fold,
    selector_metrics,
    training_pairs,
)


EXPERIMENT = (
    "predictability_engine_v2_"
    "pairwise_router_v2"
)

EXPANSION_ROOT = Path(
    "artifacts/model_lab/"
    "predictability_engine_v2/"
    "feature_expansion_v1"
)

ENRICHED_PATH = (
    EXPANSION_ROOT
    / "enriched_features.jsonl.gz"
)

EXPANSION_REPORT = (
    EXPANSION_ROOT
    / "report.json"
)

ROOT = Path(
    "artifacts/model_lab/"
    "predictability_engine_v2/"
    "pairwise_router_v2"
)

OOF_PATH = (
    ROOT
    / "oof_predictions.jsonl.gz"
)

PAIR_PATH = (
    ROOT
    / "oof_pairwise.jsonl.gz"
)

REPORT_JSON = (
    ROOT
    / "report.json"
)

REPORT_TXT = (
    ROOT
    / "report.txt"
)


# ============================================================
# VERIFY INPUT
# ============================================================


def sha256(path):
    h = hashlib.sha256()

    with open(path, "rb") as f:
        while True:
            chunk = f.read(
                1024 * 1024
            )

            if not chunk:
                break

            h.update(chunk)

    return h.hexdigest()


def verify_expansion():
    report = json.loads(
        EXPANSION_REPORT.read_text(
            encoding="utf-8"
        )
    )

    expected = (
        report[
            "output"
        ][
            "sha256"
        ]
    )

    actual = sha256(
        ENRICHED_PATH
    )

    if actual != expected:
        raise RuntimeError(
            "Feature Expansion artifact changed: "
            f"expected={expected} actual={actual}"
        )

    if not report[
        "population"
    ][
        "preserved"
    ]:
        raise RuntimeError(
            "Feature Expansion population "
            "was not preserved"
        )

    return report


# ============================================================
# HELPERS
# ============================================================


X1_INDEX = {
    "H": 0,
    "D": 1,
    "A": 2,
}


def f(value):
    if value is None:
        return None

    value = float(value)

    if not np.isfinite(value):
        return None

    return value


def side_value(
    vector,
    side,
):
    if vector is None:
        return None

    idx = X1_INDEX[
        side
    ]

    return f(
        vector[idx]
    )


def market_local(
    current_market,
    owner_market,
    value,
):
    """
    Important for pairwise ranking.

    Context must be attached to a candidate market.
    If the candidate does not own this feature, use
    zero rather than missing so the pairwise
    difference preserves the information.
    """
    if current_market != owner_market:
        return 0.0

    return f(value)


def selected_binary(
    yes_value,
    no_value,
    selection,
):
    if selection == "YES":
        return f(
            yes_value
        )

    if selection == "NO":
        return f(
            no_value
        )

    raise ValueError(
        selection
    )


def selected_over_under_gap(
    over_gap,
    selection,
):
    over_gap = f(
        over_gap
    )

    if over_gap is None:
        return None

    if selection == "OVER":
        return over_gap

    if selection == "UNDER":
        return -over_gap

    raise ValueError(
        selection
    )


# ============================================================
# DERIVED FOOTBALL STATE
# ============================================================


def derive_global_state(
    expansion,
):
    x1 = expansion[
        "x1"
    ]

    ou = expansion[
        "ou25"
    ]

    btts = expansion[
        "btts"
    ]

    # --------------------------
    # 1X2 ensemble
    # --------------------------

    core_vectors = [
        x1[
            "m2b"
        ],
        x1[
            "m3b"
        ],
        x1[
            "m4"
        ],
        x1[
            "fp3_avg"
        ],
    ]

    ensemble_all_values = []

    for vector in core_vectors:
        ensemble_all_values.extend(
            float(v)
            for v in vector
        )

    vector_dispersion = []

    for idx in range(3):
        values = [
            float(
                vector[idx]
            )
            for vector
            in core_vectors
        ]

        vector_dispersion.append(
            pstdev(values)
        )

    x1_ensemble_disagreement = (
        sum(
            vector_dispersion
        )
        / len(
            vector_dispersion
        )
    )

    x1_ha_gap = abs(
        float(
            x1[
                "v091_p_home"
            ]
        )
        - float(
            x1[
                "v091_p_away"
            ]
        )
    )

    # --------------------------
    # Goal state
    # --------------------------

    lambda_home = float(
        ou[
            "m2b_lambda_home"
        ]
    )

    lambda_away = float(
        ou[
            "m2b_lambda_away"
        ]
    )

    lambda_sum = (
        lambda_home
        + lambda_away
    )

    goal_balance = (
        abs(
            lambda_home
            - lambda_away
        )
        / lambda_sum
        if lambda_sum > 0
        else 0.0
    )

    # --------------------------
    # BTTS
    # --------------------------

    btts_yes = float(
        btts[
            "YES"
        ][
            "m13u_probability"
        ]
    )

    btts_no = float(
        btts[
            "NO"
        ][
            "m13u_probability"
        ]
    )

    btts_pair_sum = (
        btts_yes
        + btts_no
    )

    return {
        "ctx_draw_p":
            float(
                x1[
                    "v091_p_draw"
                ]
            ),

        "ctx_ha_gap":
            x1_ha_gap,

        "ctx_x1_ensemble_disagreement":
            x1_ensemble_disagreement,

        "ctx_goal_lambda":
            float(
                ou[
                    "m16d_lambda"
                ]
            ),

        "ctx_goal_balance":
            goal_balance,

        "ctx_ou25_over":
            float(
                ou[
                    "m16d_over_25"
                ]
            ),

        "ctx_btts_yes":
            (
                btts_yes
                / btts_pair_sum
                if btts_pair_sum > 0
                else 0.5
            ),
    }


CONTEXT_NAMES = (
    "ctx_draw_p",
    "ctx_ha_gap",
    "ctx_x1_ensemble_disagreement",
    "ctx_goal_lambda",
    "ctx_goal_balance",
    "ctx_ou25_over",
    "ctx_btts_yes",
)


def add_context_interactions(
    x,
    *,
    market,
    context,
):
    for name in CONTEXT_NAMES:
        value = float(
            context[
                name
            ]
        )

        for owner in MARKETS:
            suffix = (
                owner
                .lower()
                .replace(
                    "1x2",
                    "x1",
                )
            )

            x[
                f"{name}_{suffix}"
            ] = (
                value
                if market == owner
                else 0.0
            )


# ============================================================
# MARKET-SPECIFIC FEATURES
# ============================================================


X1_LOCAL_FEATURES = (
    "rich_x1_draw_p",
    "rich_x1_ha_gap",

    "rich_x1_selected_edge",
    "rich_x1_selected_dispersion",
    "rich_x1_selected_range",

    "rich_x1_selected_ensemble_spread",
    "rich_x1_selected_fp3_gap",

    "rich_x1_draw_edge",
    "rich_x1_max_abs_edge",
    "rich_x1_overround_excess",

    "rich_x1_rich_eligible",
)


OU_LOCAL_FEATURES = (
    "rich_ou_curve_15_25",
    "rich_ou_curve_25_35",

    "rich_ou_selected_market_gap",
    "rich_ou_selected_m2b_gap",
    "rich_ou_selected_joint_gap",

    "rich_ou_lambda_gap",
    "rich_ou_curvature",
    "rich_ou_market_lambda_spread",

    "rich_ou_lambda_balance",
    "rich_ou_abs_log_lambda_ratio",

    "rich_ou_bookmaker_count25",
)


BTTS_LOCAL_FEATURES = (
    "rich_btts_selected_raw_p",
    "rich_btts_pair_residual",

    "rich_btts_selected_correction",
    "rich_btts_selected_m2b_gap",
    "rich_btts_selected_market_gap",

    "rich_btts_selected_ev",
    "rich_btts_bookmaker_count",
    "rich_btts_median_odds",

    "rich_btts_lambda_sum",
    "rich_btts_attack_balance",
)


CONTEXT_FEATURES = tuple(
    f"{name}_{suffix}"
    for name in CONTEXT_NAMES
    for suffix in (
        "x1",
        "ou25",
        "btts",
    )
)


def add_rich_features(
    row,
    expansion,
):
    market = row[
        "market"
    ]

    selection = str(
        row[
            "selection"
        ]
    ).upper()

    x = row[
        "features"
    ]

    x1 = expansion[
        "x1"
    ]

    ou = expansion[
        "ou25"
    ]

    btts = expansion[
        "btts"
    ]

    # ========================================================
    # X1 LOCAL
    # ========================================================

    selected_name = {
        "H": "home",
        "D": "draw",
        "A": "away",
    }.get(
        selection
    )

    if market == "1X2":
        core_selected = [
            side_value(
                x1[name],
                selection,
            )
            for name in (
                "m2b",
                "m3b",
                "m4",
                "fp3_avg",
            )
        ]

        core_selected = [
            value
            for value in core_selected
            if value is not None
        ]

        selected_spread = (
            pstdev(
                core_selected
            )
            if len(
                core_selected
            ) > 1
            else 0.0
        )

        v091_selected = {
            "H":
                x1[
                    "v091_p_home"
                ],
            "D":
                x1[
                    "v091_p_draw"
                ],
            "A":
                x1[
                    "v091_p_away"
                ],
        }[
            selection
        ]

        fp3_selected = (
            side_value(
                x1[
                    "fp3_avg"
                ],
                selection,
            )
        )

        fp3_gap = (
            float(
                v091_selected
            )
            - float(
                fp3_selected
            )
        )

        draw_p = float(
            x1[
                "v091_p_draw"
            ]
        )

        ha_gap = abs(
            float(
                x1[
                    "v091_p_home"
                ]
            )
            - float(
                x1[
                    "v091_p_away"
                ]
            )
        )

        values = {
            "rich_x1_draw_p":
                draw_p,

            "rich_x1_ha_gap":
                ha_gap,

            "rich_x1_selected_edge":
                x1[
                    f"edge_{selected_name}"
                ],

            "rich_x1_selected_dispersion":
                x1[
                    f"dispersion_{selected_name}"
                ],

            "rich_x1_selected_range":
                x1[
                    f"range_{selected_name}"
                ],

            "rich_x1_selected_ensemble_spread":
                selected_spread,

            "rich_x1_selected_fp3_gap":
                fp3_gap,

            "rich_x1_draw_edge":
                x1[
                    "edge_draw"
                ],

            "rich_x1_max_abs_edge":
                x1[
                    "max_abs_edge"
                ],

            "rich_x1_overround_excess":
                (
                    float(
                        x1[
                            "median_overround"
                        ]
                    )
                    - 1.0
                ),

            "rich_x1_rich_eligible":
                float(
                    bool(
                        x1[
                            "m10v2_rich_eligible"
                        ]
                    )
                ),
        }

    else:
        values = {
            key: 0.0
            for key
            in X1_LOCAL_FEATURES
        }

    x.update(
        values
    )

    # ========================================================
    # OU25 LOCAL
    # ========================================================

    if market == "OU25":
        market_gap = (
            float(
                ou[
                    "m16d_over_25"
                ]
            )
            - float(
                ou[
                    "market_over_25"
                ]
            )
        )

        m2b_gap = (
            float(
                ou[
                    "m16d_over_25"
                ]
            )
            - float(
                ou[
                    "m2b_over_25"
                ]
            )
        )

        joint_gap = (
            float(
                ou[
                    "joint_over_25"
                ]
            )
            - float(
                ou[
                    "m16d_over_25"
                ]
            )
        )

        values = {
            "rich_ou_curve_15_25":
                (
                    float(
                        ou[
                            "m16d_over_15"
                        ]
                    )
                    - float(
                        ou[
                            "m16d_over_25"
                        ]
                    )
                ),

            "rich_ou_curve_25_35":
                (
                    float(
                        ou[
                            "m16d_over_25"
                        ]
                    )
                    - float(
                        ou[
                            "m16d_over_35"
                        ]
                    )
                ),

            "rich_ou_selected_market_gap":
                selected_over_under_gap(
                    market_gap,
                    selection,
                ),

            "rich_ou_selected_m2b_gap":
                selected_over_under_gap(
                    m2b_gap,
                    selection,
                ),

            "rich_ou_selected_joint_gap":
                selected_over_under_gap(
                    joint_gap,
                    selection,
                ),

            "rich_ou_lambda_gap":
                (
                    float(
                        ou[
                            "m16d_lambda"
                        ]
                    )
                    - float(
                        ou[
                            "market_lambda"
                        ]
                    )
                ),

            "rich_ou_curvature":
                ou[
                    "market_lambda_curvature"
                ],

            "rich_ou_market_lambda_spread":
                ou[
                    "market_lambda_spread"
                ],

            "rich_ou_lambda_balance":
                ou[
                    "m2b_lambda_balance"
                ],

            "rich_ou_abs_log_lambda_ratio":
                abs(
                    float(
                        ou[
                            "m2b_log_lambda_ratio"
                        ]
                    )
                ),

            "rich_ou_bookmaker_count25":
                ou[
                    "bookmaker_count_25"
                ],
        }

    else:
        values = {
            key: 0.0
            for key
            in OU_LOCAL_FEATURES
        }

    x.update(
        values
    )

    # ========================================================
    # BTTS LOCAL
    # ========================================================

    if market == "BTTS":
        yes = btts[
            "YES"
        ]

        no = btts[
            "NO"
        ]

        side = btts[
            selection
        ]

        pair_sum = (
            float(
                yes[
                    "m13u_probability"
                ]
            )
            + float(
                no[
                    "m13u_probability"
                ]
            )
        )

        lambda_home = float(
            side[
                "m2b_lambda_home"
            ]
        )

        lambda_away = float(
            side[
                "m2b_lambda_away"
            ]
        )

        lambda_sum = (
            lambda_home
            + lambda_away
        )

        attack_balance = (
            abs(
                lambda_home
                - lambda_away
            )
            / lambda_sum
            if lambda_sum > 0
            else 0.0
        )

        values = {
            "rich_btts_selected_raw_p":
                side[
                    "m13u_probability"
                ],

            "rich_btts_pair_residual":
                pair_sum - 1.0,

            "rich_btts_selected_correction":
                side[
                    "m13u_logit_correction"
                ],

            "rich_btts_selected_m2b_gap":
                (
                    float(
                        side[
                            "m13u_probability"
                        ]
                    )
                    - float(
                        side[
                            "m2b_btts_probability"
                        ]
                    )
                ),

            "rich_btts_selected_market_gap":
                (
                    float(
                        side[
                            "m13u_probability"
                        ]
                    )
                    - float(
                        side[
                            "market_probability"
                        ]
                    )
                ),

            "rich_btts_selected_ev":
                side[
                    "predicted_ev"
                ],

            "rich_btts_bookmaker_count":
                side[
                    "bookmaker_count"
                ],

            "rich_btts_median_odds":
                side[
                    "median_odds"
                ],

            "rich_btts_lambda_sum":
                lambda_sum,

            "rich_btts_attack_balance":
                attack_balance,
        }

    else:
        values = {
            key: 0.0
            for key
            in BTTS_LOCAL_FEATURES
        }

    x.update(
        values
    )

    # ========================================================
    # GLOBAL CONTEXT × MARKET
    # ========================================================

    context = derive_global_state(
        expansion
    )

    add_context_interactions(
        x,
        market=market,
        context=context,
    )


# ============================================================
# FEATURE SETS
# ============================================================


PAIR_RICH_LOCAL = (
    *PAIR_TEMPORAL,
    *X1_LOCAL_FEATURES,
    *OU_LOCAL_FEATURES,
    *BTTS_LOCAL_FEATURES,
)


PAIR_RICH_CONTEXT = (
    *PAIR_RICH_LOCAL,
    *CONTEXT_FEATURES,
)


FEATURE_SETS = {
    "PAIR_TEMPORAL":
        PAIR_TEMPORAL,

    "PAIR_RICH_LOCAL":
        PAIR_RICH_LOCAL,

    "PAIR_RICH_CONTEXT":
        PAIR_RICH_CONTEXT,
}


# ============================================================
# DATASET
# ============================================================


def build_rows():
    enriched = read_jsonl_gz(
        ENRICHED_PATH
    )

    targets = read_jsonl_gz(
        TARGET_PATH
    )

    expansion_by_match = {
        int(
            row[
                "match_id"
            ]
        ):
            row[
                "feature_expansion"
            ]
        for row in enriched
    }

    rows = build_long_rows(
        enriched,
        targets,
    )

    output = []

    for source in rows:
        row = {
            **source,

            "features":
                dict(
                    source[
                        "features"
                    ]
                ),
        }

        row[
            "features"
        ].update(
            context_features(
                row
            )
        )

        expansion = (
            expansion_by_match[
                int(
                    row[
                        "match_id"
                    ]
                )
            ]
        )

        add_rich_features(
            row,
            expansion,
        )

        output.append(
            row
        )

    return (
        output,
        enriched,
        targets,
    )


# ============================================================
# RUN
# ============================================================


def run():
    freeze = verify_freeze()
    expansion_report = (
        verify_expansion()
    )

    (
        rows,
        enriched,
        targets,
    ) = build_rows()

    folds = make_folds(
        rows,
        n_folds=5,
        initial_fraction=0.40,
    )

    output = {}
    pair_output = []
    training_report = []

    for fold in folds:
        train_rows = [
            row
            for row in rows
            if int(
                row[
                    "match_id"
                ]
            )
            in fold[
                "train_ids"
            ]
        ]

        valid_rows = [
            row
            for row in rows
            if int(
                row[
                    "match_id"
                ]
            )
            in fold[
                "valid_ids"
            ]
        ]

        valid_grouped = defaultdict(
            dict
        )

        for row in valid_rows:
            valid_grouped[
                int(
                    row[
                        "match_id"
                    ]
                )
            ][
                row[
                    "market"
                ]
            ] = row

            key = (
                int(
                    row[
                        "match_id"
                    ]
                ),
                row[
                    "market"
                ],
            )

            output[
                key
            ] = {
                "match_id":
                    row[
                        "match_id"
                    ],

                "kickoff":
                    row[
                        "kickoff"
                    ],

                "decision_asof":
                    row[
                        "decision_asof"
                    ],

                "market":
                    row[
                        "market"
                    ],

                "selection":
                    row[
                        "selection"
                    ],

                "actual":
                    row[
                        "actual"
                    ],

                "hit":
                    row[
                        "hit"
                    ],

                "fold":
                    fold[
                        "fold"
                    ],

                "raw_support":
                    float(
                        row[
                            "features"
                        ][
                            "model_support"
                        ]
                    ),
            }

        fold_report = {
            "fold":
                fold[
                    "fold"
                ],

            "train_matches":
                fold[
                    "train_matches"
                ],

            "valid_matches":
                fold[
                    "valid_matches"
                ],

            "variants":
                {},
        }

        for (
            variant,
            feature_names,
        ) in FEATURE_SETS.items():
            (
                X_train,
                y_train,
                counters,
            ) = training_pairs(
                train_rows,
                feature_names,
            )

            model = pipeline()

            model.fit(
                X_train,
                y_train,
            )

            fold_report[
                "variants"
            ][variant] = {
                "features":
                    len(
                        feature_names
                    ),

                "informative_pairs":
                    int(
                        counters[
                            "informative_pair"
                        ]
                    ),

                "symmetric_rows":
                    int(
                        len(
                            y_train
                        )
                    ),

                "tie_pairs":
                    int(
                        counters[
                            "tie_pair"
                        ]
                    ),
            }

            field = (
                "rank_"
                + variant.lower()
            )

            for match_id, markets in (
                valid_grouped.items()
            ):
                if set(
                    markets
                ) != set(
                    MARKETS
                ):
                    continue

                (
                    scores,
                    pair_probs,
                ) = score_match(
                    model,
                    markets,
                    feature_names,
                )

                for market in MARKETS:
                    output[
                        (
                            match_id,
                            market,
                        )
                    ][field] = (
                        float(
                            scores[
                                market
                            ]
                        )
                    )

                for pair in pair_probs:
                    pair_output.append(
                        {
                            "match_id":
                                match_id,

                            "kickoff":
                                markets[
                                    pair[
                                        "left_market"
                                    ]
                                ][
                                    "kickoff"
                                ],

                            "fold":
                                fold[
                                    "fold"
                                ],

                            "variant":
                                variant,

                            **pair,
                        }
                    )

        training_report.append(
            fold_report
        )

    predictions = sorted(
        output.values(),
        key=lambda row: (
            row[
                "kickoff"
            ],
            int(
                row[
                    "match_id"
                ]
            ),
            row[
                "market"
            ],
        ),
    )

    variants = {
        "RAW_SUPPORT":
            "raw_support",

        "PAIR_TEMPORAL":
            "rank_pair_temporal",

        "PAIR_RICH_LOCAL":
            "rank_pair_rich_local",

        "PAIR_RICH_CONTEXT":
            "rank_pair_rich_context",
    }

    report_variants = {}

    for name, field in (
        variants.items()
    ):
        selector = selector_metrics(
            predictions,
            field,
        )

        item = {
            "selector":
                selector,

            "selector_by_fold":
                selector_by_fold(
                    predictions,
                    field,
                ),
        }

        if name != "RAW_SUPPORT":
            subset = [
                row
                for row in pair_output
                if row[
                    "variant"
                ] == name
            ]

            item[
                "pairwise"
            ] = pair_metrics(
                subset,
                "p_left_better",
            )

        report_variants[
            name
        ] = item

    raw_wins = (
        report_variants[
            "RAW_SUPPORT"
        ][
            "selector"
        ][
            "wins"
        ]
    )

    for name in (
        "PAIR_TEMPORAL",
        "PAIR_RICH_LOCAL",
        "PAIR_RICH_CONTEXT",
    ):
        selector = (
            report_variants[
                name
            ][
                "selector"
            ]
        )

        selector[
            "delta_wins_vs_raw"
        ] = (
            selector[
                "wins"
            ]
            - raw_wins
        )

    report = {
        "schema_version":
            1,

        "experiment":
            EXPERIMENT,

        "status":
            "HISTORICAL_WALK_FORWARD_OOF",

        "population": {
            "enriched_matches":
                len(
                    enriched
                ),

            "settled_matches":
                len(
                    targets
                ),

            "oof_matches":
                len({
                    int(
                        row[
                            "match_id"
                        ]
                    )
                    for row
                    in predictions
                }),

            "oof_market_rows":
                len(
                    predictions
                ),
        },

        "input": {
            "candidate_freeze_at":
                freeze[
                    "frozen_at"
                ],

            "feature_expansion_sha256":
                expansion_report[
                    "output"
                ][
                    "sha256"
                ],
        },

        "training":
            training_report,

        "feature_sets": {
            name:
                list(
                    features
                )
            for name, features
            in FEATURE_SETS.items()
        },

        "variants":
            report_variants,

        "scientific_contract": {
            "algorithm_changed_from_pairwise_v1":
                False,

            "new_information_only":
                True,

            "market_context_interactions":
                True,

            "sparse_x1_m5_m6_used":
                False,

            "random_split":
                False,

            "threshold_tuning":
                False,

            "beton_used":
                False,

            "oddspapi_used":
                False,

            "rank_score_is_p_hit":
                False,
        },
    }

    ROOT.mkdir(
        parents=True,
        exist_ok=True,
    )

    write_jsonl_gz(
        OOF_PATH,
        predictions,
    )

    write_jsonl_gz(
        PAIR_PATH,
        pair_output,
    )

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

    lines = [
        (
            "MAGICSCORE "
            "PREDICTABILITY ENGINE v2 "
            "— PAIRWISE ROUTER v2"
        ),
        "=" * 108,
        "",
        (
            "SAME PAIRWISE ALGORITHM / "
            "NEW FOOTBALL STATE FEATURES"
        ),
        (
            "EXPANDING WALK-FORWARD OOF / "
            "NO THRESHOLD TUNING"
        ),
        "",
        (
            "Enriched matches: "
            f"{len(enriched)}"
        ),
        (
            "Settled matches:  "
            f"{len(targets)}"
        ),
        (
            "OOF matches:      "
            f"{report['population']['oof_matches']}"
        ),
        "",
        "FEATURE SET SIZE",
    ]

    for name, features in (
        FEATURE_SETS.items()
    ):
        lines.append(
            f"{name:<20} "
            f"{len(features)}"
        )

    for name in (
        "RAW_SUPPORT",
        "PAIR_TEMPORAL",
        "PAIR_RICH_LOCAL",
        "PAIR_RICH_CONTEXT",
    ):
        section = (
            report_variants[
                name
            ]
        )

        selector = (
            section[
                "selector"
            ]
        )

        geometry = (
            selector[
                "geometry"
            ]
        )

        lines.extend(
            [
                "",
                name,
                (
                    "SELECTOR "
                    f"N={selector['n']} "
                    f"W={selector['wins']} "
                    f"ACC="
                    f"{selector['accuracy']:.4f} "
                    + (
                        f"DELTA_W="
                        f"{selector.get('delta_wins_vs_raw',0):+d} "
                        if name
                        != "RAW_SUPPORT"
                        else ""
                    )
                    + "MARKETS="
                    f"{selector['selected_markets']}"
                ),
            ]
        )

        folds_text = " ".join(
            (
                f"F{x['fold']}="
                f"{x['accuracy']:.4f}"
            )
            for x in section[
                "selector_by_fold"
            ]
        )

        lines.append(
            "FOLDS "
            + folds_text
        )

        lines.append(
            (
                "ROUTING "
                f"1-CORRECT="
                f"{geometry['1']['wins']}/"
                f"{geometry['1']['n']} "
                f"({geometry['1']['accuracy']:.4f}) "
                f"2-CORRECT="
                f"{geometry['2']['wins']}/"
                f"{geometry['2']['n']} "
                f"({geometry['2']['accuracy']:.4f})"
            )
        )

        if name != "RAW_SUPPORT":
            pair = section[
                "pairwise"
            ]

            lines.append(
                (
                    "PAIRWISE "
                    f"N={pair['n']} "
                    f"ACC={pair['accuracy']:.4f} "
                    f"LL={pair['logloss']:.5f} "
                    f"BR={pair['brier']:.5f} "
                    f"AUC={pair['auc']:.5f}"
                )
            )

    lines.extend(
        [
            "",
            "SCIENTIFIC CONTRACT",
            (
                "- pairwise algorithm unchanged "
                "from Router v1"
            ),
            (
                "- only input football information "
                "was expanded"
            ),
            (
                "- context variables are interacted "
                "with candidate market identity"
            ),
            (
                "- sparse X1 m5/m6/rich layer excluded"
            ),
            (
                "- BETON/OddsPapi remain prospective"
            ),
            (
                "- no threshold or policy tuning"
            ),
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
