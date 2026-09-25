"""Run parameter-free M16F market goal-distribution reconstruction."""

from __future__ import annotations

from collections import Counter
from datetime import datetime
import gzip
import json
from pathlib import Path
from statistics import median

import numpy as np
from django.core.management.base import (
    BaseCommand,
    CommandError,
)
from django.db.models import F

from predictions.models import (
    ApiFootballOddsSnapshot,
)

from predictions.services.model_arena.btts_m13 import (
    no_vig as btts_no_vig,
    paired_market,
)
from predictions.services.model_arena.double_chance_m15 import (
    no_vig_1x2,
)
from predictions.services.model_arena.goal_distribution_m16d import (
    TARGET_LINES,
    joint_market_lambda,
    poisson_over,
)
from predictions.services.model_arena.goal_distribution_m16f import (
    CUTOFF,
    EXPERIMENT,
    InfeasibleGoalDistribution,
    binary_metrics,
    multiclass_metrics,
    poisson_1x2,
    solve_goal_split,
)
from predictions.services.model_arena.market_universe_audit import (
    normalize_snapshot,
)
from predictions.services.model_arena.totals_m14 import (
    no_vig as totals_no_vig,
    pair_two_way_market,
)


OUTPUT = Path(
    "artifacts/model_arena/"
    "goal_distribution_m16f_v0"
)

REPORT_JSON = (
    "m16f_market_reconstruction_v0.json"
)

REPORT_TXT = (
    "m16f_market_reconstruction_v0.txt"
)

ROWS_GZ = (
    "m16f_market_reconstruction_rows.jsonl.gz"
)


def _walk_bookmaker_blocks(
    node,
):
    """Yield bookmaker arrays from API-Football odds payload variants."""

    if isinstance(
        node,
        dict,
    ):
        bookmakers = node.get(
            "bookmakers"
        )

        if isinstance(
            bookmakers,
            list,
        ):
            yield bookmakers

        for value in (
            node.values()
        ):
            yield from (
                _walk_bookmaker_blocks(
                    value
                )
            )

    elif isinstance(
        node,
        list,
    ):
        for value in node:
            yield from (
                _walk_bookmaker_blocks(
                    value
                )
            )


def _canonical_1x2_side(
    value,
):
    value = str(
        value or ""
    ).strip().upper()

    aliases = {
        "HOME": "HOME",
        "1": "HOME",
        "DRAW": "DRAW",
        "X": "DRAW",
        "AWAY": "AWAY",
        "2": "AWAY",
    }

    return aliases.get(
        value
    )


def extract_1x2(
    raw_data,
):
    """Median complete-bookmaker Match Winner 1X2 consensus."""

    if isinstance(
        raw_data,
        str,
    ):
        try:
            raw_data = (
                json.loads(
                    raw_data
                )
            )
        except json.JSONDecodeError:
            return None

    quotes = {
        "HOME": [],
        "DRAW": [],
        "AWAY": [],
    }

    complete_books = 0

    for bookmakers in (
        _walk_bookmaker_blocks(
            raw_data
        )
    ):
        for bookmaker in bookmakers:
            if not isinstance(
                bookmaker,
                dict,
            ):
                continue

            bets = bookmaker.get(
                "bets"
            )

            if not isinstance(
                bets,
                list,
            ):
                continue

            for bet in bets:
                if not isinstance(
                    bet,
                    dict,
                ):
                    continue

                name = str(
                    bet.get(
                        "name"
                    )
                    or ""
                ).strip().upper()

                if name not in (
                    "MATCH WINNER",
                    "MATCH RESULT",
                    "1X2",
                ):
                    continue

                values = bet.get(
                    "values"
                )

                if not isinstance(
                    values,
                    list,
                ):
                    continue

                book = {}

                for item in values:
                    if not isinstance(
                        item,
                        dict,
                    ):
                        continue

                    side = (
                        _canonical_1x2_side(
                            item.get(
                                "value"
                            )
                        )
                    )

                    if side is None:
                        continue

                    try:
                        odds = float(
                            item.get(
                                "odd"
                            )
                        )
                    except (
                        TypeError,
                        ValueError,
                    ):
                        continue

                    if (
                        not np.isfinite(
                            odds
                        )
                        or odds <= 1.0
                    ):
                        continue

                    book[side] = odds

                if set(
                    book
                ) != {
                    "HOME",
                    "DRAW",
                    "AWAY",
                }:
                    continue

                complete_books += 1

                for side in (
                    "HOME",
                    "DRAW",
                    "AWAY",
                ):
                    quotes[
                        side
                    ].append(
                        book[side]
                    )

    if not complete_books:
        return None

    odds_home = float(
        median(
            quotes["HOME"]
        )
    )

    odds_draw = float(
        median(
            quotes["DRAW"]
        )
    )

    odds_away = float(
        median(
            quotes["AWAY"]
        )
    )

    (
        p_home,
        p_draw,
        p_away,
    ) = no_vig_1x2(
        odds_home,
        odds_draw,
        odds_away,
    )

    return {
        "p_home": float(
            p_home
        ),
        "p_draw": float(
            p_draw
        ),
        "p_away": float(
            p_away
        ),
        "odds_home": (
            odds_home
        ),
        "odds_draw": (
            odds_draw
        ),
        "odds_away": (
            odds_away
        ),
        "bookmaker_count": (
            complete_books
        ),
    }


