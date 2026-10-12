"""M16D latent Poisson residual — pre-cutoff walk-forward.

IMPORTANT:
The already inspected post-2026-09-15 period is NOT used here.

One row per match.
One latent goal intensity.
One model produces O/U1.5, O/U2.5 and O/U3.5 coherently.
"""

from __future__ import annotations

import gzip
import json
from pathlib import Path

import numpy as np

from django.core.management.base import (
    BaseCommand,
    CommandError,
)

from football.models import (
    Match,
)

from predictions.management.commands import (
    run_magicscore_totals_m14 as m14_runner,
)

from predictions.management.commands.run_magicscore_coherent_totals_m16_compact import (
    build_folds,
    capture_m14_train,
)

from predictions.services.model_arena.goal_distribution_m16d import (
    EXPERIMENT,
    M16D_FEATURES,
    TARGET_LINES,
    build_distribution_features,
    fit_goal_distribution_m16d,
    joint_market_lambda,
    poisson_over,
)

from predictions.services.model_arena.totals_m14 import (
    pair_two_way_market,
)


SOURCE = Path(
    "artifacts/model_arena/"
    "market_universe_audit_v1/"
    "normalized_market_inventory.jsonl.gz"
)

DEFAULT_OUTPUT = Path(
    "artifacts/model_arena/"
    "goal_distribution_m16d_dev_v1"
)

CUTOFF = (
    m14_runner.CUTOFF
)


def probability_metrics(
    y,
    p,
):
    y = np.asarray(
        y,
        dtype=float,
    )

    p = np.asarray(
        p,
        dtype=float,
    )

    eps = 1e-12

    p = np.clip(
        p,
        eps,
        1.0 - eps,
    )

    return {
        "n": int(
            len(y)
        ),
        "logloss": float(
            -np.mean(
                y * np.log(p)
                + (1.0 - y)
                * np.log(
                    1.0 - p
                )
            )
        ),
        "brier": float(
            np.mean(
                (
                    p - y
                ) ** 2
            )
        ),
        "mean_probability": float(
            np.mean(
                p
            )
        ),
        "actual_rate": float(
            np.mean(
                y
            )
        ),
    }


def wins(
    candidate,
    baseline,
):
    return (
        candidate[
            "logloss"
        ]
        < baseline[
            "logloss"
        ]
        and candidate[
            "brier"
        ]
        < baseline[
            "brier"
        ]
    )


def load_market_pairs():
    if not SOURCE.exists():
        raise CommandError(
            f"missing source: {SOURCE}"
        )

    with gzip.open(
        SOURCE,
        "rt",
        encoding="utf-8",
    ) as stream:
        inventory = [
            json.loads(line)
            for line in stream
            if line.strip()
        ]

    totals = [
        row
        for row in inventory
        if (
            row.get(
                "market_family"
            )
            == "TOTAL_GOALS"
            and row.get(
                "phase"
            )
            == "historical"
            and row.get(
                "pre_match_valid"
            )
            is True
        )
    ]

    ids = {
        int(
            row[
                "match_id"
            ]
        )
        for row in totals
    }

    pre_cutoff = set(
        Match.objects
        .filter(
            id__in=ids,
            start_timestamp__lt=CUTOFF,
        )
        .values_list(
            "id",
            flat=True,
        )
    )

    totals = [
        row
        for row in totals
        if int(
            row[
                "match_id"
            ]
        ) in pre_cutoff
    ]

    result = {}

    for line in TARGET_LINES:
        result[line] = {
            int(
                row[
                    "match_id"
                ]
            ): row
            for row in (
                pair_two_way_market(
                    totals,
                    line=line,
                )
            )
        }

    return result


def build_m2b_map():
    rows = (
        capture_m14_train()
    )

    result = {}

    for row in rows:
        match_id = int(
            row[
                "match_id"
            ]
        )

        current = (
            float(
                row[
                    "m2b_lambda_home"
                ]
            ),
            float(
                row[
                    "m2b_lambda_away"
                ]
            ),
        )

        previous = result.get(
            match_id
        )

        if (
            previous is not None
            and (
                abs(
                    previous[0]
                    - current[0]
                )
                > 1e-12
                or abs(
                    previous[1]
                    - current[1]
                )
                > 1e-12
            )
        ):
            raise CommandError(
                "inconsistent M2B lambdas "
                f"for match {match_id}"
            )

        result[
            match_id
        ] = current

    return result


