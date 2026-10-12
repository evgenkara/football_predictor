"""M16G Compact pre-cutoff walk-forward development arena.

The already-inspected post-2026-09-15 period is NOT scored here.

Development universe:
    kickoff < 2026-09-15

Four expanding temporal folds:
    first 40% of kickoff batches = initial training
    remaining 60% = four sequential validation blocks

All models are compared on identical FP4A-rich-eligible OVER 2.5
matches.

No ROI.
No threshold optimization.
No final model freeze.
No product use.
"""

from __future__ import annotations

import gzip
import io
import json
import tempfile
from datetime import datetime
from pathlib import Path

import numpy as np
from django.core.management import (
    call_command,
)
from django.core.management.base import (
    BaseCommand,
    CommandError,
)

from predictions.management.commands import (
    run_magicscore_coherent_totals_m16 as m16,
)
from predictions.management.commands import (
    run_magicscore_totals_m14 as m14_runner,
)

from predictions.services.model_arena.btts_m13 import (
    replay_feature_rows,
)

from predictions.services.model_arena.coherent_totals_m16 import (
    fit_coherent_totals,
    select_over_rows,
)

from predictions.services.model_arena.coherent_totals_m16_compact import (
    COMPACT_RICH_FEATURES,
    EXPERIMENT,
    M16G_COMPACT_FEATURES,
    fit_coherent_totals_compact,
)

from predictions.services.model_arena.coherent_totals_m16_rich import (
    RICH_FEATURE_NAMES,
)

from predictions.services.model_arena.models.context_features import (
    FEATURE_NAMES as FP3_FEATURE_NAMES,
)

from predictions.services.model_arena.models.rich_stats_context import (
    RICH_FEATURE_NAMES as CANONICAL_RICH_FEATURE_NAMES,
    RichStatsFeatureState,
    load_complete_fp4a_stats,
)

from predictions.services.model_arena.post_holdout import (
    build_post_holdout_targets,
)

from predictions.services.model_arena.totals_m14 import (
    fit_offset as fit_m14_offset,
)


LINE = 2.5
FOLDS = 4
INITIAL_TRAIN_FRACTION = 0.40

DEFAULT_OUTPUT = Path(
    "artifacts/model_arena/"
    "coherent_totals_m16_compact_dev_v1"
)


def dt(value):
    result = (
        datetime.fromisoformat(
            value
        )
        if isinstance(
            value,
            str,
        )
        else value
    )

    if result.tzinfo is None:
        raise CommandError(
            "naive kickoff"
        )

    return result


def write_jsonl_gz(
    path,
    rows,
):
    with Path(path).open(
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
                        )
                        + "\n"
                    ).encode(
                        "utf-8"
                    )
                )


def capture_m14_train():
    captured = {}

    original = (
        m14_runner.fit_offset
    )

    def capture(
        rows,
        line,
    ):
        if float(line) == LINE:
            captured[
                "rows"
            ] = [
                dict(row)
                for row in rows
            ]

        return original(
            rows,
            line,
        )

    stdout = io.StringIO()
    stderr = io.StringIO()

    try:
        with tempfile.TemporaryDirectory(
            prefix=(
                "m16g-compact-builder-"
            )
        ) as tmp:
            m14_runner.fit_offset = (
                capture
            )

            try:
                call_command(
                    "run_magicscore_totals_m14",
                    output_dir=tmp,
                    verbosity=0,
                    stdout=stdout,
                    stderr=stderr,
                )
            finally:
                m14_runner.fit_offset = (
                    original
                )

    finally:
        m14_runner.fit_offset = (
            original
        )

    rows = captured.get(
        "rows"
    )

    if not rows:
        raise CommandError(
            "failed to capture M14 "
            "O/U2.5 training rows"
        )

    cutoff = (
        m14_runner.CUTOFF
    )

    bad = [
        row
        for row in rows
        if dt(
            row["kickoff"]
        ) >= cutoff
    ]

    if bad:
        raise CommandError(
            "captured data crosses "
            "M14 cutoff"
        )

    return rows


