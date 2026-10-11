from __future__ import annotations

import hashlib
import json
from collections import defaultdict
from pathlib import Path

from predictions.services.model_arena.predictability_engine_v2_baseline import (
    make_folds,
    read_jsonl_gz,
    write_jsonl_gz,
)

from predictions.services.model_arena.predictability_engine_v2_pairwise_router import (
    MARKETS,
    PAIR_TEMPORAL,
    pair_metrics,
    pipeline,
    score_match,
    selector_by_fold,
    selector_metrics,
    training_pairs,
)

from predictions.services.model_arena.predictability_engine_v2_pairwise_router_v2 import (
    PAIR_RICH_LOCAL,
    build_rows,
    verify_expansion,
)

from predictions.services.model_arena.predictability_engine_v2_baseline import (
    verify_freeze,
)


EXPERIMENT = (
    "predictability_engine_v2_"
    "pairwise_router_v3_match_context"
)

CONTEXT_ROOT = Path(
    "artifacts/model_lab/"
    "predictability_engine_v2/"
    "match_context_foundation_v1"
)

CONTEXT_PATH = (
    CONTEXT_ROOT
    / "context.jsonl.gz"
)

CONTEXT_REPORT = (
    CONTEXT_ROOT
    / "report.json"
)

ROOT = Path(
    "artifacts/model_lab/"
    "predictability_engine_v2/"
    "pairwise_router_v3_match_context"
)

OOF_PATH = ROOT / "oof_predictions.jsonl.gz"
PAIR_PATH = ROOT / "oof_pairwise.jsonl.gz"
REPORT_JSON = ROOT / "report.json"
REPORT_TXT = ROOT / "report.txt"


# ============================================================
# INPUT INTEGRITY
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