def build_rows():
    pairs = (
        load_market_pairs()
    )

    m2b = (
        build_m2b_map()
    )

    complete_ids = (
        set(
            pairs[1.5]
        )
        & set(
            pairs[2.5]
        )
        & set(
            pairs[3.5]
        )
        & set(
            m2b
        )
    )

    matches = {
        int(
            row["id"]
        ): row
        for row in (
            Match.objects
            .filter(
                id__in=complete_ids,
                start_timestamp__lt=CUTOFF,
                home_score__isnull=False,
                away_score__isnull=False,
            )
            .values(
                "id",
                "start_timestamp",
                "home_score",
                "away_score",
            )
        )
    }

    rows = []

    for match_id in sorted(
        set(
            matches
        )
        & complete_ids
    ):
        market_probabilities = {
            line: float(
                pairs[line][
                    match_id
                ][
                    "market_probability_over"
                ]
            )
            for line in TARGET_LINES
        }

        market_lambda = (
            joint_market_lambda(
                market_probabilities
            )
        )

        lh, la = (
            m2b[
                match_id
            ]
        )

        features = (
            build_distribution_features(
                market_probabilities=(
                    market_probabilities
                ),
                market_lambda=(
                    market_lambda
                ),
                m2b_lambda_home=lh,
                m2b_lambda_away=la,
            )
        )

        match = (
            matches[
                match_id
            ]
        )

        rows.append(
            {
                "match_id": (
                    match_id
                ),

                "kickoff": (
                    match[
                        "start_timestamp"
                    ].isoformat()
                ),

                "total_goals": (
                    int(
                        match[
                            "home_score"
                        ]
                    )
                    + int(
                        match[
                            "away_score"
                        ]
                    )
                ),

                "market_lambda": float(
                    market_lambda
                ),

                "m2b_lambda_home": float(
                    lh
                ),

                "m2b_lambda_away": float(
                    la
                ),

                "market_probability_15": (
                    market_probabilities[
                        1.5
                    ]
                ),

                "market_probability_25": (
                    market_probabilities[
                        2.5
                    ]
                ),

                "market_probability_35": (
                    market_probabilities[
                        3.5
                    ]
                ),

                **features,
            }
        )

    return (
        rows,
        pairs,
        m2b,
    )


def market_probability(
    row,
    line,
):
    key = {
        1.5: (
            "market_probability_15"
        ),
        2.5: (
            "market_probability_25"
        ),
        3.5: (
            "market_probability_35"
        ),
    }[line]

    return float(
        row[key]
    )


def line_target(
    row,
    line,
):
    return float(
        int(
            row[
                "total_goals"
            ]
        )
        > line
    )


def model_probabilities(
    model,
    rows,
    line,
):
    return (
        model.predict_over(
            rows,
            line,
        )
    )


def joint_probabilities(
    rows,
    line,
):
    return np.asarray(
        [
            poisson_over(
                float(
                    row[
                        "market_lambda"
                    ]
                ),
                line,
            )
            for row in rows
        ],
        dtype=float,
    )


def m2b_probabilities(
    rows,
    line,
):
    return np.asarray(
        [
            poisson_over(
                float(
                    row[
                        "m2b_lambda_home"
                    ]
                )
                + float(
                    row[
                        "m2b_lambda_away"
                    ]
                ),
                line,
            )
            for row in rows
        ],
        dtype=float,
    )


def pooled_quality(
    rows,
    *,
    model=None,
    source=None,
):
    targets = []
    probabilities = []

    for line in TARGET_LINES:
        y = [
            line_target(
                row,
                line,
            )
            for row in rows
        ]

        if source == "NATIVE":
            p = [
                market_probability(
                    row,
                    line,
                )
                for row in rows
            ]

        elif source == "JOINT":
            p = (
                joint_probabilities(
                    rows,
                    line,
                )
            )

        elif source == "M2B":
            p = (
                m2b_probabilities(
                    rows,
                    line,
                )
            )

        elif model is not None:
            p = (
                model_probabilities(
                    model,
                    rows,
                    line,
                )
            )

        else:
            raise RuntimeError(
                "unknown probability source"
            )

        targets.extend(
            y
        )

        probabilities.extend(
            list(p)
        )

    return probability_metrics(
        targets,
        probabilities,
    )


def line_quality(
    rows,
    *,
    model=None,
    source=None,
):
    result = {}

    for line in TARGET_LINES:
        y = [
            line_target(
                row,
                line,
            )
            for row in rows
        ]

        if source == "NATIVE":
            p = [
                market_probability(
                    row,
                    line,
                )
                for row in rows
            ]

        elif source == "JOINT":
            p = (
                joint_probabilities(
                    rows,
                    line,
                )
            )

        elif source == "M2B":
            p = (
                m2b_probabilities(
                    rows,
                    line,
                )
            )

        elif model is not None:
            p = (
                model_probabilities(
                    model,
                    rows,
                    line,
                )
            )

        else:
            raise RuntimeError(
                "unknown probability source"
            )

        result[
            str(line)
        ] = probability_metrics(
            y,
            p,
        )

    return result


