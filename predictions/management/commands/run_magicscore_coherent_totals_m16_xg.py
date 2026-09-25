"""M16X lagged-xG O/U2.5 development arena.

Uses the exact pre-2026-09-15 M14 development universe.

xG comes only from trustworthy completed historical matches with:

    historical kickoff < target kickoff

Target-match statistics are never exposed.

Eligibility:
    both teams require five complete prior xG matches.

Evaluation:
    four expanding temporal folds;
    MARKET / M2B / M14 / SAME-SUBSET M16G / M16X.

The already inspected post-2026-09-15 period is NOT scored.
"""

from __future__ import annotations

import gzip
import json
from datetime import datetime
from pathlib import Path

import numpy as np
from django.core.management.base import (
    BaseCommand,
    CommandError,
)

from football.models import (
    Match,
    MatchStatistics,
)

from football.research.historical_markets.hist2 import (
    DB_STAT_FIELDS,
    build_football_features,
    build_history,
)

from predictions.management.commands import (
    run_magicscore_coherent_totals_m16 as m16,
)

from predictions.management.commands import (
    run_magicscore_totals_m14 as m14_runner,
)

from predictions.management.commands.run_magicscore_coherent_totals_m16_compact import (
    build_folds,
    capture_m14_train,
)

from predictions.services.model_arena.coherent_totals_m16 import (
    fit_coherent_totals,
    select_over_rows,
)

from predictions.services.model_arena.coherent_totals_m16_xg import (
    EXPERIMENT,
    MIN_XG_HISTORY,
    M16X_FEATURES,
    XG_FEATURES,
    fit_coherent_totals_xg,
)

from predictions.services.model_arena.totals_m14 import (
    fit_offset as fit_m14_offset,
)


LINE = 2.5
PROVIDER = "api_football"

DEFAULT_OUTPUT = Path(
    "artifacts/model_arena/"
    "coherent_totals_m16_xg_dev_v1"
)


def dt(
    value,
):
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
            "naive datetime"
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

                stream.write(
                    payload.encode(
                        "utf-8"
                    )
                )


def build_xg_history():
    """Reuse HIST2 verified-history contract."""

    identity_fields = (
        "match_id",
        "match__status",
        "match__start_timestamp",
        "match__season_id",
        "match__tournament_id",
        "match__home_team_id",
        "match__away_team_id",
        "match__home_score",
        "match__away_score",
        "match__raw_data__api_football__fixture",
        "match__raw_data__api_football__goals",
        "match__raw_data__api_football__score",
    )

    fields = (
        identity_fields
        + DB_STAT_FIELDS
    )

    rows = list(
        MatchStatistics.objects
        .filter(
            provider=PROVIDER,
            home_xg__isnull=False,
            away_xg__isnull=False,
            match__start_timestamp__lt=(
                m14_runner.CUTOFF
            ),
        )
        .values(
            *fields
        )
        .order_by(
            "match__start_timestamp",
            "match_id",
        )
    )

    ids = [
        int(
            row["match_id"]
        )
        for row in rows
    ]

    if len(ids) != len(
        set(ids)
    ):
        raise CommandError(
            "duplicate API-Football xG "
            "match rows"
        )

    stats = {
        int(
            row["match_id"]
        ): {
            name: row.get(name)
            for name in (
                DB_STAT_FIELDS
            )
        }
        for row in rows
    }

    records, history = (
        build_history(
            rows,
            stats,
        )
    )

    return (
        rows,
        records,
        history,
    )


def target_metadata(
    ids,
):
    result = {}

    for row in (
        Match.objects
        .filter(
            id__in=ids
        )
        .values(
            "id",
            "start_timestamp",
            "season_id",
            "home_team_id",
            "away_team_id",
        )
    ):
        result[
            int(
                row["id"]
            )
        ] = {
            "match_id": int(
                row["id"]
            ),
            "kickoff": row[
                "start_timestamp"
            ],
            "season_id": row[
                "season_id"
            ],
            "home_team_id": row[
                "home_team_id"
            ],
            "away_team_id": row[
                "away_team_id"
            ],
        }

    return result


