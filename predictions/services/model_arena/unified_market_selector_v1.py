from __future__ import annotations

import gzip
import json
import math
from pathlib import Path

import numpy as np

from sklearn.impute import SimpleImputer
from sklearn.linear_model import LogisticRegression
from sklearn.metrics import (
    accuracy_score,
    brier_score_loss,
    log_loss,
    roc_auc_score,
)
from sklearn.pipeline import Pipeline
from sklearn.preprocessing import StandardScaler


EXPERIMENT = "unified_market_selector_v1"

ROOT = Path(
    "artifacts/model_lab/"
    "unified_market_selector_v1"
)

SOURCE = Path(
    "artifacts/model_lab/"
    "unified_market_research_v1/"
    "wide.jsonl.gz"
)

REPORT_JSON = ROOT / "report.json"
REPORT_TXT = ROOT / "report.txt"

DEV_FRACTION = 0.80
OOF_FOLDS = 4
OOF_INITIAL_FRACTION = 0.40

MARKETS = (
    "1X2",
    "OU25",
    "BTTS",
)


def read_rows():
    with gzip.open(
        SOURCE,
        "rt",
        encoding="utf-8",
    ) as fh:
        rows = [
            json.loads(line)
            for line in fh
            if line.strip()
        ]

    rows.sort(
        key=lambda r: (
            r["decision_asof"],
            r["match_id"],
        )
    )

    return rows


def finite(value):
    try:
        x = float(value)
    except (TypeError, ValueError):
        return np.nan

    return x if math.isfinite(x) else np.nan


def b(value):
    return 1.0 if bool(value) else 0.0


def features(row, market):
    # Shared causal state available at unified decision time.
    shared = [
        finite(row["decision_hours_to_kickoff"]),
        finite(row["asof_delta_hours"]),
        finite(row["cross_market_coherence_residual"]),
        abs(
            finite(
                row[
                    "cross_market_coherence_residual"
                ]
            )
        ),

        finite(row["x1_market_confidence"]),
        finite(row["x1_market_margin"]),
        b(row["x1_market_v091_agree"]),
        finite(row["x1_max_abs_disagreement"]),

        finite(row["ou25_model_support"]),
        finite(row["ou25_market_support"]),
        finite(row["ou25_gap"]),
        finite(row["ou25_abs_disagreement"]),

        finite(row["btts_model_support"]),
        finite(row["btts_market_support"]),
        finite(row["btts_gap"]),
        finite(row["btts_abs_disagreement"]),
    ]

    if market == "1X2":
        selection = row["x1_selection"]

        specific = [
            finite(row["x1_market_confidence"]),
            finite(row["x1_market_margin"]),
            finite(row["x1_market_selected_support"]),

            finite(row["x1_v091_confidence"]),
            finite(row["x1_v091_selected_support"]),
            b(row["x1_market_v091_agree"]),
            b(row["x1_v091_high_confidence"]),

            finite(row["x1_max_abs_disagreement"]),
            finite(row["x1_max_abs_edge"]),

            finite(row["x1_bookmaker_count"]),
            finite(row["x1_median_overround"]),

            finite(row["x1_dispersion_home"]),
            finite(row["x1_dispersion_draw"]),
            finite(row["x1_dispersion_away"]),

            b(row["x1_rich_eligible"]),

            b(selection == "H"),
            b(selection == "D"),
            b(selection == "A"),
        ]

    elif market == "OU25":
        specific = [
            finite(row["ou25_model_support"]),
            finite(row["ou25_market_support"]),
            finite(row["ou25_gap"]),
            finite(row["ou25_abs_disagreement"]),
            finite(row["ou25_bookmaker_count"]),
            finite(row["ou25_odds"]),
            b(row["ou25_market_agree"]),
            b(row["ou25_selection"] == "OVER"),
            b(row["ou25_selection"] == "UNDER"),

            # Cross-market context.
            finite(row["x1_market_confidence"]),
            finite(row["x1_market_margin"]),
            finite(row["btts_model_support"]),
            finite(row["btts_market_support"]),
        ]

    elif market == "BTTS":
        specific = [
            finite(row["btts_model_support"]),
            finite(row["btts_market_support"]),
            finite(row["btts_gap"]),
            finite(row["btts_abs_disagreement"]),
            finite(row["btts_bookmaker_count"]),
            finite(row["btts_odds"]),
            b(row["btts_market_agree"]),
            b(row["btts_selection"] == "YES"),
            b(row["btts_selection"] == "NO"),

            # Cross-market context.
            finite(row["x1_market_confidence"]),
            finite(row["x1_market_margin"]),
            finite(row["ou25_model_support"]),
            finite(row["ou25_market_support"]),
        ]

    else:
        raise ValueError(market)

    return shared + specific


