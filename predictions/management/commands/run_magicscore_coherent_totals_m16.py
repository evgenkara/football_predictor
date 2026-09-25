"""Retrospective M16G coherent O/U 2.5 validation.

This command intentionally reuses the exact M14 historical data builder
inside a temporary output directory.

It does NOT:
- modify M14 artifacts;
- create a prospective freeze;
- touch Official Picks;
- touch product delivery;
- use future match outcomes as features.

M16G is evaluated as one binary event per match:

    total_goals > 2.5

UNDER is always derived as:

    P(UNDER) = 1 - P(OVER)
"""

from __future__ import annotations

import gzip
import io
import json
import tempfile
from pathlib import Path

import joblib
import numpy as np
from django.core.management import call_command
from django.core.management.base import (
    BaseCommand,
    CommandError,
)
from sklearn.metrics import roc_auc_score

from predictions.management.commands import (
    run_magicscore_totals_m14 as m14_runner,
)
from predictions.services.model_arena.coherent_totals_m16 import (
    EXPERIMENT,
    M16G_FEATURES,
    fit_coherent_totals,
    select_over_rows,
)


LINE = 2.5

DEFAULT_OUTPUT = Path(
    "artifacts/model_arena/coherent_totals_m16_v1"
)


def read_gzip_jsonl(path: Path) -> list[dict]:
    rows = []

    with gzip.open(
        path,
        "rt",
        encoding="utf-8",
    ) as stream:
        for line in stream:
            line = line.strip()

            if line:
                rows.append(
                    json.loads(line)
                )

    return rows


def write_gzip_jsonl(
    path: Path,
    rows: list[dict],
) -> None:
    with path.open("wb") as raw:
        with gzip.GzipFile(
            filename="",
            mode="wb",
            fileobj=raw,
            mtime=0,
        ) as compressed:
            for row in rows:
                payload = (
                    json.dumps(
                        row,
                        sort_keys=True,
                        separators=(",", ":"),
                    )
                    + "\n"
                )

                compressed.write(
                    payload.encode("utf-8")
                )


def probability_quality(
    labels,
    probabilities,
) -> dict:
    y = np.asarray(
        labels,
        dtype=float,
    )

    p = np.asarray(
        probabilities,
        dtype=float,
    )

    if not len(y):
        raise CommandError(
            "Empty probability evaluation set"
        )

    if y.shape != p.shape:
        raise CommandError(
            "Probability/label shape mismatch"
        )

    p = np.clip(
        p,
        1e-12,
        1.0 - 1e-12,
    )

    logloss = -np.mean(
        y * np.log(p)
        + (1.0 - y) * np.log(1.0 - p)
    )

    brier = np.mean(
        (p - y) ** 2
    )

    hit_rate = float(
        np.mean(y)
    )

    mean_probability = float(
        np.mean(p)
    )

    if len(np.unique(y)) == 2:
        auc = float(
            roc_auc_score(
                y,
                p,
            )
        )
    else:
        auc = None

    return {
        "n": int(len(y)),
        "actual_hit_rate": hit_rate,
        "mean_predicted_probability": (
            mean_probability
        ),
        "calibration_gap": abs(
            mean_probability - hit_rate
        ),
        "logloss": float(logloss),
        "brier": float(brier),
        "roc_auc": auc,
    }


def metric_delta(
    candidate: dict,
    baseline: dict,
) -> dict:
    result = {}

    for key in (
        "logloss",
        "brier",
        "roc_auc",
    ):
        left = candidate.get(key)
        right = baseline.get(key)

        if left is None or right is None:
            result[key] = None
        else:
            result[key] = float(
                left - right
            )

    return result


def coherence_stats(values) -> dict:
    values = np.asarray(
        values,
        dtype=float,
    )

    if not len(values):
        return {
            "n": 0,
            "mean_abs_error": None,
            "max_abs_error": None,
            "violations_1e12": 0,
        }

    absolute = np.abs(values)

    return {
        "n": int(len(values)),
        "mean_abs_error": float(
            np.mean(absolute)
        ),
        "max_abs_error": float(
            np.max(absolute)
        ),
        "violations_1e12": int(
            np.sum(
                absolute > 1e-12
            )
        ),
    }