def recency_log1p(
    target_kickoff,
    latest_kickoff,
):
    if not latest_kickoff:
        raise CommandError(
            "missing latest xG kickoff"
        )

    latest = dt(
        latest_kickoff
    )

    seconds = (
        target_kickoff
        - latest
    ).total_seconds()

    if seconds <= 0:
        raise CommandError(
            "unsafe xG feature time"
        )

    days = (
        seconds
        / 86400.0
    )

    return float(
        np.log1p(
            days
        )
    )


def attach_xg(
    rows,
    *,
    targets,
    history,
):
    result = []

    exclusions = {
        "missing_target": 0,
        "insufficient_history": 0,
        "incomplete_xg": 0,
    }

    for source in rows:
        match_id = int(
            source[
                "match_id"
            ]
        )

        target = targets.get(
            match_id
        )

        if target is None:
            exclusions[
                "missing_target"
            ] += 1
            continue

        features = (
            build_football_features(
                target,
                history,
            )
        )

        home3 = features[
            "home"
        ][
            "last_3"
        ]

        home5 = features[
            "home"
        ][
            "last_5"
        ]

        away3 = features[
            "away"
        ][
            "last_3"
        ]

        away5 = features[
            "away"
        ][
            "last_5"
        ]

        if (
            home5["matches"]
            < MIN_XG_HISTORY
            or away5["matches"]
            < MIN_XG_HISTORY
        ):
            exclusions[
                "insufficient_history"
            ] += 1
            continue

        required = (
            (
                home3,
                3,
            ),
            (
                away3,
                3,
            ),
            (
                home5,
                5,
            ),
            (
                away5,
                5,
            ),
        )

        complete = all(
            window[
                "xg_for_available"
            ] == expected
            and window[
                "xg_against_available"
            ] == expected
            for (
                window,
                expected,
            ) in required
        )

        if not complete:
            exclusions[
                "incomplete_xg"
            ] += 1
            continue

        row = dict(
            source
        )

        row.update(
            {
                "xg_home_for3": float(
                    home3[
                        "xg_for_avg"
                    ]
                ),
                "xg_home_against3": float(
                    home3[
                        "xg_against_avg"
                    ]
                ),
                "xg_home_for5": float(
                    home5[
                        "xg_for_avg"
                    ]
                ),
                "xg_home_against5": float(
                    home5[
                        "xg_against_avg"
                    ]
                ),

                "xg_away_for3": float(
                    away3[
                        "xg_for_avg"
                    ]
                ),
                "xg_away_against3": float(
                    away3[
                        "xg_against_avg"
                    ]
                ),
                "xg_away_for5": float(
                    away5[
                        "xg_for_avg"
                    ]
                ),
                "xg_away_against5": float(
                    away5[
                        "xg_against_avg"
                    ]
                ),

                "xg_home_recency_log1p": (
                    recency_log1p(
                        target[
                            "kickoff"
                        ],
                        home5[
                            "latest_kickoff"
                        ],
                    )
                ),

                "xg_away_recency_log1p": (
                    recency_log1p(
                        target[
                            "kickoff"
                        ],
                        away5[
                            "latest_kickoff"
                        ],
                    )
                ),
            }
        )

        # Hard final feature contract.
        if not all(
            np.isfinite(
                float(
                    row[name]
                )
            )
            for name in (
                XG_FEATURES
            )
        ):
            raise CommandError(
                "nonfinite M16X feature"
            )

        result.append(
            row
        )

    return (
        result,
        exclusions,
    )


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
    all_rows = (
        capture_m14_train()
    )

    over_rows = (
        select_over_rows(
            all_rows,
            line=LINE,
        )
    )

    ids = {
        int(
            row["match_id"]
        )
        for row in over_rows
    }

    targets = target_metadata(
        ids
    )

    if len(targets) != len(
        ids
    ):
        raise CommandError(
            "missing M16X target metadata"
        )

    (
        raw_xg_rows,
        trusted_records,
        history,
    ) = build_xg_history()

    xg_rows, exclusions = (
        attach_xg(
            over_rows,
            targets=targets,
            history=history,
        )
    )

    if len(
        xg_rows
    ) < 500:
        raise CommandError(
            "M16X eligible universe "
            "below 500"
        )

    folds = build_folds(
        xg_rows
    )

    all_rows_by_match = {}

    for row in all_rows:
        all_rows_by_match.setdefault(
            int(
                row[
                    "match_id"
                ]
            ),
            [],
        ).append(
            row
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
                row[
                    "kickoff"
                ]
            )
            for row in train
        ) >= min(
            dt(
                row[
                    "kickoff"
                ]
            )
            for row in validation
        ):
            raise CommandError(
                "fold temporal violation"
            )

        m14_train = []

        for match_id in (
            train_ids
        ):
            m14_train.extend(
                all_rows_by_match.get(
                    match_id,
                    [],
                )
            )

        m14_model = (
            fit_m14_offset(
                m14_train,
                line=LINE,
            )
        )

        base_model = (
            fit_coherent_totals(
                train,
                line=LINE,
            )
        )

        xg_model = (
            fit_coherent_totals_xg(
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

        p_xg = (
            xg_model.predict_over(
                validation
            )
        )

        p_xg_under = (
            xg_model.predict_under(
                validation
            )
        )

        coherence = np.abs(
            p_xg
            + p_xg_under
            - 1.0
        )

        if float(
            np.max(
                coherence
            )
        ) > 1e-12:
            raise CommandError(
                "M16X coherence failure"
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
            "M16X": quality(
                y,
                p_xg,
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
            "xg_beats_market": wins(
                metrics["M16X"],
                metrics["MARKET"],
            ),
            "xg_beats_base": wins(
                metrics["M16X"],
                metrics["M16G_BASE"],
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
            xgp,
        ) in zip(
            validation,
            y,
            p_market,
            p_m2b,
            p_m14,
            p_base,
            p_xg,
        ):
            oof.append(
                {
                    "fold": fold[
                        "fold"
                    ],
                    "match_id": int(
                        row[
                            "match_id"
                        ]
                    ),
                    "kickoff": row[
                        "kickoff"
                    ],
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
                    "m16x_probability": float(
                        xgp
                    ),
                }
            )

    if len(
        {
            row["match_id"]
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
        "M16X": quality(
            y,
            [
                row[
                    "m16x_probability"
                ]
                for row in oof
            ],
        ),
    }

    delta = {
        name: (
            m16.metric_delta(
                aggregate[
                    "M16X"
                ],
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
                "xg_beats_market"
            ]
        )
        for fold in fold_reports
    )

    base_fold_wins = sum(
        int(
            fold[
                "xg_beats_base"
            ]
        )
        for fold in fold_reports
    )

    beats_market = wins(
        aggregate["M16X"],
        aggregate["MARKET"],
    )

    beats_base = wins(
        aggregate["M16X"],
        aggregate["M16G_BASE"],
    )

    beats_m14 = wins(
        aggregate["M16X"],
        aggregate["M14"],
    )

    # PREDECLARED GATE:
    # market + same-subset M16G +
    # at least 3/4 fold wins versus both.
    #
    # M14 is reported but is not added
    # retroactively to the primary gate.
    development_pass = (
        beats_market
        and beats_base
        and market_fold_wins >= 3
        and base_fold_wins >= 3
    )

    report = {
        "experiment": EXPERIMENT,
        "warning": (
            "PRE-CUTOFF WALK-FORWARD "
            "DEVELOPMENT ONLY"
        ),
        "post_cutoff_scored": False,
        "prospective_freeze_created": False,
        "product_change": False,

        "line": LINE,
        "provider": PROVIDER,
        "minimum_xg_history": (
            MIN_XG_HISTORY
        ),

        "development_end_exclusive": (
            m14_runner.CUTOFF
            .isoformat()
        ),

        "features": {
            "base_count": 7,
            "xg_count": len(
                XG_FEATURES
            ),
            "total_count": len(
                M16X_FEATURES
            ),
            "xg_features": list(
                XG_FEATURES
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
            "normalized_xg_rows": len(
                raw_xg_rows
            ),
            "trusted_xg_history_matches": len(
                trusted_records
            ),
            "xg_eligible_matches": len(
                xg_rows
            ),
            "oof_matches": len(
                oof
            ),
        },

        "xg_exclusions": exclusions,

        "folds": fold_reports,
        "aggregate": aggregate,
        "xg_delta": delta,

        "market_fold_wins": (
            market_fold_wins
        ),
        "base_fold_wins": (
            base_fold_wins
        ),

        "beats_market": beats_market,
        "beats_base": beats_base,
        "beats_m14": beats_m14,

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
        / "m16x_oof.jsonl.gz",
        oof,
    )

    (
        output
        / "m16x_walk_forward.json"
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
            "MAGICSCORE M16X — "
            "LAGGED xG PRE-CUTOFF WALK-FORWARD"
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
            "M14 pre-cutoff rows:      "
            f"{report['counts']['m14_pre_cutoff_rows']}"
        ),
        (
            "OVER matches:             "
            f"{report['counts']['over_matches']}"
        ),
        (
            "Normalized xG rows:       "
            f"{report['counts']['normalized_xg_rows']}"
        ),
        (
            "Trusted xG history:       "
            f"{report['counts']['trusted_xg_history_matches']}"
        ),
        (
            "xG eligible matches:      "
            f"{report['counts']['xg_eligible_matches']}"
        ),
        (
            "OOF matches:              "
            f"{report['counts']['oof_matches']}"
        ),
        "",
        "XG EXCLUSIONS",
    ]

    for name, value in sorted(
        report[
            "xg_exclusions"
        ].items()
    ):
        lines.append(
            f"{name:<24} {value}"
        )

    lines += [
        "",
        "ARCHITECTURE",
        (
            "Base features:            "
            f"{report['features']['base_count']}"
        ),
        (
            "xG features:              "
            f"{report['features']['xg_count']}"
        ),
        (
            "Total features:           "
            f"{report['features']['total_count']}"
        ),
        (
            "Minimum prior xG/team:    "
            f"{report['minimum_xg_history']}"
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
                f"→ "
                f"{fold['validation_end']}"
            ),
        ]

        for name in (
            "MARKET",
            "M2B",
            "M14",
            "M16G_BASE",
            "M16X",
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
            "  M16X beats market: "
            + (
                "YES"
                if fold[
                    "xg_beats_market"
                ]
                else "NO"
            )
        )

        lines.append(
            "  M16X beats base:   "
            + (
                "YES"
                if fold[
                    "xg_beats_base"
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
        "M16X",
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
        "M16X DELTA",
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
            "xg_delta"
        ][name]

        auc = item[
            "roc_auc"
        ]

        lines.append(
            f"vs {name:<10} "
            f"LL={item['logloss']:+.6f} "
            f"BR={item['brier']:+.6f} "
            f"AUC="
            + (
                "NA"
                if auc is None
                else f"{auc:+.6f}"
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
                "NEXT: freeze M16X architecture "
                "for a NEW prospective shadow."
            ),
            (
                "Do not use the already inspected "
                "post-2026-09-15 period for "
                "model selection."
            ),
        ]

    else:
        lines += [
            (
                "NEXT: reject M16X v1 "
                "without tuning against "
                "these folds."
            ),
        ]

    return "\n".join(
        lines
    )


class Command(BaseCommand):
    help = (
        "Run M16X lagged-xG pre-cutoff "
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
            / "m16x_walk_forward.txt"
        ).write_text(
            text + "\n",
            encoding="utf-8",
        )

        self.stdout.write(
            text
        )