def attach_rich(
    over_rows,
):
    ids = {
        int(
            row["match_id"]
        )
        for row in over_rows
    }

    # Crucially: build only up to the old
    # M14 cutoff. No post-cutoff rich state.
    as_of = (
        m14_runner.CUTOFF
    )

    targets = (
        build_post_holdout_targets(
            as_of
        )
    )

    stats = (
        load_complete_fp4a_stats(
            end=as_of
        )
    )

    replay = replay_feature_rows(
        targets,
        ids,
        RichStatsFeatureState(
            stats
        ),
    )

    rich_start = len(
        FP3_FEATURE_NAMES
    )

    result = []

    for source in over_rows:
        match_id = int(
            source[
                "match_id"
            ]
        )

        item = replay.get(
            match_id
        )

        if item is None:
            continue

        rich_full = item[2]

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

        if rich_only.shape != (
            len(
                RICH_FEATURE_NAMES
            ),
        ):
            raise CommandError(
                "FP4A rich-only width mismatch"
            )

        if not np.all(
            np.isfinite(
                rich_only
            )
        ):
            raise CommandError(
                "nonfinite FP4A vector"
            )

        row = dict(
            source
        )

        row[
            "rich_features"
        ] = [
            float(value)
            for value in rich_only
        ]

        result.append(
            row
        )

    return result


def build_folds(
    rows,
):
    kickoff_batches = sorted(
        {
            dt(
                row["kickoff"]
            )
            for row in rows
        }
    )

    if len(
        kickoff_batches
    ) < 20:
        raise CommandError(
            "too few kickoff batches"
        )

    initial = int(
        len(
            kickoff_batches
        )
        * INITIAL_TRAIN_FRACTION
    )

    initial = max(
        1,
        min(
            initial,
            len(
                kickoff_batches
            )
            - FOLDS,
        ),
    )

    remaining = (
        len(
            kickoff_batches
        )
        - initial
    )

    boundaries = [
        initial
        + round(
            remaining
            * i
            / FOLDS
        )
        for i in range(
            FOLDS + 1
        )
    ]

    folds = []

    for index in range(
        FOLDS
    ):
        start = boundaries[
            index
        ]

        end = boundaries[
            index + 1
        ]

        validation_times = (
            kickoff_batches[
                start:end
            ]
        )

        if not validation_times:
            raise CommandError(
                "empty validation fold"
            )

        val_start = (
            validation_times[0]
        )

        val_end = (
            validation_times[-1]
        )

        train_rows = [
            row
            for row in rows
            if dt(
                row["kickoff"]
            ) < val_start
        ]

        validation_rows = [
            row
            for row in rows
            if (
                val_start
                <= dt(
                    row["kickoff"]
                )
                <= val_end
            )
        ]

        if not train_rows:
            raise CommandError(
                "empty fold training set"
            )

        if not validation_rows:
            raise CommandError(
                "empty fold validation set"
            )

        folds.append(
            {
                "fold": index + 1,
                "train": train_rows,
                "validation": (
                    validation_rows
                ),
                "validation_start": (
                    val_start
                ),
                "validation_end": (
                    val_end
                ),
            }
        )

    return folds


def quality(
    y,
    p,
):
    return (
        m16.probability_quality(
            y,
            p,
        )
    )


def wins(
    candidate,
    baseline,
):
    return (
        candidate[
            "logloss"
        ] < baseline[
            "logloss"
        ]
        and candidate[
            "brier"
        ] < baseline[
            "brier"
        ]
    )


def metric_text(
    name,
    item,
):
    auc = (
        "NA"
        if item[
            "roc_auc"
        ] is None
        else (
            f"{item['roc_auc']:.5f}"
        )
    )

    return (
        f"{name:<12} "
        f"N={item['n']:4d} "
        f"LL={item['logloss']:.5f} "
        f"BR={item['brier']:.5f} "
        f"AUC={auc}"
    )