def target(row, market):
    return int(
        bool(
            {
                "1X2": row["target_hit_1x2"],
                "OU25": row["target_hit_ou25"],
                "BTTS": row["target_hit_btts"],
            }[market]
        )
    )


def market_probability(row, market):
    return float(
        {
            "1X2": row["x1_market_selected_support"],
            "OU25": row["ou25_market_support"],
            "BTTS": row["btts_market_support"],
        }[market]
    )


def model_probability(row, market):
    return float(
        {
            "1X2": row["x1_v091_selected_support"],
            "OU25": row["ou25_model_support"],
            "BTTS": row["btts_model_support"],
        }[market]
    )


def make_model():
    return Pipeline([
        (
            "imputer",
            SimpleImputer(
                strategy="median",
            ),
        ),
        (
            "scale",
            StandardScaler(),
        ),
        (
            "model",
            LogisticRegression(
                C=1.0,
                penalty="l2",
                solver="lbfgs",
                max_iter=2000,
            ),
        ),
    ])


def probability_metrics(y, p):
    y = np.asarray(
        y,
        dtype=int,
    )

    p = np.asarray(
        p,
        dtype=float,
    )

    p = np.clip(
        p,
        1e-6,
        1.0 - 1e-6,
    )

    result = {
        "n": int(len(y)),
        "actual_rate": float(
            np.mean(y)
        ),
        "mean_probability": float(
            np.mean(p)
        ),
        "calibration_error": float(
            np.mean(y)
            - np.mean(p)
        ),
        "logloss": float(
            log_loss(
                y,
                p,
                labels=[0, 1],
            )
        ),
        "brier": float(
            brier_score_loss(
                y,
                p,
            )
        ),
        "accuracy_at_050": float(
            accuracy_score(
                y,
                p >= 0.5,
            )
        ),
    }

    if len(set(y.tolist())) == 2:
        result["auc"] = float(
            roc_auc_score(
                y,
                p,
            )
        )
    else:
        result["auc"] = None

    return result


def build_oof_predictions(
    rows,
    dev_end,
):
    dev_rows = rows[:dev_end]

    n = len(dev_rows)

    first_test = int(
        n * OOF_INITIAL_FRACTION
    )

    remaining = n - first_test

    boundaries = [
        first_test
        + round(
            remaining * i / OOF_FOLDS
        )
        for i in range(
            OOF_FOLDS + 1
        )
    ]

    predictions = {
        market: {}
        for market in MARKETS
    }

    fold_info = []

    for fold in range(OOF_FOLDS):
        train_end = boundaries[fold]
        test_start = boundaries[fold]
        test_end = boundaries[fold + 1]

        if test_end <= test_start:
            continue

        train_rows = dev_rows[
            :train_end
        ]
        test_rows = dev_rows[
            test_start:test_end
        ]

        fold_info.append({
            "fold": fold + 1,
            "train_n":
                len(train_rows),
            "test_n":
                len(test_rows),
            "train_end_asof":
                train_rows[-1][
                    "decision_asof"
                ],
            "test_start_asof":
                test_rows[0][
                    "decision_asof"
                ],
            "test_end_asof":
                test_rows[-1][
                    "decision_asof"
                ],
        })

        for market in MARKETS:
            X_train = np.asarray([
                features(r, market)
                for r in train_rows
            ])

            y_train = np.asarray([
                target(r, market)
                for r in train_rows
            ])

            X_test = np.asarray([
                features(r, market)
                for r in test_rows
            ])

            model = make_model()
            model.fit(
                X_train,
                y_train,
            )

            p = model.predict_proba(
                X_test
            )[:, 1]

            for row, prob in zip(
                test_rows,
                p,
            ):
                predictions[market][
                    int(row["match_id"])
                ] = float(prob)

    return predictions, fold_info