def format_metric(value) -> str:
    if value is None:
        return "      NA"

    return f"{value:8.5f}"


def report_text(report: dict) -> str:
    quality = report["quality"]

    lines = [
        "=" * 84,
        "MAGICSCORE M16G COHERENT TOTALS v1 — O/U 2.5",
        "=" * 84,
        "",
        "RETROSPECTIVE DEVELOPMENT / NOT FRESH VALIDATION",
        "NO PROSPECTIVE FREEZE / NO PRODUCT CHANGE",
        "",
        "DATA",
        (
            "M14 original train:      "
            f"{report['counts']['m14_train_rows']} rows"
        ),
        (
            "M16G OVER train:         "
            f"{report['counts']['m16g_train_rows']} matches"
        ),
        (
            "M14 validation O/U2.5:   "
            f"{report['counts']['m14_validation_rows']} rows"
        ),
        (
            "M16G OVER validation:    "
            f"{report['counts']['m16g_validation_rows']} matches"
        ),
        (
            "Complete O/U pairs:      "
            f"{report['counts']['complete_validation_pairs']}"
        ),
        "",
        "PROPER SCORING — SAME OVER MATCHES",
        "",
        (
            "MODEL        N       HIT    MEAN_P      CAL"
            "        LL     BRIER      AUC"
        ),
    ]

    for name in (
        "MARKET",
        "M2B_TOTAL",
        "M14",
        "M16G",
    ):
        item = quality[name]

        auc = (
            "    NA"
            if item["roc_auc"] is None
            else f"{item['roc_auc']:7.4f}"
        )

        lines.append(
            f"{name:<10} "
            f"{item['n']:5d} "
            f"{item['actual_hit_rate']:8.4f} "
            f"{item['mean_predicted_probability']:9.4f} "
            f"{item['calibration_gap']:8.4f} "
            f"{item['logloss']:8.5f} "
            f"{item['brier']:8.5f} "
            f"{auc}"
        )

    lines += [
        "",
        "DELTA VS MARKET",
        (
            "M14   "
            f"LL {format_metric(report['delta_vs_market']['M14']['logloss'])} "
            f"BR {format_metric(report['delta_vs_market']['M14']['brier'])} "
            f"AUC {format_metric(report['delta_vs_market']['M14']['roc_auc'])}"
        ),
        (
            "M16G  "
            f"LL {format_metric(report['delta_vs_market']['M16G']['logloss'])} "
            f"BR {format_metric(report['delta_vs_market']['M16G']['brier'])} "
            f"AUC {format_metric(report['delta_vs_market']['M16G']['roc_auc'])}"
        ),
        "",
        "DELTA M16G VS M14",
        (
            f"LL {format_metric(report['delta_vs_m14']['logloss'])} "
            f"BR {format_metric(report['delta_vs_m14']['brier'])} "
            f"AUC {format_metric(report['delta_vs_m14']['roc_auc'])}"
        ),
        "",
        "COHERENCE",
    ]

    for name in (
        "MARKET_NATIVE",
        "M2B_NATIVE",
        "M14_NATIVE",
        "M16G",
    ):
        item = report["coherence"][name]

        mean_value = item["mean_abs_error"]
        max_value = item["max_abs_error"]

        lines.append(
            f"{name:<14} "
            f"N={item['n']:4d} "
            f"MEAN_ABS="
            f"{mean_value if mean_value is not None else 'NA'} "
            f"MAX_ABS="
            f"{max_value if max_value is not None else 'NA'} "
            f"VIOL={item['violations_1e12']}"
        )

    calibration = report["calibration"]

    lines += [
        "",
        "CALIBRATION",
        (
            "OVER  "
            f"HIT={calibration['OVER']['hit_rate']:.4f} "
            f"MKT={calibration['OVER']['market_mean']:.4f} "
            f"M2B={calibration['OVER']['m2b_mean']:.4f} "
            f"M14={calibration['OVER']['m14_mean']:.4f} "
            f"M16G={calibration['OVER']['m16g_mean']:.4f}"
        ),
        (
            "UNDER (derived complements) "
            f"HIT={calibration['UNDER_DERIVED']['hit_rate']:.4f} "
            f"MKT={calibration['UNDER_DERIVED']['market_mean']:.4f} "
            f"M2B={calibration['UNDER_DERIVED']['m2b_mean']:.4f} "
            f"M14C={calibration['UNDER_DERIVED']['m14_complement_mean']:.4f} "
            f"M16G={calibration['UNDER_DERIVED']['m16g_mean']:.4f}"
        ),
        "",
        "TOP COEFFICIENTS",
    ]

    for name, value in report["coefficients"]:
        lines.append(
            f"{name:<28} {value:+.6f}"
        )

    lines += [
        "",
        "DECISION",
        (
            "BEATS M14 PROPER SCORING: "
            + (
                "YES"
                if report["beats_m14"]
                else "NO"
            )
        ),
        (
            "BEATS MARKET LL + BRIER:  "
            + (
                "YES"
                if report["primary_pass"]
                else "NO"
            )
        ),
        (
            "COHERENCE CONTRACT:       "
            + (
                "PASS"
                if report["coherence_pass"]
                else "FAIL"
            )
        ),
        "",
    ]

    if report["primary_pass"]:
        lines += [
            "NEXT: candidate for frozen prospective M16G shadow.",
            "Do NOT promote directly to Official Picks.",
        ]
    else:
        lines += [
            "NEXT: remain retrospective research only.",
            "Do NOT create a prospective freeze.",
        ]

    lines.append("")

    return "\n".join(lines)