def metric_text(
    name,
    item,
):
    return (
        f"{name:<13} "
        f"N={item['n']:5d} "
        f"LL={item['logloss']:.6f} "
        f"BR={item['brier']:.6f}"
    )


def build_report(
    output,
):
    rows, pairs, m2b = (
        build_rows()
    )

    if len(rows) < 1500:
        raise CommandError(
            "M16D development universe "
            "unexpectedly small"
        )

    folds = build_folds(
        rows
    )

    fold_reports = []
    oof = []

    for fold in folds:
        train = fold[
            "train"
        ]

        validation = fold[
            "validation"
        ]

        model = (
            fit_goal_distribution_m16d(
                train
            )
        )

        native = pooled_quality(
            validation,
            source="NATIVE",
        )

        joint = pooled_quality(
            validation,
            source="JOINT",
        )

        m2b_quality = pooled_quality(
            validation,
            source="M2B",
        )

        m16d = pooled_quality(
            validation,
            model=model,
        )

        lines = {
            "NATIVE": line_quality(
                validation,
                source="NATIVE",
            ),

            "JOINT": line_quality(
                validation,
                source="JOINT",
            ),

            "M2B": line_quality(
                validation,
                source="M2B",
            ),

            "M16D": line_quality(
                validation,
                model=model,
            ),
        }

        fold_report = {
            "fold": fold[
                "fold"
            ],

            "train_n": len(
                train
            ),

            "validation_n": len(
                validation
            ),

            "validation_start": (
                fold[
                    "validation_start"
                ].isoformat()
            ),

            "validation_end": (
                fold[
                    "validation_end"
                ].isoformat()
            ),

            "pooled": {
                "NATIVE": native,
                "JOINT": joint,
                "M2B": m2b_quality,
                "M16D": m16d,
            },

            "lines": lines,

            "beats_native": wins(
                m16d,
                native,
            ),

            "beats_joint": wins(
                m16d,
                joint,
            ),

            "intercept": float(
                model.intercept
            ),

            "coefficients": {
                name: float(value)
                for name, value in zip(
                    M16D_FEATURES,
                    model.coefficients,
                )
            },
        }

        fold_reports.append(
            fold_report
        )

        lambda_m16d = (
            model.predict_lambda(
                validation
            )
        )

        for row, lam in zip(
            validation,
            lambda_m16d,
        ):
            item = {
                "fold": (
                    fold[
                        "fold"
                    ]
                ),

                "match_id": int(
                    row[
                        "match_id"
                    ]
                ),

                "kickoff": row[
                    "kickoff"
                ],

                "total_goals": int(
                    row[
                        "total_goals"
                    ]
                ),

                "market_lambda": float(
                    row[
                        "market_lambda"
                    ]
                ),

                "m16d_lambda": float(
                    lam
                ),
            }

            for line in TARGET_LINES:
                suffix = str(
                    line
                ).replace(
                    ".",
                    ""
                )

                item[
                    f"native_p{suffix}"
                ] = (
                    market_probability(
                        row,
                        line,
                    )
                )

                item[
                    f"joint_p{suffix}"
                ] = (
                    poisson_over(
                        float(
                            row[
                                "market_lambda"
                            ]
                        ),
                        line,
                    )
                )

                item[
                    f"m16d_p{suffix}"
                ] = (
                    poisson_over(
                        float(
                            lam
                        ),
                        line,
                    )
                )

            oof.append(
                item
            )

    # --------------------------------------------------------
    # Aggregate from exact OOF predictions
    # --------------------------------------------------------

    pooled_y = []

    native_p = []
    joint_p = []
    m2b_p = []
    m16d_p = []

    per_line = {
        line: {
            "y": [],
            "NATIVE": [],
            "JOINT": [],
            "M2B": [],
            "M16D": [],
        }
        for line in TARGET_LINES
    }

    rows_by_id = {
        int(
            row[
                "match_id"
            ]
        ): row
        for row in rows
    }

    for item in oof:
        row = rows_by_id[
            int(
                item[
                    "match_id"
                ]
            )
        ]

        for line in TARGET_LINES:
            suffix = str(
                line
            ).replace(
                ".",
                ""
            )

            y = line_target(
                row,
                line,
            )

            pn = market_probability(
                row,
                line,
            )

            pj = poisson_over(
                float(
                    item[
                        "market_lambda"
                    ]
                ),
                line,
            )

            pm2 = poisson_over(
                float(
                    row[
                        "m2b_lambda_home"
                    ]
                )
                + float(
                    row[
                        "m2b_lambda_away"
                    ]
                ),
                line,
            )

            pd = float(
                item[
                    f"m16d_p{suffix}"
                ]
            )

            pooled_y.append(
                y
            )

            native_p.append(
                pn
            )

            joint_p.append(
                pj
            )

            m2b_p.append(
                pm2
            )

            m16d_p.append(
                pd
            )

            bucket = (
                per_line[
                    line
                ]
            )

            bucket[
                "y"
            ].append(
                y
            )

            bucket[
                "NATIVE"
            ].append(
                pn
            )

            bucket[
                "JOINT"
            ].append(
                pj
            )

            bucket[
                "M2B"
            ].append(
                pm2
            )

            bucket[
                "M16D"
            ].append(
                pd
            )

    aggregate = {
        "NATIVE": probability_metrics(
            pooled_y,
            native_p,
        ),

        "JOINT": probability_metrics(
            pooled_y,
            joint_p,
        ),

        "M2B": probability_metrics(
            pooled_y,
            m2b_p,
        ),

        "M16D": probability_metrics(
            pooled_y,
            m16d_p,
        ),
    }

    aggregate_lines = {}

    for line in TARGET_LINES:
        bucket = (
            per_line[
                line
            ]
        )

        aggregate_lines[
            str(line)
        ] = {
            name: probability_metrics(
                bucket["y"],
                bucket[name],
            )
            for name in (
                "NATIVE",
                "JOINT",
                "M2B",
                "M16D",
            )
        }

    native_fold_wins = sum(
        int(
            fold[
                "beats_native"
            ]
        )
        for fold in fold_reports
    )

    joint_fold_wins = sum(
        int(
            fold[
                "beats_joint"
            ]
        )
        for fold in fold_reports
    )

    beats_native = wins(
        aggregate[
            "M16D"
        ],
        aggregate[
            "NATIVE"
        ],
    )

    beats_joint = wins(
        aggregate[
            "M16D"
        ],
        aggregate[
            "JOINT"
        ],
    )

    development_pass = (
        beats_native
        and beats_joint
        and native_fold_wins >= 3
        and joint_fold_wins >= 3
    )

    report = {
        "experiment": (
            EXPERIMENT
        ),

        "warning": (
            "PRE-CUTOFF WALK-FORWARD "
            "DEVELOPMENT ONLY"
        ),

        "post_cutoff_used": False,
        "prospective_freeze_created": False,
        "product_change": False,

        "cutoff": (
            CUTOFF.isoformat()
        ),

        "features": {
            "names": list(
                M16D_FEATURES
            ),
            "count": len(
                M16D_FEATURES
            ),
            "l2": 1.0,
        },

        "counts": {
            "development_matches": len(
                rows
            ),
            "raw_all_three": len(
                set(
                    pairs[1.5]
                )
                & set(
                    pairs[2.5]
                )
                & set(
                    pairs[3.5]
                )
            ),
            "m2b_matches": len(
                m2b
            ),
            "oof_matches": len(
                oof
            ),
            "oof_binary_events": len(
                pooled_y
            ),
        },

        "folds": fold_reports,

        "aggregate": (
            aggregate
        ),

        "aggregate_lines": (
            aggregate_lines
        ),

        "native_fold_wins": (
            native_fold_wins
        ),

        "joint_fold_wins": (
            joint_fold_wins
        ),

        "beats_native": (
            beats_native
        ),

        "beats_joint": (
            beats_joint
        ),

        "development_pass": (
            development_pass
        ),
    }

    output = Path(
        output
    )

    output.mkdir(
        parents=True,
        exist_ok=True,
    )

    with gzip.open(
        output
        / "m16d_oof.jsonl.gz",
        "wt",
        encoding="utf-8",
    ) as stream:
        for row in oof:
            stream.write(
                json.dumps(
                    row,
                    sort_keys=True,
                    separators=(
                        ",",
                        ":",
                    ),
                )
                + "\n"
            )

    (
        output
        / "m16d_walk_forward.json"
    ).write_text(
        json.dumps(
            report,
            indent=2,
            sort_keys=True,
        )
        + "\n",
        encoding="utf-8",
    )

    return report