def fit_holdout(
    rows,
    dev_end,
):
    dev_rows = rows[:dev_end]
    holdout_rows = rows[dev_end:]

    result = {}

    for market in MARKETS:
        model = make_model()

        X_dev = np.asarray([
            features(r, market)
            for r in dev_rows
        ])

        y_dev = np.asarray([
            target(r, market)
            for r in dev_rows
        ])

        X_holdout = np.asarray([
            features(r, market)
            for r in holdout_rows
        ])

        model.fit(
            X_dev,
            y_dev,
        )

        result[market] = model.predict_proba(
            X_holdout
        )[:, 1]

    return holdout_rows, result


def evaluate_specialists(
    rows,
    probabilities,
):
    result = {}

    for market in MARKETS:
        y = [
            target(r, market)
            for r in rows
        ]

        specialist = [
            probabilities[market][i]
            for i in range(len(rows))
        ]

        market_p = [
            market_probability(
                r,
                market,
            )
            for r in rows
        ]

        model_p = [
            model_probability(
                r,
                market,
            )
            for r in rows
        ]

        result[market] = {
            "specialist":
                probability_metrics(
                    y,
                    specialist,
                ),
            "market_support":
                probability_metrics(
                    y,
                    market_p,
                ),
            "model_support":
                probability_metrics(
                    y,
                    model_p,
                ),
        }

    return result


def selector_evaluation(
    rows,
    probabilities,
):
    chosen_hits = []
    chosen_markets = []

    static_hits = {
        market: []
        for market in MARKETS
    }

    oracle_hits = []

    prediction_rows = []

    for i, row in enumerate(rows):
        probs = {
            market: float(
                probabilities[
                    market
                ][i]
            )
            for market in MARKETS
        }

        ordered = sorted(
            probs.items(),
            key=lambda item:
                item[1],
            reverse=True,
        )

        chosen_market = ordered[0][0]
        best_p = ordered[0][1]
        second_p = ordered[1][1]

        hits = {
            market: target(
                row,
                market,
            )
            for market in MARKETS
        }

        chosen_hit = hits[
            chosen_market
        ]

        chosen_hits.append(
            chosen_hit
        )
        chosen_markets.append(
            chosen_market
        )

        for market in MARKETS:
            static_hits[
                market
            ].append(
                hits[market]
            )

        oracle_hits.append(
            max(
                hits.values()
            )
        )

        prediction_rows.append({
            "match_id":
                row["match_id"],
            "decision_asof":
                row["decision_asof"],

            "p_hit_1x2":
                probs["1X2"],
            "p_hit_ou25":
                probs["OU25"],
            "p_hit_btts":
                probs["BTTS"],

            "selector_market":
                chosen_market,
            "selector_probability":
                best_p,
            "selector_margin":
                best_p - second_p,
            "selector_hit":
                bool(chosen_hit),

            "hit_1x2":
                bool(hits["1X2"]),
            "hit_ou25":
                bool(hits["OU25"]),
            "hit_btts":
                bool(hits["BTTS"]),
        })

    counts = {
        market: chosen_markets.count(
            market
        )
        for market in MARKETS
    }

    static_accuracy = {
        market: float(
            np.mean(
                static_hits[
                    market
                ]
            )
        )
        for market in MARKETS
    }

    best_static_market = max(
        static_accuracy,
        key=static_accuracy.get,
    )

    best_static_accuracy = (
        static_accuracy[
            best_static_market
        ]
    )

    selector_accuracy = float(
        np.mean(
            chosen_hits
        )
    )

    return {
        "n": len(rows),
        "selector_accuracy":
            selector_accuracy,
        "chosen_market_counts":
            counts,
        "static_accuracy":
            static_accuracy,
        "best_static_market":
            best_static_market,
        "best_static_accuracy":
            best_static_accuracy,
        "selector_gain_vs_best_static":
            selector_accuracy
            - best_static_accuracy,
        "oracle_any_market_accuracy":
            float(
                np.mean(
                    oracle_hits
                )
            ),
    }, prediction_rows