def build_report(
    output: Path,
) -> dict:
    captured = {}

    original_fit_offset = (
        m14_runner.fit_offset
    )

    def capture_fit_offset(
        rows,
        line,
    ):
        if float(line) == LINE:
            captured["train_rows"] = [
                dict(row)
                for row in rows
            ]

        return original_fit_offset(
            rows,
            line,
        )

    stdout = io.StringIO()
    stderr = io.StringIO()

    try:
        with tempfile.TemporaryDirectory(
            prefix="magicscore-m16g-m14-"
        ) as temp_dir:
            temporary_output = Path(
                temp_dir
            )

            m14_runner.fit_offset = (
                capture_fit_offset
            )

            try:
                call_command(
                    "run_magicscore_totals_m14",
                    output_dir=str(
                        temporary_output
                    ),
                    verbosity=0,
                    stdout=stdout,
                    stderr=stderr,
                )
            finally:
                m14_runner.fit_offset = (
                    original_fit_offset
                )

            validation_rows = (
                read_gzip_jsonl(
                    temporary_output
                    / "m14_validation_predictions.jsonl.gz"
                )
            )

            m14_report = json.loads(
                (
                    temporary_output
                    / "m14_time_validation.json"
                ).read_text(
                    encoding="utf-8"
                )
            )

    except Exception as exc:
        m14_runner.fit_offset = (
            original_fit_offset
        )

        diagnostic = (
            stdout.getvalue()
            + "\n"
            + stderr.getvalue()
        )[-5000:]

        raise CommandError(
            "Temporary M14 rebuild failed:\n"
            f"{exc}\n\n"
            f"{diagnostic}"
        ) from exc

    train_rows = captured.get(
        "train_rows"
    )

    if not train_rows:
        raise CommandError(
            "M14 O/U2.5 training rows "
            "were not captured"
        )

    validation_25 = [
        dict(row)
        for row in validation_rows
        if float(row["line"]) == LINE
    ]

    if not validation_25:
        raise CommandError(
            "No M14 O/U2.5 validation rows"
        )

    train_over = select_over_rows(
        train_rows,
        line=LINE,
    )

    validation_over = select_over_rows(
        validation_25,
        line=LINE,
    )

    train_match_ids = {
        int(row["match_id"])
        for row in train_over
    }

    validation_match_ids = {
        int(row["match_id"])
        for row in validation_over
    }

    overlap = (
        train_match_ids
        & validation_match_ids
    )

    if overlap:
        raise CommandError(
            "M16G train/validation match overlap: "
            f"{len(overlap)}"
        )

    model = fit_coherent_totals(
        train_rows,
        line=LINE,
    )

    p_m16_over = model.predict_over(
        validation_over
    )

    p_m16_under = model.predict_under(
        validation_over
    )

    labels = np.asarray(
        [
            int(row["hit"])
            for row in validation_over
        ],
        dtype=float,
    )

    p_market = np.asarray(
        [
            float(
                row["market_probability"]
            )
            for row in validation_over
        ],
        dtype=float,
    )

    p_m2b = np.asarray(
        [
            float(
                row[
                    "m2b_total_probability"
                ]
            )
            for row in validation_over
        ],
        dtype=float,
    )

    p_m14 = np.asarray(
        [
            float(
                row["m14_probability"]
            )
            for row in validation_over
        ],
        dtype=float,
    )

    quality = {
        "MARKET": probability_quality(
            labels,
            p_market,
        ),
        "M2B_TOTAL": probability_quality(
            labels,
            p_m2b,
        ),
        "M14": probability_quality(
            labels,
            p_m14,
        ),
        "M16G": probability_quality(
            labels,
            p_m16_over,
        ),
    }

    delta_vs_market = {
        "M14": metric_delta(
            quality["M14"],
            quality["MARKET"],
        ),
        "M16G": metric_delta(
            quality["M16G"],
            quality["MARKET"],
        ),
    }

    delta_vs_m14 = metric_delta(
        quality["M16G"],
        quality["M14"],
    )

    pair_map = {}

    for row in validation_25:
        match_id = int(
            row["match_id"]
        )

        outcome = str(
            row["outcome"]
        ).upper()

        pair = pair_map.setdefault(
            match_id,
            {},
        )

        if outcome in pair:
            raise CommandError(
                "Duplicate validation side: "
                f"{match_id} {outcome}"
            )

        pair[outcome] = row

    complete_pairs = [
        pair
        for pair in pair_map.values()
        if set(pair) == {
            "OVER",
            "UNDER",
        }
    ]

    market_errors = []
    m2b_errors = []
    m14_errors = []

    for pair in complete_pairs:
        over = pair["OVER"]
        under = pair["UNDER"]

        market_errors.append(
            float(
                over["market_probability"]
            )
            + float(
                under["market_probability"]
            )
            - 1.0
        )

        m2b_errors.append(
            float(
                over[
                    "m2b_total_probability"
                ]
            )
            + float(
                under[
                    "m2b_total_probability"
                ]
            )
            - 1.0
        )

        m14_errors.append(
            float(
                over["m14_probability"]
            )
            + float(
                under["m14_probability"]
            )
            - 1.0
        )

    m16_errors = (
        p_m16_over
        + p_m16_under
        - 1.0
    )

    coherence = {
        "MARKET_NATIVE": coherence_stats(
            market_errors
        ),
        "M2B_NATIVE": coherence_stats(
            m2b_errors
        ),
        "M14_NATIVE": coherence_stats(
            m14_errors
        ),
        "M16G": coherence_stats(
            m16_errors
        ),
    }

    calibration = {
        "OVER": {
            "n": int(len(labels)),
            "hit_rate": float(
                np.mean(labels)
            ),
            "market_mean": float(
                np.mean(p_market)
            ),
            "m2b_mean": float(
                np.mean(p_m2b)
            ),
            "m14_mean": float(
                np.mean(p_m14)
            ),
            "m16g_mean": float(
                np.mean(p_m16_over)
            ),
        },
        "UNDER_DERIVED": {
            "n": int(len(labels)),
            "hit_rate": float(
                np.mean(1.0 - labels)
            ),
            "market_mean": float(
                np.mean(1.0 - p_market)
            ),
            "m2b_mean": float(
                np.mean(1.0 - p_m2b)
            ),
            "m14_complement_mean": float(
                np.mean(1.0 - p_m14)
            ),
            "m16g_mean": float(
                np.mean(p_m16_under)
            ),
        },
    }

    coefficients = [
        (
            name,
            float(value),
        )
        for name, value in sorted(
            zip(
                model.feature_names,
                model.coefficients,
            ),
            key=lambda item: (
                -abs(item[1]),
                item[0],
            ),
        )
    ]

    primary_pass = (
        delta_vs_market["M16G"][
            "logloss"
        ] < 0.0
        and delta_vs_market["M16G"][
            "brier"
        ] < 0.0
    )

    beats_m14 = (
        delta_vs_m14[
            "logloss"
        ] < 0.0
        and delta_vs_m14[
            "brier"
        ] < 0.0
    )

    coherence_pass = (
        coherence["M16G"][
            "max_abs_error"
        ] is not None
        and coherence["M16G"][
            "max_abs_error"
        ] <= 1e-12
        and coherence["M16G"][
            "violations_1e12"
        ] == 0
    )

    full_m14_25 = (
        m14_report["arenas"]["2.5"]
    )

    report = {
        "experiment": EXPERIMENT,
        "market": "TOTAL_GOALS_2.5",
        "warning": (
            "RETROSPECTIVE DEVELOPMENT "
            "/ NOT FRESH VALIDATION"
        ),
        "prospective_freeze_created": False,
        "product_change": False,
        "cutoff": (
            m14_runner.CUTOFF.isoformat()
        ),
        "source": {
            "builder": (
                "run_magicscore_totals_m14"
            ),
            "source_path": str(
                m14_runner.DEFAULT_SOURCE
            ),
            "m14_rebuild_source": (
                m14_report.get("source")
            ),
            "reference_m14_full_counts": (
                full_m14_25.get("counts")
            ),
            "reference_m14_full_quality": (
                full_m14_25.get("quality")
            ),
        },
        "counts": {
            "m14_train_rows": len(
                train_rows
            ),
            "m16g_train_rows": len(
                train_over
            ),
            "m14_validation_rows": len(
                validation_25
            ),
            "m16g_validation_rows": len(
                validation_over
            ),
            "m16g_train_matches": len(
                train_match_ids
            ),
            "m16g_validation_matches": len(
                validation_match_ids
            ),
            "complete_validation_pairs": len(
                complete_pairs
            ),
        },
        "optimizer": {
            "success": bool(
                model.optimizer_success
            ),
            "iterations": int(
                model.optimizer_iterations
            ),
            "objective": float(
                model.optimizer_objective
            ),
        },
        "quality": quality,
        "delta_vs_market": (
            delta_vs_market
        ),
        "delta_vs_m14": delta_vs_m14,
        "coherence": coherence,
        "calibration": calibration,
        "coefficients": coefficients,
        "primary_pass": bool(
            primary_pass
        ),
        "beats_m14": bool(
            beats_m14
        ),
        "coherence_pass": bool(
            coherence_pass
        ),
    }

    output.mkdir(
        parents=True,
        exist_ok=True,
    )

    joblib.dump(
        model,
        output
        / "m16g_25_model.joblib",
    )

    validation_output = []

    for row, p_over, p_under in zip(
        validation_over,
        p_m16_over,
        p_m16_under,
    ):
        item = dict(row)

        item["m16g_probability_over"] = (
            float(p_over)
        )

        item["m16g_probability_under"] = (
            float(p_under)
        )

        item["m16g_market_edge_over"] = (
            float(
                p_over
                - row["market_probability"]
            )
        )

        validation_output.append(
            item
        )

    write_gzip_jsonl(
        output
        / "m16g_25_validation_over.jsonl.gz",
        validation_output,
    )

    (
        output
        / "m16g_time_validation.json"
    ).write_text(
        json.dumps(
            report,
            indent=2,
            sort_keys=True,
        )
        + "\n",
        encoding="utf-8",
    )

    text = report_text(
        report
    )

    (
        output
        / "m16g_time_validation.txt"
    ).write_text(
        text,
        encoding="utf-8",
    )

    return report


class Command(BaseCommand):
    help = (
        "Run retrospective coherent M16G "
        "O/U 2.5 validation."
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
            options["output_dir"]
        )

        report = build_report(
            output
        )

        self.stdout.write(
            report_text(
                report
            )
        )