def build_report(
    output,
):
    if tuple(
        RICH_FEATURE_NAMES
    ) != tuple(
        CANONICAL_RICH_FEATURE_NAMES
    ):
        raise CommandError(
            "service/canonical FP4A "
            "schema mismatch"
        )

    all_rows = (
        capture_m14_train()
    )

    over_rows = (
        select_over_rows(
            all_rows,
            line=LINE,
        )
    )

    rich_rows = attach_rich(
        over_rows
    )

    if len(
        rich_rows
    ) < 900:
        raise CommandError(
            "unexpectedly small "
            "rich development universe"
        )

    folds = build_folds(
        rich_rows
    )

    all_row_by_match = {}

    for row in all_rows:
        all_row_by_match.setdefault(
            int(
                row[
                    "match_id"
                ]
            ),
            [],
        ).append(
            row
        )

    oof = []

    fold_reports = []

    for fold in folds:
        train = fold[
            "train"
        ]

        validation = fold[
            "validation"
        ]

        train_ids = {
            int(
                row["match_id"]
            )
            for row in train
        }

        validation_ids = {
            int(
                row["match_id"]
            )
            for row in validation
        }

        if (
            train_ids
            & validation_ids
        ):
            raise CommandError(
                "fold match overlap"
            )

        if max(
            dt(
                row["kickoff"]
            )
            for row in train
        ) >= min(
            dt(
                row["kickoff"]
            )
            for row in validation
        ):
            raise CommandError(
                "fold temporal order violation"
            )

        m14_training = []

        for match_id in train_ids:
            m14_training.extend(
                all_row_by_match.get(
                    match_id,
                    [],
                )
            )

        if not m14_training:
            raise CommandError(
                "empty M14 fold training"
            )

        m14_model = (
            fit_m14_offset(
                m14_training,
                line=LINE,
            )
        )

        base_model = (
            fit_coherent_totals(
                train,
                line=LINE,
            )
        )

        compact_model = (
            fit_coherent_totals_compact(
                train,
                line=LINE,
            )
        )

        y = np.asarray(
            [
                int(
                    row["hit"]
                )
                for row in validation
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
                for row in validation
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
                for row in validation
            ],
            dtype=float,
        )

        p_m14 = (
            m14_model.predict_proba(
                validation
            )
        )

        p_base = (
            base_model.predict_over(
                validation
            )
        )

        p_compact = (
            compact_model.predict_over(
                validation
            )
        )

        p_under = (
            compact_model.predict_under(
                validation
            )
        )

        coherence = np.abs(
            p_compact
            + p_under
            - 1.0
        )

        if np.max(
            coherence
        ) > 1e-12:
            raise CommandError(
                "compact coherence failed"
            )

        metrics = {
            "MARKET": quality(
                y,
                p_market,
            ),
            "M2B": quality(
                y,
                p_m2b,
            ),
            "M14": quality(
                y,
                p_m14,
            ),
            "M16G_BASE": quality(
                y,
                p_base,
            ),
            "M16G_COMPACT": quality(
                y,
                p_compact,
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
            "quality": metrics,
            "compact_beats_market": wins(
                metrics[
                    "M16G_COMPACT"
                ],
                metrics[
                    "MARKET"
                ],
            ),
            "compact_beats_base": wins(
                metrics[
                    "M16G_COMPACT"
                ],
                metrics[
                    "M16G_BASE"
                ],
            ),
        }

        fold_reports.append(
            fold_report
        )

        for (
            row,
            target,
            market,
            m2b,
            m14p,
            base,
            compact,
        ) in zip(
            validation,
            y,
            p_market,
            p_m2b,
            p_m14,
            p_base,
            p_compact,
        ):
            oof.append(
                {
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
                    "kickoff": (
                        row[
                            "kickoff"
                        ]
                    ),
                    "hit": int(
                        target
                    ),
                    "market_probability": float(
                        market
                    ),
                    "m2b_probability": float(
                        m2b
                    ),
                    "m14_probability": float(
                        m14p
                    ),
                    "m16g_base_probability": float(
                        base
                    ),
                    "m16g_compact_probability": float(
                        compact
                    ),
                }
            )

    if len(
        {
            row[
                "match_id"
            ]
            for row in oof
        }
    ) != len(
        oof
    ):
        raise CommandError(
            "duplicate OOF match"
        )

    y = np.asarray(
        [
            row["hit"]
            for row in oof
        ],
        dtype=float,
    )

    aggregate = {
        "MARKET": quality(
            y,
            [
                row[
                    "market_probability"
                ]
                for row in oof
            ],
        ),
        "M2B": quality(
            y,
            [
                row[
                    "m2b_probability"
                ]
                for row in oof
            ],
        ),
        "M14": quality(
            y,
            [
                row[
                    "m14_probability"
                ]
                for row in oof
            ],
        ),
        "M16G_BASE": quality(
            y,
            [
                row[
                    "m16g_base_probability"
                ]
                for row in oof
            ],
        ),
        "M16G_COMPACT": quality(
            y,
            [
                row[
                    "m16g_compact_probability"
                ]
                for row in oof
            ],
        ),
    }

    compact = aggregate[
        "M16G_COMPACT"
    ]

    deltas = {
        name: (
            m16.metric_delta(
                compact,
                aggregate[name],
            )
        )
        for name in (
            "MARKET",
            "M14",
            "M16G_BASE",
        )
    }

    market_fold_wins = sum(
        int(
            fold[
                "compact_beats_market"
            ]
        )
        for fold in fold_reports
    )

    base_fold_wins = sum(
        int(
            fold[
                "compact_beats_base"
            ]
        )
        for fold in fold_reports
    )

    beats_market = wins(
        compact,
        aggregate[
            "MARKET"
        ],
    )

    beats_m14 = wins(
        compact,
        aggregate[
            "M14"
        ],
    )

    beats_base = wins(
        compact,
        aggregate[
            "M16G_BASE"
        ],
    )

    # Predeclared development gate.
    #
    # Passing this DOES NOT create a freeze.
    # It only makes Compact eligible to be
    # frozen for future prospective testing.
    development_pass = (
        beats_market
        and beats_m14
        and beats_base
        and market_fold_wins >= 3
        and base_fold_wins >= 3
    )

    report = {
        "experiment": (
            EXPERIMENT
        ),
        "warning": (
            "PRE-CUTOFF WALK-FORWARD "
            "DEVELOPMENT ONLY"
        ),
        "post_cutoff_scored": False,
        "prospective_freeze_created": False,
        "product_change": False,
        "line": LINE,
        "development_end_exclusive": (
            m14_runner.CUTOFF
            .isoformat()
        ),
        "fold_scheme": {
            "folds": FOLDS,
            "initial_train_fraction": (
                INITIAL_TRAIN_FRACTION
            ),
            "expanding": True,
            "split_unit": (
                "unique kickoff batch"
            ),
        },
        "features": {
            "base_count": 7,
            "compact_rich_count": len(
                COMPACT_RICH_FEATURES
            ),
            "total_count": len(
                M16G_COMPACT_FEATURES
            ),
            "compact_rich": list(
                COMPACT_RICH_FEATURES
            ),
            "l2": 1.0,
        },
        "counts": {
            "m14_pre_cutoff_rows": len(
                all_rows
            ),
            "over_matches": len(
                over_rows
            ),
            "rich_eligible_matches": len(
                rich_rows
            ),
            "oof_matches": len(
                oof
            ),
        },
        "folds": fold_reports,
        "aggregate": aggregate,
        "compact_delta": (
            deltas
        ),
        "market_fold_wins": (
            market_fold_wins
        ),
        "base_fold_wins": (
            base_fold_wins
        ),
        "beats_market": (
            beats_market
        ),
        "beats_m14": (
            beats_m14
        ),
        "beats_base": (
            beats_base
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

    write_jsonl_gz(
        output
        / "m16g_compact_oof.jsonl.gz",
        oof,
    )

    (
        output
        / "m16g_compact_walk_forward.json"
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
            "MAGICSCORE M16G COMPACT "
            "— PRE-CUTOFF WALK-FORWARD"
        ),
        "=" * 94,
        "",
        (
            "DEVELOPMENT ONLY — "
            "POST-2026-09-15 DATA NOT SCORED"
        ),
        "",
        "DATA",
        (
            "M14 pre-cutoff rows: "
            f"{report['counts']['m14_pre_cutoff_rows']}"
        ),
        (
            "OVER matches:         "
            f"{report['counts']['over_matches']}"
        ),
        (
            "Rich eligible:        "
            f"{report['counts']['rich_eligible_matches']}"
        ),
        (
            "OOF matches:          "
            f"{report['counts']['oof_matches']}"
        ),
        "",
        "ARCHITECTURE",
        (
            "Base features:        "
            f"{report['features']['base_count']}"
        ),
        (
            "Compact rich:         "
            f"{report['features']['compact_rich_count']}"
        ),
        (
            "Total features:       "
            f"{report['features']['total_count']}"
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
            "MARKET",
            "M2B",
            "M14",
            "M16G_BASE",
            "M16G_COMPACT",
        ):
            lines.append(
                metric_text(
                    name,
                    fold[
                        "quality"
                    ][name],
                )
            )

        lines.append(
            "  compact beats market: "
            + (
                "YES"
                if fold[
                    "compact_beats_market"
                ]
                else "NO"
            )
        )

        lines.append(
            "  compact beats base:   "
            + (
                "YES"
                if fold[
                    "compact_beats_base"
                ]
                else "NO"
            )
        )

    lines += [
        "",
        "AGGREGATE OOF",
    ]

    for name in (
        "MARKET",
        "M2B",
        "M14",
        "M16G_BASE",
        "M16G_COMPACT",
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
        "COMPACT DELTA",
        (
            "negative LL/BR = improvement"
        ),
    ]

    for name in (
        "MARKET",
        "M14",
        "M16G_BASE",
    ):
        item = report[
            "compact_delta"
        ][name]

        lines.append(
            f"vs {name:<10} "
            f"LL={item['logloss']:+.6f} "
            f"BR={item['brier']:+.6f} "
            f"AUC="
            + (
                "NA"
                if item[
                    "roc_auc"
                ] is None
                else (
                    f"{item['roc_auc']:+.6f}"
                )
            )
        )

    lines += [
        "",
        "STABILITY",
        (
            "Market fold wins: "
            f"{report['market_fold_wins']}/4"
        ),
        (
            "Base fold wins:   "
            f"{report['base_fold_wins']}/4"
        ),
        "",
        "DECISION",
        (
            "BEATS MARKET OOF: "
            + (
                "YES"
                if report[
                    "beats_market"
                ]
                else "NO"
            )
        ),
        (
            "BEATS M14 OOF:    "
            + (
                "YES"
                if report[
                    "beats_m14"
                ]
                else "NO"
            )
        ),
        (
            "BEATS BASE OOF:   "
            + (
                "YES"
                if report[
                    "beats_base"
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
                "NEXT: architecture may be "
                "frozen for a NEW future "
                "prospective shadow."
            ),
            (
                "Do not score the already "
                "observed post-cutoff period "
                "for model selection."
            ),
        ]
    else:
        lines += [
            (
                "NEXT: reject Compact v1 "
                "without parameter tuning "
                "against these folds."
            ),
        ]

    return "\n".join(
        lines
    )


class Command(BaseCommand):
    help = (
        "Run pre-cutoff M16G Compact "
        "walk-forward development arena."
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

        text = text_report(
            report
        )

        (
            Path(
                options[
                    "output_dir"
                ]
            )
            / "m16g_compact_walk_forward.txt"
        ).write_text(
            text + "\n",
            encoding="utf-8",
        )

        self.stdout.write(
            text
        )