def write_gzip_jsonl(
    path,
    rows,
):
    path = Path(path)

    with path.open(
        "wb"
    ) as raw:
        with gzip.GzipFile(
            filename="",
            mode="wb",
            fileobj=raw,
            mtime=0,
        ) as stream:
            for row in rows:
                stream.write(
                    (
                        json.dumps(
                            row,
                            sort_keys=True,
                            separators=(
                                ",",
                                ":",
                            ),
                            allow_nan=False,
                        )
                        + "\n"
                    ).encode(
                        "utf-8"
                    )
                )


def atomic_json(
    path,
    payload,
):
    path = Path(path)

    tmp = path.with_suffix(
        path.suffix + ".tmp"
    )

    tmp.write_text(
        json.dumps(
            payload,
            indent=2,
            sort_keys=True,
            allow_nan=False,
        )
        + "\n",
        encoding="utf-8",
    )

    tmp.replace(path)


def label(
    home_goals,
    away_goals,
):
    if home_goals > away_goals:
        return "HOME"

    if home_goals < away_goals:
        return "AWAY"

    return "DRAW"


def score_section(
    rows,
):
    if not rows:
        return {
            "n": 0,
        }

    labels = [
        row[
            "actual_1x2"
        ]
        for row in rows
    ]

    market_probabilities = [
        [
            row[
                "market_p_home"
            ],
            row[
                "market_p_draw"
            ],
            row[
                "market_p_away"
            ],
        ]
        for row in rows
    ]

    model_probabilities = [
        [
            row[
                "m16f_p_home"
            ],
            row[
                "m16f_p_draw"
            ],
            row[
                "m16f_p_away"
            ],
        ]
        for row in rows
    ]

    market_metrics = (
        multiclass_metrics(
            labels,
            market_probabilities,
        )
    )

    m16f_metrics = (
        multiclass_metrics(
            labels,
            model_probabilities,
        )
    )

    probability_gaps = np.asarray(
        [
            [
                row[
                    "m16f_p_home"
                ]
                - row[
                    "market_p_home"
                ],
                row[
                    "m16f_p_draw"
                ]
                - row[
                    "market_p_draw"
                ],
                row[
                    "m16f_p_away"
                ]
                - row[
                    "market_p_away"
                ],
            ]
            for row in rows
        ],
        dtype=float,
    )

    btts_y = [
        row["btts_hit"]
        for row in rows
    ]

    market_btts = (
        binary_metrics(
            btts_y,
            [
                row[
                    "market_btts_yes"
                ]
                for row in rows
            ],
        )
    )

    m16f_btts = (
        binary_metrics(
            btts_y,
            [
                row[
                    "m16f_btts_yes"
                ]
                for row in rows
            ],
        )
    )

    totals = {}

    for line in TARGET_LINES:
        suffix = str(
            line
        ).replace(
            ".",
            ""
        )

        y = [
            row[
                f"over_{suffix}_hit"
            ]
            for row in rows
        ]

        native = (
            binary_metrics(
                y,
                [
                    row[
                        f"market_over_{suffix}"
                    ]
                    for row in rows
                ],
            )
        )

        joint = (
            binary_metrics(
                y,
                [
                    row[
                        f"joint_over_{suffix}"
                    ]
                    for row in rows
                ],
            )
        )

        m16f = (
            binary_metrics(
                y,
                [
                    row[
                        f"m16f_over_{suffix}"
                    ]
                    for row in rows
                ],
            )
        )

        totals[
            str(line)
        ] = {
            "MARKET": native,
            "JOINT": joint,
            "M16F": m16f,
            "joint_m16f_max_abs_gap": (
                max(
                    abs(
                        row[
                            f"joint_over_{suffix}"
                        ]
                        - row[
                            f"m16f_over_{suffix}"
                        ]
                    )
                    for row in rows
                )
            ),
        }

    return {
        "n": len(rows),

        "one_x_two": {
            "MARKET": (
                market_metrics
            ),
            "M16F": (
                m16f_metrics
            ),
            "M16F_minus_MARKET": {
                "logloss": (
                    m16f_metrics[
                        "logloss"
                    ]
                    - market_metrics[
                        "logloss"
                    ]
                ),
                "brier": (
                    m16f_metrics[
                        "brier"
                    ]
                    - market_metrics[
                        "brier"
                    ]
                ),
                "argmax_accuracy": (
                    m16f_metrics[
                        "argmax_accuracy"
                    ]
                    - market_metrics[
                        "argmax_accuracy"
                    ]
                ),
            },
            "mean_abs_probability_gap": (
                float(
                    np.mean(
                        np.abs(
                            probability_gaps
                        )
                    )
                )
            ),
            "home_mae": float(
                np.mean(
                    np.abs(
                        probability_gaps[
                            :,
                            0,
                        ]
                    )
                )
            ),
            "draw_mae": float(
                np.mean(
                    np.abs(
                        probability_gaps[
                            :,
                            1,
                        ]
                    )
                )
            ),
            "away_mae": float(
                np.mean(
                    np.abs(
                        probability_gaps[
                            :,
                            2,
                        ]
                    )
                )
            ),
        },

        "btts": {
            "MARKET": (
                market_btts
            ),
            "M16F": (
                m16f_btts
            ),
            "max_abs_probability_gap": max(
                abs(
                    row[
                        "m16f_btts_yes"
                    ]
                    - row[
                        "market_btts_yes"
                    ]
                )
                for row in rows
            ),
        },

        "totals": totals,

        "lambda": {
            "mean_total": float(
                np.mean(
                    [
                        row[
                            "lambda_total"
                        ]
                        for row in rows
                    ]
                )
            ),
            "mean_home": float(
                np.mean(
                    [
                        row[
                            "lambda_home"
                        ]
                        for row in rows
                    ]
                )
            ),
            "mean_away": float(
                np.mean(
                    [
                        row[
                            "lambda_away"
                        ]
                        for row in rows
                    ]
                )
            ),
            "mean_abs_gap": float(
                np.mean(
                    [
                        abs(
                            row[
                                "lambda_home"
                            ]
                            - row[
                                "lambda_away"
                            ]
                        )
                        for row in rows
                    ]
                )
            ),
        },
    }