def text_report(
    report,
):
    lines = [
        "=" * 94,
        (
            "MAGICSCORE M16D — "
            "LATENT POISSON RESIDUAL"
        ),
        "=" * 94,
        "",
        (
            "PRE-CUTOFF WALK-FORWARD ONLY"
        ),
        (
            "POST-2026-09-15 DATA NOT USED"
        ),
        "",
        "DATA",
        (
            "Development matches: "
            f"{report['counts']['development_matches']}"
        ),
        (
            "OOF matches:         "
            f"{report['counts']['oof_matches']}"
        ),
        (
            "OOF binary events:   "
            f"{report['counts']['oof_binary_events']}"
        ),
        "",
        "ARCHITECTURE",
        (
            "Latent state: one lambda_total / match"
        ),
        (
            "Features: "
            f"{report['features']['count']}"
        ),
        (
            "L2: "
            f"{report['features']['l2']}"
        ),
        "",
        "FOLDS",
    ]

    for fold in report[
        "folds"
    ]:
        lines += [
            "",
            (
                f"FOLD {fold['fold']} "
                f"TRAIN={fold['train_n']} "
                f"VAL={fold['validation_n']}"
            ),
            (
                f"{fold['validation_start']} "
                f"→ {fold['validation_end']}"
            ),
        ]

        for name in (
            "NATIVE",
            "JOINT",
            "M2B",
            "M16D",
        ):
            lines.append(
                metric_text(
                    name,
                    fold[
                        "pooled"
                    ][name],
                )
            )

        lines.append(
            "  beats native: "
            + (
                "YES"
                if fold[
                    "beats_native"
                ]
                else "NO"
            )
        )

        lines.append(
            "  beats joint:  "
            + (
                "YES"
                if fold[
                    "beats_joint"
                ]
                else "NO"
            )
        )

    lines += [
        "",
        "AGGREGATE OOF — POOLED 3 LINES",
    ]

    for name in (
        "NATIVE",
        "JOINT",
        "M2B",
        "M16D",
    ):
        lines.append(
            metric_text(
                name,
                report[
                    "aggregate"
                ][name],
            )
        )

    lines += [
        "",
        "DELTA M16D",
    ]

    for name in (
        "NATIVE",
        "JOINT",
        "M2B",
    ):
        base = report[
            "aggregate"
        ][name]

        model = report[
            "aggregate"
        ][
            "M16D"
        ]

        lines.append(
            f"vs {name:<7} "
            f"LL="
            f"{model['logloss'] - base['logloss']:+.6f} "
            f"BR="
            f"{model['brier'] - base['brier']:+.6f}"
        )

    lines += [
        "",
        "PER LINE OOF",
    ]

    for line in TARGET_LINES:
        lines.append(
            ""
        )

        lines.append(
            f"O/U {line}"
        )

        metrics = report[
            "aggregate_lines"
        ][str(line)]

        for name in (
            "NATIVE",
            "JOINT",
            "M2B",
            "M16D",
        ):
            lines.append(
                metric_text(
                    name,
                    metrics[name],
                )
            )

    lines += [
        "",
        "STABILITY",
        (
            "Native fold wins: "
            f"{report['native_fold_wins']}/4"
        ),
        (
            "Joint fold wins:  "
            f"{report['joint_fold_wins']}/4"
        ),
        "",
        "DECISION",
        (
            "BEATS NATIVE OOF: "
            + (
                "YES"
                if report[
                    "beats_native"
                ]
                else "NO"
            )
        ),
        (
            "BEATS JOINT OOF:  "
            + (
                "YES"
                if report[
                    "beats_joint"
                ]
                else "NO"
            )
        ),
        (
            "DEVELOPMENT PASS: "
            + (
                "YES"
                if report[
                    "development_pass"
                ]
                else "NO"
            )
        ),
        "",
    ]

    if report[
        "development_pass"
    ]:
        lines += [
            (
                "NEXT: freeze M16D architecture "
                "for NEW prospective observations."
            ),
            (
                "Do not use the already inspected "
                "post-cutoff period for model selection."
            ),
        ]

    else:
        lines += [
            (
                "NEXT: reject M16D residual v1 "
                "without tuning these same folds."
            ),
        ]

    return "\n".join(
        lines
    )


class Command(BaseCommand):
    help = (
        "Run M16D latent-Poisson residual "
        "pre-cutoff walk-forward."
    )

    def add_arguments(
        self,
        parser,
    ):
        parser.add_argument(
            "--output-dir",
            default=str(
                DEFAULT_OUTPUT
            ),
        )

    def handle(
        self,
        *args,
        **options,
    ):
        output = Path(
            options[
                "output_dir"
            ]
        )

        report = build_report(
            output
        )

        text = text_report(
            report
        )

        (
            output
            / "m16d_walk_forward.txt"
        ).write_text(
            text + "\n",
            encoding="utf-8",
        )

        self.stdout.write(
            text
        )