def verify_context():
    report = json.loads(
        CONTEXT_REPORT.read_text(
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
        CONTEXT_PATH
    )

    if actual != expected:
        raise RuntimeError(
            "Match Context artifact changed: "
            f"{expected} != {actual}"
        )

    if report[
        "integrity"
    ][
        "status"
    ] != "PASS":
        raise RuntimeError(
            "Match Context integrity failed"
        )

    return report


# ============================================================
# HELPERS
# ============================================================


def num(value):
    if value is None:
        return None

    return float(value)


def safe_sum(
    *values,
):
    values = [
        float(value)
        for value in values
        if value is not None
    ]

    if not values:
        return None

    return sum(values)


def owner_features(
    x,
    *,
    current_market,
    owner_market,
    values,
):
    """
    Candidate-local encoding.

    A match-level context value must not be copied
    identically onto all three candidates, otherwise
    it disappears in pairwise subtraction.
    """

    for name, value in (
        values.items()
    ):
        x[name] = (
            num(value)
            if (
                current_market
                == owner_market
                and value is not None
            )
            else 0.0
        )


# ============================================================
# MARKET-SPECIFIC MATCH CONTEXT
# ============================================================


X1_CONTEXT = (
    "mc_x1_elo_diff",
    "mc_x1_elo_expected_home",
    "mc_x1_ppg10_diff",
    "mc_x1_venue_ppg10_diff",
    "mc_x1_goal_diff10_gap",
    "mc_x1_recent_draw",
    "mc_x1_tournament_home_win50",
    "mc_x1_tournament_draw50",
    "mc_x1_tournament_away_win50",
    "mc_x1_season_draw",
    "mc_x1_rest_diff",
    "mc_x1_matches7_diff",
)


OU_CONTEXT = (
    "mc_ou_recent_total_goals",
    "mc_ou_recent_over25",
    "mc_ou_home_total_goals10",
    "mc_ou_away_total_goals10",
    "mc_ou_home_over25_10",
    "mc_ou_away_over25_10",
    "mc_ou_tournament_goals50",
    "mc_ou_tournament_over25_50",
    "mc_ou_season_goals",
    "mc_ou_season_over25",
    "mc_ou_attack_pressure",
    "mc_ou_matches7_total",
)


BTTS_CONTEXT = (
    "mc_btts_recent_btts",
    "mc_btts_home_btts10",
    "mc_btts_away_btts10",
    "mc_btts_home_gf10",
    "mc_btts_home_ga10",
    "mc_btts_away_gf10",
    "mc_btts_away_ga10",
    "mc_btts_tournament_btts50",
    "mc_btts_season_btts",
    "mc_btts_total_goals",
    "mc_btts_attack_floor",
    "mc_btts_matches7_total",
)


MATCH_CONTEXT_FEATURES = (
    *X1_CONTEXT,
    *OU_CONTEXT,
    *BTTS_CONTEXT,
)


def add_match_context(
    row,
    context,
):
    market = row[
        "market"
    ]

    x = row[
        "features"
    ]

    team = context[
        "team"
    ]

    schedule = context[
        "schedule"
    ]

    competition = context[
        "competition"
    ]

    matchup = context[
        "matchup"
    ]

    # --------------------------------------------------------
    # 1X2
    # --------------------------------------------------------

    owner_features(
        x,
        current_market=market,
        owner_market="1X2",
        values={
            "mc_x1_elo_diff":
                matchup[
                    "elo_diff"
                ],

            "mc_x1_elo_expected_home":
                matchup[
                    "elo_expected_home"
                ],

            "mc_x1_ppg10_diff":
                matchup[
                    "ppg10_diff"
                ],

            "mc_x1_venue_ppg10_diff":
                matchup[
                    "venue_ppg10_diff"
                ],

            "mc_x1_goal_diff10_gap":
                matchup[
                    "goal_diff10_gap"
                ],

            "mc_x1_recent_draw":
                matchup[
                    "recent_draw_propensity"
                ],

            "mc_x1_tournament_home_win50":
                competition[
                    "tournament_home_win_50"
                ],

            "mc_x1_tournament_draw50":
                competition[
                    "tournament_draw_50"
                ],

            "mc_x1_tournament_away_win50":
                competition[
                    "tournament_away_win_50"
                ],

            "mc_x1_season_draw":
                competition[
                    "season_draw_rate"
                ],

            "mc_x1_rest_diff":
                matchup[
                    "rest_days_diff"
                ],

            "mc_x1_matches7_diff":
                matchup[
                    "matches_7d_diff"
                ],
        },
    )

    # --------------------------------------------------------
    # OU25
    # --------------------------------------------------------

    attack_pressure = safe_sum(
        matchup[
            "home_attack_vs_away_defence"
        ],
        matchup[
            "away_attack_vs_home_defence"
        ],
    )

    matches7_total = safe_sum(
        schedule[
            "home_matches_7d"
        ],
        schedule[
            "away_matches_7d"
        ],
    )

    owner_features(
        x,
        current_market=market,
        owner_market="OU25",
        values={
            "mc_ou_recent_total_goals":
                matchup[
                    "recent_total_goals_proxy"
                ],

            "mc_ou_recent_over25":
                matchup[
                    "recent_over25_propensity"
                ],

            "mc_ou_home_total_goals10":
                team[
                    "home_total_goals_10"
                ],

            "mc_ou_away_total_goals10":
                team[
                    "away_total_goals_10"
                ],

            "mc_ou_home_over25_10":
                team[
                    "home_over25_10"
                ],

            "mc_ou_away_over25_10":
                team[
                    "away_over25_10"
                ],

            "mc_ou_tournament_goals50":
                competition[
                    "tournament_goals_50"
                ],

            "mc_ou_tournament_over25_50":
                competition[
                    "tournament_over25_50"
                ],

            "mc_ou_season_goals":
                competition[
                    "season_goals_per_match"
                ],

            "mc_ou_season_over25":
                competition[
                    "season_over25_rate"
                ],

            "mc_ou_attack_pressure":
                attack_pressure,

            "mc_ou_matches7_total":
                matches7_total,
        },
    )

    # --------------------------------------------------------
    # BTTS
    # --------------------------------------------------------

    attack_a = (
        matchup[
            "home_attack_vs_away_defence"
        ]
    )

    attack_b = (
        matchup[
            "away_attack_vs_home_defence"
        ]
    )

    attack_floor = (
        min(
            float(attack_a),
            float(attack_b),
        )
        if (
            attack_a is not None
            and attack_b is not None
        )
        else None
    )

    owner_features(
        x,
        current_market=market,
        owner_market="BTTS",
        values={
            "mc_btts_recent_btts":
                matchup[
                    "recent_btts_propensity"
                ],

            "mc_btts_home_btts10":
                team[
                    "home_btts_10"
                ],

            "mc_btts_away_btts10":
                team[
                    "away_btts_10"
                ],

            "mc_btts_home_gf10":
                team[
                    "home_gf_10"
                ],

            "mc_btts_home_ga10":
                team[
                    "home_ga_10"
                ],

            "mc_btts_away_gf10":
                team[
                    "away_gf_10"
                ],

            "mc_btts_away_ga10":
                team[
                    "away_ga_10"
                ],

            "mc_btts_tournament_btts50":
                competition[
                    "tournament_btts_50"
                ],

            "mc_btts_season_btts":
                competition[
                    "season_btts_rate"
                ],

            "mc_btts_total_goals":
                matchup[
                    "recent_total_goals_proxy"
                ],

            "mc_btts_attack_floor":
                attack_floor,

            "mc_btts_matches7_total":
                matches7_total,
        },
    )


# ============================================================
# FEATURE SETS
# ============================================================


PAIR_CONTEXT_ONLY = (
    *PAIR_TEMPORAL,
    *MATCH_CONTEXT_FEATURES,
)


PAIR_RICH_MATCH_CONTEXT = (
    *PAIR_RICH_LOCAL,
    *MATCH_CONTEXT_FEATURES,
)


FEATURE_SETS = {
    "PAIR_RICH_LOCAL":
        PAIR_RICH_LOCAL,

    "PAIR_CONTEXT_ONLY":
        PAIR_CONTEXT_ONLY,

    "PAIR_RICH_MATCH_CONTEXT":
        PAIR_RICH_MATCH_CONTEXT,
}


# ============================================================
# DATA
# ============================================================


def build_context_rows():
    (
        rows,
        enriched,
        targets,
    ) = build_rows()

    contexts = read_jsonl_gz(
        CONTEXT_PATH
    )

    context_by_match = {
        int(
            row[
                "match_id"
            ]
        ):
            row
        for row in contexts
    }

    expected = {
        int(
            row[
                "match_id"
            ]
        )
        for row in enriched
    }

    if set(
        context_by_match
    ) != expected:
        missing = (
            expected
            - set(
                context_by_match
            )
        )

        extra = (
            set(
                context_by_match
            )
            - expected
        )

        raise RuntimeError(
            "Match Context population mismatch "
            f"missing={len(missing)} "
            f"extra={len(extra)}"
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

        context = (
            context_by_match[
                int(
                    row[
                        "match_id"
                    ]
                )
            ]
        )

        add_match_context(
            row,
            context,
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
    expansion = verify_expansion()
    context_report = (
        verify_context()
    )

    (
        rows,
        enriched,
        targets,
    ) = build_context_rows()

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
            match_id = int(
                row[
                    "match_id"
                ]
            )

            market = row[
                "market"
            ]

            valid_grouped[
                match_id
            ][market] = row

            output[
                (
                    match_id,
                    market,
                )
            ] = {
                "match_id":
                    match_id,

                "kickoff":
                    row[
                        "kickoff"
                    ],

                "decision_asof":
                    row[
                        "decision_asof"
                    ],

                "market":
                    market,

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

        "PAIR_RICH_LOCAL":
            "rank_pair_rich_local",

        "PAIR_CONTEXT_ONLY":
            "rank_pair_context_only",

        "PAIR_RICH_MATCH_CONTEXT":
            "rank_pair_rich_match_context",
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

    raw = (
        report_variants[
            "RAW_SUPPORT"
        ]
    )

    raw_wins = (
        raw[
            "selector"
        ][
            "wins"
        ]
    )

    raw_folds = {
        row[
            "fold"
        ]:
            row[
                "wins"
            ]
        for row in raw[
            "selector_by_fold"
        ]
    }

    for name in (
        "PAIR_RICH_LOCAL",
        "PAIR_CONTEXT_ONLY",
        "PAIR_RICH_MATCH_CONTEXT",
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

        selector[
            "delta_wins_vs_raw"
        ] = (
            selector[
                "wins"
            ]
            - raw_wins
        )

        improved = 0

        for fold in section[
            "selector_by_fold"
        ]:
            fold[
                "delta_wins_vs_raw"
            ] = (
                fold[
                    "wins"
                ]
                - raw_folds[
                    fold[
                        "fold"
                    ]
                ]
            )

            if (
                fold[
                    "delta_wins_vs_raw"
                ]
                > 0
            ):
                improved += 1

        selector[
            "improved_folds_vs_raw"
        ] = improved

        selector[
            "decision_gate_pass"
        ] = (
            selector[
                "wins"
            ] >= 355
            and improved >= 3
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

            "oof_rows":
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
                expansion[
                    "output"
                ][
                    "sha256"
                ],

            "match_context_sha256":
                context_report[
                    "output"
                ][
                    "sha256"
                ],
        },

        "feature_sets": {
            name:
                list(
                    features
                )
            for name, features
            in FEATURE_SETS.items()
        },

        "training":
            training_report,

        "variants":
            report_variants,

        "decision_gate": {
            "minimum_wins":
                355,

            "minimum_improved_folds":
                3,
        },

        "scientific_contract": {
            "pairwise_algorithm_changed":
                False,

            "new_information":
                "CAUSAL_MATCH_CONTEXT",

            "context_market_local":
                True,

            "walk_forward":
                True,

            "random_split":
                False,

            "threshold_tuning":
                False,

            "hyperparameter_tuning":
                False,

            "beton_used":
                False,

            "oddspapi_used":
                False,

            "standings_used":
                False,

            "statistics_used":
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
            "MAGICSCORE PREDICTABILITY ENGINE v2 "
            "— PAIRWISE ROUTER v3 MATCH CONTEXT"
        ),
        "=" * 112,
        "",
        (
            "SAME PAIRWISE ALGORITHM / "
            "NEW CAUSAL MATCH INFORMATION"
        ),
        (
            "EXPANDING WALK-FORWARD OOF / "
            "NO THRESHOLD OR HYPERPARAMETER TUNING"
        ),
        "",
        (
            f"Enriched matches: "
            f"{len(enriched)}"
        ),
        (
            f"Settled matches:  "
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
            f"{name:<26} "
            f"{len(features)}"
        )

    for name in (
        "RAW_SUPPORT",
        "PAIR_RICH_LOCAL",
        "PAIR_CONTEXT_ONLY",
        "PAIR_RICH_MATCH_CONTEXT",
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
                    f"ACC={selector['accuracy']:.4f} "
                    + (
                        (
                            f"DELTA_W="
                            f"{selector['delta_wins_vs_raw']:+d} "
                            f"IMPROVED_FOLDS="
                            f"{selector['improved_folds_vs_raw']}/5 "
                            f"GATE="
                            + (
                                "PASS"
                                if selector[
                                    "decision_gate_pass"
                                ]
                                else "FAIL"
                            )
                        )
                        if name != "RAW_SUPPORT"
                        else ""
                    )
                ),
            ]
        )

        folds = []

        for fold in section[
            "selector_by_fold"
        ]:
            if name == "RAW_SUPPORT":
                folds.append(
                    (
                        f"F{fold['fold']}="
                        f"{fold['wins']}/"
                        f"{fold['n']}"
                    )
                )

            else:
                folds.append(
                    (
                        f"F{fold['fold']}="
                        f"{fold['wins']}/"
                        f"{fold['n']} "
                        f"({fold['delta_wins_vs_raw']:+d})"
                    )
                )

        lines.append(
            "FOLDS "
            + " ".join(
                folds
            )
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
            "DECISION GATE",
            (
                "PASS = >=355/560 wins "
                "AND improvement in >=3/5 folds"
            ),
            "",
            "SCIENTIFIC CONTRACT",
            (
                "- algorithm and walk-forward "
                "geometry unchanged"
            ),
            (
                "- Match Context is genuinely new "
                "causal football information"
            ),
            (
                "- context is encoded market-locally "
                "so it survives pairwise subtraction"
            ),
            (
                "- standings/statistics/BETON/OddsPapi "
                "not used"
            ),
            (
                "- no threshold/hyperparameter tuning"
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