def feasibility_summary(
    attempts,
):
    if not attempts:
        return {
            "attempted": 0,
            "feasible": 0,
            "infeasible": 0,
            "feasible_rate": None,
        }

    feasible = sum(
        item["feasible"]
        for item in attempts
    )

    margins = [
        item["margin"]
        for item in attempts
    ]

    return {
        "attempted": len(
            attempts
        ),
        "feasible": int(
            feasible
        ),
        "infeasible": int(
            len(attempts)
            - feasible
        ),
        "feasible_rate": float(
            feasible
            / len(attempts)
        ),
        "btts_feasibility_margin": {
            "mean": float(
                np.mean(
                    margins
                )
            ),
            "p01": float(
                np.quantile(
                    margins,
                    0.01,
                )
            ),
            "p10": float(
                np.quantile(
                    margins,
                    0.10,
                )
            ),
            "p50": float(
                np.quantile(
                    margins,
                    0.50,
                )
            ),
            "p90": float(
                np.quantile(
                    margins,
                    0.90,
                )
            ),
        },
    }


def format_binary(
    name,
    metric,
):
    return (
        f"{name:<10} "
        f"N={metric['n']:5d} "
        f"ACT={metric['actual_rate']:.4f} "
        f"P={metric['mean_probability']:.4f} "
        f"CAL={metric['calibration_gap']:+.4f} "
        f"LL={metric['logloss']:.6f} "
        f"BR={metric['brier']:.6f}"
    )