def write_jsonl_gz(path, rows):
    tmp = Path(
        str(path) + ".tmp"
    )

    with gzip.open(
        tmp,
        "wt",
        encoding="utf-8",
    ) as fh:
        for row in rows:
            fh.write(
                json.dumps(
                    row,
                    ensure_ascii=False,
                    sort_keys=True,
                    separators=(",", ":"),
                )
                + "\n"
            )

    tmp.replace(path)


def run_universe(
    name,
    rows,
):
    n = len(rows)

    dev_end = int(
        n * DEV_FRACTION
    )

    dev_rows = rows[:dev_end]
    holdout_rows = rows[dev_end:]

    oof_map, folds = (
        build_oof_predictions(
            rows,
            dev_end,
        )
    )

    oof_ids = (
        set(
            oof_map["1X2"]
        )
        & set(
            oof_map["OU25"]
        )
        & set(
            oof_map["BTTS"]
        )
    )

    oof_rows = [
        row
        for row in dev_rows
        if int(
            row["match_id"]
        ) in oof_ids
    ]

    oof_probabilities = {
        market: [
            oof_map[market][
                int(
                    row["match_id"]
                )
            ]
            for row in oof_rows
        ]
        for market in MARKETS
    }

    oof_specialists = (
        evaluate_specialists(
            oof_rows,
            oof_probabilities,
        )
    )

    oof_selector, oof_output = (
        selector_evaluation(
            oof_rows,
            oof_probabilities,
        )
    )

    holdout_rows, holdout_probs = (
        fit_holdout(
            rows,
            dev_end,
        )
    )

    holdout_probabilities = {
        market: [
            float(x)
            for x in holdout_probs[
                market
            ]
        ]
        for market in MARKETS
    }

    holdout_specialists = (
        evaluate_specialists(
            holdout_rows,
            holdout_probabilities,
        )
    )

    holdout_selector, holdout_output = (
        selector_evaluation(
            holdout_rows,
            holdout_probabilities,
        )
    )

    return {
        "universe": name,
        "total_n": n,
        "dev_n": len(dev_rows),
        "oof_n": len(oof_rows),
        "holdout_n":
            len(holdout_rows),
        "dev_start":
            dev_rows[0][
                "decision_asof"
            ],
        "dev_end":
            dev_rows[-1][
                "decision_asof"
            ],
        "holdout_start":
            holdout_rows[0][
                "decision_asof"
            ],
        "holdout_end":
            holdout_rows[-1][
                "decision_asof"
            ],
        "folds": folds,
        "oof_specialists":
            oof_specialists,
        "oof_selector":
            oof_selector,
        "holdout_specialists":
            holdout_specialists,
        "holdout_selector":
            holdout_selector,
    }, oof_output, holdout_output


def metric_line(metrics):
    auc = (
        "n/a"
        if metrics["auc"] is None
        else f"{metrics['auc']:.4f}"
    )

    return (
        f"N={metrics['n']:4d} "
        f"LL={metrics['logloss']:.5f} "
        f"BR={metrics['brier']:.5f} "
        f"AUC={auc} "
        f"ACT={metrics['actual_rate']:.3f} "
        f"P={metrics['mean_probability']:.3f} "
        f"CAL={metrics['calibration_error']:+.3f}"
    )


