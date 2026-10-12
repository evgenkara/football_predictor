"""Retrospective M16G-Rich v2 O/U2.5 specialist evaluation.

Same temporal M16G/M14 historical universe.

Only FP4A rich-eligible matches are evaluated.

Critical comparison:

MARKET
M2B
M14
M16G_FULL
M16G_SUBSET
M16G_RICH

M16G_SUBSET is ordinary M16G refitted on the exact same
rich-eligible training matches as M16G_RICH. This isolates the
incremental value of the rich feature pack.

No prospective freeze.
No policy optimization.
No ROI gating.
No product publication.
"""

from __future__ import annotations

import gzip
import io
import json
import tempfile
from pathlib import Path

import joblib
import numpy as np
from django.core.management.base import (
    BaseCommand,
    CommandError,
)
from django.utils import timezone

from predictions.management.commands import (
    run_magicscore_coherent_totals_m16 as m16,
)

from predictions.services.model_arena.btts_m13 import (
    replay_feature_rows,
)

from predictions.services.model_arena.coherent_totals_m16 import (
    fit_coherent_totals,
    select_over_rows,
)

from predictions.services.model_arena.coherent_totals_m16_rich import (
    EXPERIMENT,
    M16G_RICH_FEATURES,
    RICH_FEATURE_NAMES as SERVICE_RICH_FEATURE_NAMES,
    fit_coherent_totals_rich,
)

from predictions.services.model_arena.models.context_features import (
    FEATURE_NAMES as FP3_FEATURE_NAMES,
)

from predictions.services.model_arena.models.rich_stats_context import (
    RICH_FEATURE_NAMES,
    RichStatsFeatureState,
    load_complete_fp4a_stats,
)

from predictions.services.model_arena.post_holdout import (
    build_post_holdout_targets,
)


LINE = 2.5

DEFAULT_OUTPUT = Path(
    "artifacts/model_arena/"
    "coherent_totals_m16_rich_v2"
)


def read_jsonl_gz(
    path: Path,
):
    rows = []

    with gzip.open(
        path,
        "rt",
        encoding="utf-8",
    ) as fh:
        for line in fh:
            line = line.strip()

            if line:
                rows.append(
                    json.loads(
                        line
                    )
                )

    return rows