def format_multiclass(
    name,
    metric,
):
    return (
        f"{name:<10} "
        f"N={metric['n']:5d} "
        f"LL={metric['logloss']:.6f} "
        f"BR={metric['brier']:.6f} "
        f"ACC={metric['argmax_accuracy']:.4f}"
    )


def report_text(
    report,
):
    lines = [
        "=" * 104,
        (
            "MAGICSCORE M16F — "
            "CROSS-MARKET GOAL DISTRIBUTION v0"
        ),
        "=" * 104,
        "",
        (
            "PARAMETER-FREE / NO TRAINING / "
            "NO FREEZE / SAME T24 SNAPSHOT"
        ),
        "",
        (
            "O/U curve -> lambda_total"
        ),
        (
            "BTTS -> absolute HOME/AWAY imbalance"
        ),
        (
            "1X2 HOME vs AWAY -> imbalance direction"
        ),
        "",
        (
            f"CUTOFF: {report['cutoff']}"
        ),
        "",
        "COVERAGE",
    ]

    for key, value in (
        report[
            "coverage"
        ].items()
    ):
        lines.append(
            f"{key}: {value}"
        )

    for name in (
        "pre_cutoff_development",
        "post_cutoff_seen_descriptive",
        "all_descriptive",
    ):
        section = report[name]

        lines += [
            "",
            "=" * 104,
            name.upper(),
            "=" * 104,
            (
                "FEASIBILITY "
                + json.dumps(
                    section[
                        "feasibility"
                    ],
                    sort_keys=True,
                )
            ),
        ]

        scored = section[
            "scored"
        ]

        if not scored.get(
            "n"
        ):
            lines.append(
                "NO FEASIBLE SCORED MATCHES"
            )
            continue

        lines += [
            "",
            "1X2 — OUT-OF-CONSTRAINT MARKET",
            format_multiclass(
                "MARKET",
                scored[
                    "one_x_two"
                ][
                    "MARKET"
                ],
            ),
            format_multiclass(
                "M16F",
                scored[
                    "one_x_two"
                ][
                    "M16F"
                ],
            ),
            (
                "M16F-MARKET "
                f"LL={scored['one_x_two']['M16F_minus_MARKET']['logloss']:+.6f} "
                f"BR={scored['one_x_two']['M16F_minus_MARKET']['brier']:+.6f} "
                f"ACC={scored['one_x_two']['M16F_minus_MARKET']['argmax_accuracy']:+.4f}"
            ),
            (
                "1X2 mean |Δp|="
                f"{scored['one_x_two']['mean_abs_probability_gap']:.6f} "
                f"H={scored['one_x_two']['home_mae']:.6f} "
                f"D={scored['one_x_two']['draw_mae']:.6f} "
                f"A={scored['one_x_two']['away_mae']:.6f}"
            ),
            "",
            "BTTS — CONSTRAINED INPUT",
            format_binary(
                "MARKET",
                scored[
                    "btts"
                ][
                    "MARKET"
                ],
            ),
            format_binary(
                "M16F",
                scored[
                    "btts"
                ][
                    "M16F"
                ],
            ),
            (
                "BTTS max |Δp|="
                f"{scored['btts']['max_abs_probability_gap']:.12f}"
            ),
            "",
            "TOTALS — COHERENT INPUT",
        ]

        for line in TARGET_LINES:
            item = scored[
                "totals"
            ][
                str(line)
            ]

            lines += [
                f"O/U {line}",
                "  "
                + format_binary(
                    "MARKET",
                    item[
                        "MARKET"
                    ],
                ),
                "  "
                + format_binary(
                    "JOINT",
                    item[
                        "JOINT"
                    ],
                ),
                "  "
                + format_binary(
                    "M16F",
                    item[
                        "M16F"
                    ],
                ),
                (
                    "  JOINT-M16F max |Δp|="
                    f"{item['joint_m16f_max_abs_gap']:.12f}"
                ),
            ]

        lines += [
            "",
            "LATENT GOAL STATE",
            json.dumps(
                scored["lambda"],
                sort_keys=True,
            ),
        ]

    lines += [
        "",
        "=" * 104,
        "INTERPRETATION CONTRACT",
        "=" * 104,
        (
            "BTTS and total-goal consistency are structural constraints, "
            "not independent predictive wins."
        ),
        (
            "1X2 probability reconstruction is the primary out-of-constraint diagnostic."
        ),
        (
            "Infeasible BTTS/total combinations are retained as failures of the "
            "independent-Poisson representation and are never clipped."
        ),
        (
            "Post-cutoff results are already seen and are descriptive only."
        ),
        (
            "No training, threshold selection, prospective freeze or product promotion."
        ),
    ]

    return "\n".join(
        lines
    )