def run():
    ROOT.mkdir(
        parents=True,
        exist_ok=True,
    )

    all_rows = read_rows()

    universes = {
        "PRIMARY_ALIGNED6H": [
            r for r in all_rows
            if r["aligned_6h"]
        ],
        "SENSITIVITY_ALL": all_rows,
    }

    reports = {}

    for name, rows in universes.items():
        report, oof, holdout = (
            run_universe(
                name,
                rows,
            )
        )

        reports[name] = report

        prefix = name.lower()

        write_jsonl_gz(
            ROOT
            / f"{prefix}_oof.jsonl.gz",
            oof,
        )

        write_jsonl_gz(
            ROOT
            / f"{prefix}_holdout.jsonl.gz",
            holdout,
        )

    full_report = {
        "experiment":
            EXPERIMENT,
        "schema_version": 1,
        "source": str(SOURCE),
        "dev_fraction":
            DEV_FRACTION,
        "oof_folds":
            OOF_FOLDS,
        "oof_initial_fraction":
            OOF_INITIAL_FRACTION,
        "universes": reports,
    }

    REPORT_JSON.write_text(
        json.dumps(
            full_report,
            indent=2,
            ensure_ascii=False,
            sort_keys=True,
        )
        + "\n",
        encoding="utf-8",
    )

    lines = [
        "MAGICSCORE UNIFIED MARKET SELECTOR v1",
        "=" * 100,
        "",
        (
            "FIXED MODEL: L2 LOGISTIC"
        ),
        (
            "PRIMARY: aligned <= 6h"
        ),
        (
            "FINAL 20% CHRONOLOGICAL HOLDOUT "
            "UNTOUCHED BY OOF"
        ),
    ]

    for name, report in reports.items():
        lines += [
            "",
            "=" * 100,
            name,
            "=" * 100,
            (
                f"TOTAL={report['total_n']} "
                f"DEV={report['dev_n']} "
                f"OOF={report['oof_n']} "
                f"HOLDOUT={report['holdout_n']}"
            ),
            "",
            "OOF SPECIALISTS",
        ]

        for market in MARKETS:
            m = report[
                "oof_specialists"
            ][market]

            lines.append(
                f"{market:<5} SPECIALIST "
                + metric_line(
                    m["specialist"]
                )
            )
            lines.append(
                f"{'':5} MARKET     "
                + metric_line(
                    m[
                        "market_support"
                    ]
                )
            )
            lines.append(
                f"{'':5} MODEL      "
                + metric_line(
                    m[
                        "model_support"
                    ]
                )
            )

        s = report[
            "oof_selector"
        ]

        lines += [
            "",
            "OOF SELECTOR — DEVELOPMENT ONLY",
            (
                f"N={s['n']} "
                f"SELECTOR_ACC="
                f"{s['selector_accuracy']:.4f} "
                f"BEST_STATIC="
                f"{s['best_static_market']} "
                f"{s['best_static_accuracy']:.4f} "
                f"GAIN="
                f"{s['selector_gain_vs_best_static']:+.4f} "
                f"ORACLE="
                f"{s['oracle_any_market_accuracy']:.4f}"
            ),
            (
                "CHOICES="
                + json.dumps(
                    s[
                        "chosen_market_counts"
                    ],
                    sort_keys=True,
                )
            ),
            "",
            "FINAL HOLDOUT SPECIALISTS",
        ]

        for market in MARKETS:
            m = report[
                "holdout_specialists"
            ][market]

            lines.append(
                f"{market:<5} SPECIALIST "
                + metric_line(
                    m["specialist"]
                )
            )
            lines.append(
                f"{'':5} MARKET     "
                + metric_line(
                    m[
                        "market_support"
                    ]
                )
            )
            lines.append(
                f"{'':5} MODEL      "
                + metric_line(
                    m[
                        "model_support"
                    ]
                )
            )

        s = report[
            "holdout_selector"
        ]

        lines += [
            "",
            "FINAL HOLDOUT SELECTOR",
            (
                f"N={s['n']} "
                f"SELECTOR_ACC="
                f"{s['selector_accuracy']:.4f} "
                f"BEST_STATIC="
                f"{s['best_static_market']} "
                f"{s['best_static_accuracy']:.4f} "
                f"GAIN="
                f"{s['selector_gain_vs_best_static']:+.4f} "
                f"ORACLE="
                f"{s['oracle_any_market_accuracy']:.4f}"
            ),
            (
                "STATIC="
                + json.dumps(
                    s[
                        "static_accuracy"
                    ],
                    sort_keys=True,
                )
            ),
            (
                "CHOICES="
                + json.dumps(
                    s[
                        "chosen_market_counts"
                    ],
                    sort_keys=True,
                )
            ),
        ]

    REPORT_TXT.write_text(
        "\n".join(lines)
        + "\n",
        encoding="utf-8",
    )

    return full_report