def write_jsonl_gz(
    path: Path,
    rows,
):
    with path.open(
        "wb"
    ) as raw:
        with gzip.GzipFile(
            filename="",
            mode="wb",
            fileobj=raw,
            mtime=0,
        ) as fh:
            for row in rows:
                payload = (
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

                fh.write(
                    payload.encode(
                        "utf-8"
                    )
                )


def wins(
    candidate,
    baseline,
):
    return (
        candidate["logloss"]
        < baseline["logloss"]
        and candidate["brier"]
        < baseline["brier"]
    )


def metric_line(
    name,
    item,
):
    auc = (
        "NA"
        if item["roc_auc"]
        is None
        else f"{item['roc_auc']:.5f}"
    )

    return (
        f"{name:<14} "
        f"{item['n']:4d} "
        f"HIT={item['actual_hit_rate']:.4f} "
        f"P={item['mean_predicted_probability']:.4f} "
        f"CAL={item['calibration_gap']:.4f} "
        f"LL={item['logloss']:.5f} "
        f"BR={item['brier']:.5f} "
        f"AUC={auc}"
    )


def delta_line(
    name,
    value,
):
    auc = value[
        "roc_auc"
    ]

    return (
        f"{name:<18} "
        f"LL={value['logloss']:+.6f} "
        f"BR={value['brier']:+.6f} "
        f"AUC="
        + (
            "NA"
            if auc is None
            else f"{auc:+.6f}"
        )
    )


def report_text(
    report,
):
    quality = report[
        "quality"
    ]

    lines = [
        "=" * 92,
        (
            "MAGICSCORE M16G-RICH v2 "
            "— O/U 2.5 FP4A SPECIALIST"
        ),
        "=" * 92,
        "",
        (
            "RETROSPECTIVE DEVELOPMENT "
            "/ NOT FRESH VALIDATION"
        ),
        (
            "NO PROSPECTIVE FREEZE / "
            "NO PRODUCT CHANGE"
        ),
        "",
        "COVERAGE",
        (
            "Full train matches:       "
            f"{report['counts']['full_train']}"
        ),
        (
            "Rich train matches:       "
            f"{report['counts']['rich_train']} "
            f"({report['counts']['rich_train_pct']:.2f}%)"
        ),
        (
            "Full validation matches:  "
            f"{report['counts']['full_validation']}"
        ),
        (
            "Rich validation matches:  "
            f"{report['counts']['rich_validation']} "
            f"({report['counts']['rich_validation_pct']:.2f}%)"
        ),
        "",
        "PROPER SCORING — EXACT SAME RICH-ELIGIBLE VALIDATION MATCHES",
        "",
    ]

    for name in (
        "MARKET",
        "M2B",
        "M14",
        "M16G_FULL",
        "M16G_SUBSET",
        "M16G_RICH",
    ):
        lines.append(
            metric_line(
                name,
                quality[name],
            )
        )

    lines += [
        "",
        "M16G_RICH DELTAS",
        (
            "negative LL/BR delta "
            "= improvement"
        ),
    ]

    for name in (
        "MARKET",
        "M14",
        "M16G_FULL",
        "M16G_SUBSET",
    ):
        lines.append(
            delta_line(
                f"vs {name}",
                report[
                    "delta"
                ][name],
            )
        )

    lines += [
        "",
        "COHERENCE",
        (
            "max |P(O)+P(U)-1| = "
            f"{report['coherence']['max_abs_error']:.3e}"
        ),
        (
            "violations > 1e-12 = "
            f"{report['coherence']['violations_1e12']}"
        ),
        "",
        "RICH MODEL",
        (
            "features = "
            f"{report['model']['feature_count']}"
        ),
        (
            "base features = "
            f"{report['model']['base_feature_count']}"
        ),
        (
            "rich-only features = "
            f"{report['model']['rich_feature_count']}"
        ),
        (
            "L2 = "
            f"{report['model']['l2']}"
        ),
        (
            "optimizer iterations = "
            f"{report['model']['optimizer_iterations']}"
        ),
        "",
        "TOP |COEFFICIENTS|",
    ]

    for name, value in (
        report[
            "top_coefficients"
        ][:20]
    ):
        lines.append(
            f"{name:<52} "
            f"{value:+.6f}"
        )

    lines += [
        "",
        "DECISION",
        (
            "BEATS MARKET LL + BRIER:      "
            + (
                "YES"
                if report[
                    "beats_market"
                ]
                else "NO"
            )
        ),
        (
            "BEATS M14 LL + BRIER:         "
            + (
                "YES"
                if report[
                    "beats_m14"
                ]
                else "NO"
            )
        ),
        (
            "BEATS M16G FULL LL + BRIER:   "
            + (
                "YES"
                if report[
                    "beats_m16g_full"
                ]
                else "NO"
            )
        ),
        (
            "BEATS SAME-SUBSET M16G:        "
            + (
                "YES"
                if report[
                    "beats_m16g_subset"
                ]
                else "NO"
            )
        ),
        (
            "COHERENCE CONTRACT:            "
            + (
                "PASS"
                if report[
                    "coherence_pass"
                ]
                else "FAIL"
            )
        ),
        (
            "PRIMARY RICH PASS:             "
            + (
                "YES"
                if report[
                    "primary_pass"
                ]
                else "NO"
            )
        ),
        "",
    ]

    if report[
        "primary_pass"
    ]:
        lines += [
            (
                "NEXT: eligible for "
                "prospective specialist "
                "freeze design."
            ),
            (
                "Do not promote directly "
                "to Official Picks."
            ),
        ]
    else:
        lines += [
            (
                "NEXT: keep M16G-Rich "
                "retrospective only."
            ),
            (
                "Do not create "
                "prospective freeze."
            ),
        ]

    lines.append(
        ""
    )

    return "\n".join(
        lines
    )


def build_report(
    output: Path,
):
    if tuple(SERVICE_RICH_FEATURE_NAMES) != tuple(RICH_FEATURE_NAMES):
        raise CommandError(
            "M16G-Rich local feature schema differs "
            "from canonical FP4A RICH_FEATURE_NAMES"
        )

    captured = {}

    original_fit = (
        m16.fit_coherent_totals
    )

    def capture_fit(
        rows,
        *,
        line,
    ):
        captured[
            "train"
        ] = [
            dict(row)
            for row in rows
        ]

        return original_fit(
            rows,
            line=line,
        )

    try:
        with tempfile.TemporaryDirectory(
            prefix=(
                "m16g-rich-v2-"
            )
        ) as tmp:
            tmp = Path(
                tmp
            )

            m16.fit_coherent_totals = (
                capture_fit
            )

            try:
                m16.build_report(
                    tmp
                )
            finally:
                m16.fit_coherent_totals = (
                    original_fit
                )

            validation = (
                read_jsonl_gz(
                    tmp
                    / (
                        "m16g_25_validation_"
                        "over.jsonl.gz"
                    )
                )
            )

    finally:
        m16.fit_coherent_totals = (
            original_fit
        )

    train = captured.get(
        "train"
    )

    if not train:
        raise CommandError(
            "M16G train capture failed"
        )

    train_over = (
        select_over_rows(
            train,
            line=LINE,
        )
    )

    validation_over = (
        select_over_rows(
            validation,
            line=LINE,
        )
    )

    train_ids = {
        int(
            row["match_id"]
        )
        for row in train_over
    }

    validation_ids = {
        int(
            row["match_id"]
        )
        for row in validation_over
    }

    if (
        train_ids
        & validation_ids
    ):
        raise CommandError(
            "train/validation overlap"
        )

    selected_ids = (
        train_ids
        | validation_ids
    )

    now = timezone.now()

    targets = (
        build_post_holdout_targets(
            now
        )
    )

    stats_by_match = (
        load_complete_fp4a_stats(
            end=now
        )
    )

    replay = replay_feature_rows(
        targets,
        selected_ids,
        RichStatsFeatureState(
            stats_by_match
        ),
    )

    rich_start = len(
        FP3_FEATURE_NAMES
    )

    def attach(
        rows,
    ):
        result = []

        for source in rows:
            match_id = int(
                source[
                    "match_id"
                ]
            )

            replay_row = (
                replay.get(
                    match_id
                )
            )

            if replay_row is None:
                continue

            rich_full = (
                replay_row[2]
            )

            if rich_full is None:
                continue

            rich_full = np.asarray(
                rich_full,
                dtype=float,
            )

            rich_only = (
                rich_full[
                    rich_start:
                ]
            )

            if len(
                rich_only
            ) != len(
                RICH_FEATURE_NAMES
            ):
                raise CommandError(
                    "rich-only width "
                    "mismatch"
                )

            if not np.all(
                np.isfinite(
                    rich_only
                )
            ):
                raise CommandError(
                    "nonfinite rich vector"
                )

            row = dict(
                source
            )

            row[
                "rich_features"
            ] = [
                float(v)
                for v in rich_only
            ]

            result.append(
                row
            )

        return result

    train_rich = attach(
        train_over
    )

    validation_rich = attach(
        validation_over
    )

    if len(
        train_rich
    ) < 1000:
        raise CommandError(
            "rich training sample "
            "below predeclared 1000"
        )

    if len(
        validation_rich
    ) < 500:
        raise CommandError(
            "rich validation sample "
            "below predeclared 500"
        )

    # --------------------------------------------------------
    # Same-subset ordinary M16G control.
    # --------------------------------------------------------

    subset_model = (
        fit_coherent_totals(
            train_rich,
            line=LINE,
        )
    )

    rich_model = (
        fit_coherent_totals_rich(
            train_rich,
            line=LINE,
        )
    )

    y = np.asarray(
        [
            int(
                row["hit"]
            )
            for row in (
                validation_rich
            )
        ],
        dtype=float,
    )

    p_market = np.asarray(
        [
            float(
                row[
                    "market_probability"
                ]
            )
            for row in (
                validation_rich
            )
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
            for row in (
                validation_rich
            )
        ],
        dtype=float,
    )

    p_m14 = np.asarray(
        [
            float(
                row[
                    "m14_probability"
                ]
            )
            for row in (
                validation_rich
            )
        ],
        dtype=float,
    )

    p_full = np.asarray(
        [
            float(
                row[
                    "m16g_probability_over"
                ]
            )
            for row in (
                validation_rich
            )
        ],
        dtype=float,
    )

    p_subset = (
        subset_model.predict_over(
            validation_rich
        )
    )

    p_rich = (
        rich_model.predict_over(
            validation_rich
        )
    )

    p_under = (
        rich_model.predict_under(
            validation_rich
        )
    )

    quality = {
        "MARKET": (
            m16.probability_quality(
                y,
                p_market,
            )
        ),
        "M2B": (
            m16.probability_quality(
                y,
                p_m2b,
            )
        ),
        "M14": (
            m16.probability_quality(
                y,
                p_m14,
            )
        ),
        "M16G_FULL": (
            m16.probability_quality(
                y,
                p_full,
            )
        ),
        "M16G_SUBSET": (
            m16.probability_quality(
                y,
                p_subset,
            )
        ),
        "M16G_RICH": (
            m16.probability_quality(
                y,
                p_rich,
            )
        ),
    }

    delta = {
        name: (
            m16.metric_delta(
                quality[
                    "M16G_RICH"
                ],
                quality[name],
            )
        )
        for name in (
            "MARKET",
            "M14",
            "M16G_FULL",
            "M16G_SUBSET",
        )
    }

    coherence_error = np.abs(
        p_rich
        + p_under
        - 1.0
    )

    coherence = {
        "max_abs_error": float(
            np.max(
                coherence_error
            )
        ),
        "mean_abs_error": float(
            np.mean(
                coherence_error
            )
        ),
        "violations_1e12": int(
            np.sum(
                coherence_error
                > 1e-12
            )
        ),
    }

    beats_market = wins(
        quality["M16G_RICH"],
        quality["MARKET"],
    )

    beats_m14 = wins(
        quality["M16G_RICH"],
        quality["M14"],
    )

    beats_full = wins(
        quality["M16G_RICH"],
        quality["M16G_FULL"],
    )

    beats_subset = wins(
        quality["M16G_RICH"],
        quality["M16G_SUBSET"],
    )

    coherence_pass = (
        coherence[
            "violations_1e12"
        ] == 0
        and coherence[
            "max_abs_error"
        ] <= 1e-12
    )

    # Deliberately strict predeclared gate.
    primary_pass = (
        beats_market
        and beats_m14
        and beats_full
        and beats_subset
        and coherence_pass
    )

    coefficients = sorted(
        [
            (
                name,
                float(value),
            )
            for name, value in zip(
                rich_model.feature_names,
                rich_model.coefficients,
            )
        ],
        key=lambda item: (
            -abs(
                item[1]
            ),
            item[0],
        ),
    )

    report = {
        "experiment": EXPERIMENT,
        "market": (
            "TOTAL_GOALS_2.5"
        ),
        "warning": (
            "RETROSPECTIVE DEVELOPMENT "
            "/ NOT FRESH VALIDATION"
        ),
        "cutoff": (
            m16.m14_runner.CUTOFF
            .isoformat()
        ),
        "as_of": now.isoformat(),
        "prospective_freeze_created": (
            False
        ),
        "product_change": False,
        "counts": {
            "full_train": len(
                train_over
            ),
            "rich_train": len(
                train_rich
            ),
            "rich_train_pct": (
                100.0
                * len(
                    train_rich
                )
                / len(
                    train_over
                )
            ),
            "full_validation": len(
                validation_over
            ),
            "rich_validation": len(
                validation_rich
            ),
            "rich_validation_pct": (
                100.0
                * len(
                    validation_rich
                )
                / len(
                    validation_over
                )
            ),
        },
        "model": {
            "feature_count": len(
                M16G_RICH_FEATURES
            ),
            "base_feature_count": (
                len(
                    M16G_RICH_FEATURES
                )
                - len(
                    RICH_FEATURE_NAMES
                )
            ),
            "rich_feature_count": (
                len(
                    RICH_FEATURE_NAMES
                )
            ),
            "l2": float(
                rich_model.l2_lambda
            ),
            "optimizer_success": (
                bool(
                    rich_model
                    .optimizer_success
                )
            ),
            "optimizer_iterations": (
                int(
                    rich_model
                    .optimizer_iterations
                )
            ),
            "optimizer_objective": (
                float(
                    rich_model
                    .optimizer_objective
                )
            ),
        },
        "quality": quality,
        "delta": delta,
        "coherence": coherence,
        "top_coefficients": (
            coefficients
        ),
        "beats_market": (
            beats_market
        ),
        "beats_m14": beats_m14,
        "beats_m16g_full": (
            beats_full
        ),
        "beats_m16g_subset": (
            beats_subset
        ),
        "coherence_pass": (
            coherence_pass
        ),
        "primary_pass": (
            primary_pass
        ),
    }

    output.mkdir(
        parents=True,
        exist_ok=True,
    )

    joblib.dump(
        rich_model,
        output
        / "m16g_rich_25_model.joblib",
    )

    joblib.dump(
        subset_model,
        output
        / (
            "m16g_subset_control_"
            "25_model.joblib"
        ),
    )

    rows_out = []

    for (
        row,
        p0,
        p1,
        p2,
    ) in zip(
        validation_rich,
        p_full,
        p_subset,
        p_rich,
    ):
        item = dict(
            row
        )

        item[
            "m16g_full_probability"
        ] = float(
            p0
        )

        item[
            "m16g_subset_probability"
        ] = float(
            p1
        )

        item[
            "m16g_rich_probability"
        ] = float(
            p2
        )

        item[
            "m16g_rich_under_probability"
        ] = float(
            1.0 - p2
        )

        rows_out.append(
            item
        )

    write_jsonl_gz(
        output
        / (
            "m16g_rich_25_"
            "validation.jsonl.gz"
        ),
        rows_out,
    )

    (
        output
        / "m16g_rich_validation.json"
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
        / "m16g_rich_validation.txt"
    ).write_text(
        text,
        encoding="utf-8",
    )

    return report


class Command(BaseCommand):
    help = (
        "Run retrospective M16G-Rich "
        "O/U2.5 FP4A specialist validation."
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
        report = build_report(
            Path(
                options[
                    "output_dir"
                ]
            )
        )

        self.stdout.write(
            report_text(
                report
            )
        )