class Command(
    BaseCommand
):
    help = (
        "Run parameter-free M16F "
        "cross-market goal-distribution benchmark."
    )

    def handle(
        self,
        *args,
        **options,
    ):
        snapshots = list(
            ApiFootballOddsSnapshot
            .objects
            .select_related(
                "match"
            )
            .filter(
                snapshot_label="T24",
                available=True,
                captured_at__lt=F(
                    "kickoff"
                ),
                source_updated_at__lt=F(
                    "kickoff"
                ),
                match__status="finished",
                match__home_score__isnull=False,
                match__away_score__isnull=False,
            )
            .order_by(
                "kickoff",
                "match_id",
                "id",
            )
        )

        quality = Counter()

        rows = []

        attempts = []

        cutoff = (
            datetime.fromisoformat(
                CUTOFF
            )
        )

        for snapshot in snapshots:
            quality[
                "t24_snapshots"
            ] += 1

            source = {
                "match_id": (
                    snapshot.match_id
                ),
                "kickoff": (
                    snapshot.kickoff
                ),
                "captured_at": (
                    snapshot.captured_at
                ),
                "source_updated_at": (
                    snapshot.source_updated_at
                ),
                "available": (
                    snapshot.available
                ),
                "raw_data": (
                    snapshot.raw_data
                ),
                "as_of": max(
                    snapshot.captured_at,
                    snapshot.source_updated_at,
                ),
            }

            normalization_quality = (
                {}
            )

            from collections import defaultdict

            normalization_quality = (
                defaultdict(
                    Counter
                )
            )

            try:
                normalized = (
                    normalize_snapshot(
                        source,
                        normalization_quality,
                    )
                )
            except Exception:
                quality[
                    "normalization_error"
                ] += 1
                continue

            totals = {}

            complete_totals = True

            for line in TARGET_LINES:
                pairs = (
                    pair_two_way_market(
                        normalized,
                        line,
                    )
                )

                if len(
                    pairs
                ) != 1:
                    complete_totals = False
                    break

                pair = pairs[0]

                p_over, p_under = (
                    totals_no_vig(
                        pair[
                            "over"
                        ][
                            "median_odds"
                        ],
                        pair[
                            "under"
                        ][
                            "median_odds"
                        ],
                    )
                )

                totals[
                    line
                ] = {
                    "p_over": float(
                        p_over
                    ),
                    "p_under": float(
                        p_under
                    ),
                }

            if not complete_totals:
                quality[
                    "missing_complete_three_line_totals"
                ] += 1
                continue

            quality[
                "complete_three_line_totals"
            ] += 1

            btts_rows = [
                row
                for row in normalized
                if row.get(
                    "market_family"
                )
                == "BTTS"
            ]

            btts_pairs, _ = (
                paired_market(
                    btts_rows
                )
            )

            btts = btts_pairs.get(
                snapshot.match_id
            )

            if btts is None:
                quality[
                    "missing_complete_btts"
                ] += 1
                continue

            quality[
                "complete_btts"
            ] += 1

            one_x_two = (
                extract_1x2(
                    snapshot.raw_data
                )
            )

            if one_x_two is None:
                quality[
                    "missing_complete_1x2"
                ] += 1
                continue

            quality[
                "complete_1x2"
            ] += 1

            market_probabilities = {
                line: totals[
                    line
                ][
                    "p_over"
                ]
                for line in TARGET_LINES
            }

            try:
                lambda_total = (
                    joint_market_lambda(
                        market_probabilities
                    )
                )
            except Exception:
                quality[
                    "joint_lambda_error"
                ] += 1
                continue

            market_btts_yes = float(
                btts[
                    "p_yes"
                ]
            )

            # Record feasibility attempt even if representation fails.
            from predictions.services.model_arena.goal_distribution_m16f import (
                maximum_btts_for_total,
            )

            maximum_btts = (
                maximum_btts_for_total(
                    lambda_total
                )
            )

            margin = (
                maximum_btts
                - market_btts_yes
            )

            attempt = {
                "kickoff": (
                    snapshot.kickoff
                ),
                "margin": float(
                    margin
                ),
                "feasible": False,
            }

            try:
                split = (
                    solve_goal_split(
                        lambda_total,
                        market_btts_yes,
                        one_x_two[
                            "p_home"
                        ],
                        one_x_two[
                            "p_away"
                        ],
                    )
                )

            except InfeasibleGoalDistribution:
                quality[
                    "infeasible_btts_given_total"
                ] += 1
                attempts.append(
                    attempt
                )
                continue

            attempt[
                "feasible"
            ] = True

            attempts.append(
                attempt
            )

            quality[
                "feasible_goal_distribution"
            ] += 1

            one_x_two_model = (
                poisson_1x2(
                    split[
                        "lambda_home"
                    ],
                    split[
                        "lambda_away"
                    ],
                )
            )

            home_goals = int(
                snapshot.match.home_score
            )

            away_goals = int(
                snapshot.match.away_score
            )

            total_goals = (
                home_goals
                + away_goals
            )

            row = {
                "schema_version": 1,
                "experiment": (
                    EXPERIMENT
                ),
                "snapshot_id": (
                    snapshot.id
                ),
                "match_id": (
                    snapshot.match_id
                ),
                "kickoff": (
                    snapshot.kickoff
                    .isoformat()
                ),
                "captured_at": (
                    snapshot.captured_at
                    .isoformat()
                ),
                "source_updated_at": (
                    snapshot.source_updated_at
                    .isoformat()
                ),
                "home_goals": (
                    home_goals
                ),
                "away_goals": (
                    away_goals
                ),
                "total_goals": (
                    total_goals
                ),
                "actual_1x2": label(
                    home_goals,
                    away_goals,
                ),
                "btts_hit": int(
                    home_goals > 0
                    and away_goals > 0
                ),

                "lambda_total": float(
                    lambda_total
                ),
                "lambda_home": split[
                    "lambda_home"
                ],
                "lambda_away": split[
                    "lambda_away"
                ],
                "lambda_abs_gap": abs(
                    split[
                        "lambda_home"
                    ]
                    - split[
                        "lambda_away"
                    ]
                ),

                "market_btts_yes": (
                    market_btts_yes
                ),
                "m16f_btts_yes": (
                    split[
                        "reconstructed_btts_yes"
                    ]
                ),
                "maximum_btts_yes": (
                    split[
                        "maximum_btts_yes"
                    ]
                ),
                "btts_feasibility_margin": (
                    split[
                        "btts_feasibility_margin"
                    ]
                ),

                "market_p_home": (
                    one_x_two[
                        "p_home"
                    ]
                ),
                "market_p_draw": (
                    one_x_two[
                        "p_draw"
                    ]
                ),
                "market_p_away": (
                    one_x_two[
                        "p_away"
                    ]
                ),

                "m16f_p_home": (
                    one_x_two_model[
                        "HOME"
                    ]
                ),
                "m16f_p_draw": (
                    one_x_two_model[
                        "DRAW"
                    ]
                ),
                "m16f_p_away": (
                    one_x_two_model[
                        "AWAY"
                    ]
                ),

                "direction": (
                    split[
                        "direction"
                    ]
                ),
                "direction_tie": (
                    split[
                        "direction_tie"
                    ]
                ),
                "one_x_two_bookmakers": (
                    one_x_two[
                        "bookmaker_count"
                    ]
                ),
            }

            for line in TARGET_LINES:
                suffix = str(
                    line
                ).replace(
                    ".",
                    ""
                )

                native = totals[
                    line
                ][
                    "p_over"
                ]

                joint = float(
                    poisson_over(
                        lambda_total,
                        line,
                    )
                )

                derived = float(
                    poisson_over(
                        split[
                            "lambda_home"
                        ]
                        + split[
                            "lambda_away"
                        ],
                        line,
                    )
                )

                row[
                    f"market_over_{suffix}"
                ] = native

                row[
                    f"joint_over_{suffix}"
                ] = joint

                row[
                    f"m16f_over_{suffix}"
                ] = derived

                row[
                    f"over_{suffix}_hit"
                ] = int(
                    total_goals > line
                )

            rows.append(
                row
            )

        rows.sort(
            key=lambda row: (
                row["kickoff"],
                row["match_id"],
            )
        )

        pre = [
            row
            for row in rows
            if datetime.fromisoformat(
                row["kickoff"]
            ) < cutoff
        ]

        post = [
            row
            for row in rows
            if datetime.fromisoformat(
                row["kickoff"]
            ) >= cutoff
        ]

        pre_attempts = [
            item
            for item in attempts
            if item["kickoff"]
            < cutoff
        ]

        post_attempts = [
            item
            for item in attempts
            if item["kickoff"]
            >= cutoff
        ]

        report = {
            "experiment": (
                EXPERIMENT
            ),
            "warning": (
                "RETROSPECTIVE STRUCTURAL "
                "BENCHMARK / NOT FRESH VALIDATION"
            ),
            "training": False,
            "learned_parameters": 0,
            "prospective_freeze": False,
            "product_use": False,
            "official_picks_unchanged": True,
            "same_snapshot_market_inputs": True,
            "snapshot_label": "T24",
            "cutoff": CUTOFF,

            "architecture": {
                "lambda_total": (
                    "JOINT latent Poisson from "
                    "native O/U 1.5/2.5/3.5"
                ),
                "imbalance_magnitude": (
                    "exact BTTS market inversion"
                ),
                "imbalance_direction": (
                    "sign of market p_home - p_away"
                ),
                "derived_markets": [
                    "TOTAL_GOALS",
                    "BTTS",
                    "1X2",
                ],
            },

            "coverage": {
                **dict(
                    quality
                ),
                "feasibility_attempts": (
                    len(
                        attempts
                    )
                ),
                "usable_rows": (
                    len(rows)
                ),
                "pre_cutoff_rows": (
                    len(pre)
                ),
                "post_cutoff_rows": (
                    len(post)
                ),
            },

            "pre_cutoff_development": {
                "feasibility": (
                    feasibility_summary(
                        pre_attempts
                    )
                ),
                "scored": (
                    score_section(
                        pre
                    )
                ),
            },

            "post_cutoff_seen_descriptive": {
                "feasibility": (
                    feasibility_summary(
                        post_attempts
                    )
                ),
                "scored": (
                    score_section(
                        post
                    )
                ),
            },

            "all_descriptive": {
                "feasibility": (
                    feasibility_summary(
                        attempts
                    )
                ),
                "scored": (
                    score_section(
                        rows
                    )
                ),
            },
        }

        OUTPUT.mkdir(
            parents=True,
            exist_ok=True,
        )

        atomic_json(
            OUTPUT
            / REPORT_JSON,
            report,
        )

        write_gzip_jsonl(
            OUTPUT
            / ROWS_GZ,
            rows,
        )

        text = report_text(
            report
        )

        (
            OUTPUT
            / REPORT_TXT
        ).write_text(
            text + "\n",
            encoding="utf-8",
        )

        self.stdout.write(
            text
        )
