"""Retrospective Candidate Outcome v2 replay.

EXPLORATORY ONLY.

This command does NOT modify prospective Candidate Outcome v2 ledgers.

It replays already-finished matches chronologically using frozen
M2b/M3b/M4/M5/M6 models and real pre-match API-Football odds.

Snapshot modes:
    CLOSE - latest valid observation before kickoff
    T1H   - latest observation known >=1h before kickoff
    T6H   - latest observation known >=6h before kickoff
    T24H  - latest observation known >=24h before kickoff

Same-kickoff safety:
    features/predictions for an entire kickoff batch are built before
    any result/statistics from that batch updates model state.
"""

import gzip
import json
import math
from collections import Counter, defaultdict
from datetime import timedelta
from pathlib import Path

import numpy as np

from django.core.management.base import (
    BaseCommand,
    CommandError,
)

from django.db.models import F
from django.utils import timezone

from predictions.models import (
    ApiFootballOddsSnapshot,
)

from predictions.services.model_arena.candidate_outcomes import (
    candidate_band,
)

from predictions.services.model_arena.candidate_outcomes_v2 import (
    load_five_models,
    load_freeze,
)

from predictions.services.model_arena.models.context_features import (
    ContextFeatureState,
)

from predictions.services.model_arena.models.direct_hgb_context import (
    predict_probabilities as predict_m3b,
)

from predictions.services.model_arena.models.direct_hgb_rich_stats import (
    predict_probabilities as predict_m5,
)

from predictions.services.model_arena.models.poisson_context import (
    lambdas_to_probabilities,
    predict_lambdas,
)

from predictions.services.model_arena.models.poisson_rich_stats import (
    predict_lambdas as predict_m6_lambdas,
)

from predictions.services.model_arena.models.two_stage import (
    predict_probabilities as predict_m4,
)

from predictions.services.model_arena.models.rich_stats_context import (
    RichStatsFeatureState,
    load_complete_fp4a_stats,
)

from predictions.services.model_arena.post_holdout import (
    build_post_holdout_targets,
)

from predictions.services.model_arena.prospective_v2 import (
    market_from_snapshot,
)

from predictions.services.model_arena.replay import (
    iter_kickoff_batches,
)


MODES = {
    "CLOSE": 0,
    "T1H": 1,
    "T6H": 6,
    "T24H": 24,
}

OUTCOME_KEYS = (
    "H",
    "D",
    "A",
)


ODDS_BUCKETS = (
    (1.40, 1.60, "1.40-1.59"),
    (1.60, 1.80, "1.60-1.79"),
    (1.80, 2.00, "1.80-1.99"),
    (2.00, 2.25, "2.00-2.24"),
    (2.25, 2.50, "2.25-2.49"),
    (2.50, 2.75, "2.50-2.74"),
    (2.75, 3.01, "2.75-3.00"),
)


EDGE_BUCKETS = (
    (-999.0, -0.10, "<-0.10"),
    (-0.10, -0.05, "-0.10..-0.05"),
    (-0.05, 0.00, "-0.05..0.00"),
    (0.00, 0.05, "0.00..0.05"),
    (0.05, 0.10, "0.05..0.10"),
    (0.10, 999.0, ">=0.10"),
)


def odds_bucket(odds):
    for low, high, name in ODDS_BUCKETS:
        if low <= odds < high:
            return name

    return "OTHER"


def edge_bucket(edge):
    for low, high, name in EDGE_BUCKETS:
        if low <= edge < high:
            return name

    return "OTHER"


def portfolio_summary(rows):
    n = len(rows)

    if not n:
        return {
            "n": 0,
            "hit_rate": None,
            "avg_odds": None,
            "profit_units": 0.0,
            "roi": None,
        }

    hits = sum(
        bool(row["hit"])
        for row in rows
    )

    profit = sum(
        float(
            row["profit_units"]
        )
        for row in rows
    )

    return {
        "n": n,

        "hit_rate": (
            hits / n
        ),

        "avg_odds": (
            sum(
                float(row["odds"])
                for row in rows
            )
            / n
        ),

        "profit_units": (
            profit
        ),

        "roi": (
            profit / n
        ),
    }


def grouped_summary(
    rows,
    key,
):
    groups = defaultdict(list)

    for row in rows:
        groups[
            row[key]
        ].append(
            row
        )

    return {
        str(name): portfolio_summary(
            values
        )
        for name, values
        in sorted(
            groups.items(),
            key=lambda item: str(
                item[0]
            ),
        )
    }


class Command(BaseCommand):
    help = (
        "Retrospective leakage-safe Candidate "
        "Outcome v2 backtest."
    )

    def add_arguments(
        self,
        parser,
    ):
        parser.add_argument(
            "--candidate-root",
            default=(
                "artifacts/model_arena/"
                "candidate_outcome_v2"
            ),
        )

        parser.add_argument(
            "--frozen-v1-root",
            default=(
                "artifacts/model_arena/v1"
            ),
        )

        parser.add_argument(
            "--output-root",
            default=(
                "artifacts/model_arena/"
                "candidate_outcome_v2_backtest"
            ),
        )

    def handle(
        self,
        *args,
        **options,
    ):
        candidate_root = (
            Path(
                options[
                    "candidate_root"
                ]
            )
            .expanduser()
            .resolve()
        )

        frozen_root = (
            Path(
                options[
                    "frozen_v1_root"
                ]
            )
            .expanduser()
            .resolve()
        )

        output_root = (
            Path(
                options[
                    "output_root"
                ]
            )
            .expanduser()
            .resolve()
        )

        output_root.mkdir(
            parents=True,
            exist_ok=True,
        )

        rows_path = (
            output_root
            / "candidate_outcome_v2_backtest.jsonl.gz"
        )

        json_path = (
            output_root
            / "candidate_outcome_v2_backtest.json"
        )

        text_path = (
            output_root
            / "candidate_outcome_v2_backtest.txt"
        )

        for path in (
            rows_path,
            json_path,
            text_path,
        ):
            if path.exists():
                raise CommandError(
                    "Refusing to overwrite: "
                    + str(path)
                )

        now = timezone.now()

        freeze, freeze_hash = (
            load_freeze(
                candidate_root
            )
        )

        (
            m2,
            m3,
            m4,
            m5,
            m6,
        ) = load_five_models(
            freeze,
            frozen_root,
        )

        # --------------------------------------------------
        # Historical pre-match odds.
        # --------------------------------------------------

        self.stdout.write(
            "Loading finished pre-match odds..."
        )

        anomaly_count = (
            ApiFootballOddsSnapshot.objects
            .filter(
                snapshot_label="T24",
                available=True,
                match__status="finished",
                kickoff__gt=now,
            )
            .values(
                "match_id"
            )
            .distinct()
            .count()
        )

        qs = (
            ApiFootballOddsSnapshot.objects
            .filter(
                snapshot_label="T24",
                available=True,

                match__status="finished",

                match__home_score__isnull=False,
                match__away_score__isnull=False,

                # Critical guard against rows whose
                # status says finished but kickoff is
                # still in the future.
                kickoff__lt=now,

                captured_at__lt=F(
                    "kickoff"
                ),

                source_updated_at__lt=F(
                    "kickoff"
                ),
            )
            .select_related(
                "match"
            )
            .order_by(
                "match_id",
                "-captured_at",
            )
        )

        mode_snapshots = {
            mode: {}
            for mode in MODES
        }

        valid_snapshot_count = 0
        valid_market_snapshot_count = 0

        for snapshot in qs.iterator(
            chunk_size=2000
        ):
            valid_snapshot_count += 1

            market = market_from_snapshot(
                snapshot
            )

            if market is None:
                continue

            valid_market_snapshot_count += 1

            kickoff = (
                snapshot.kickoff
            )

            for mode, hours in (
                MODES.items()
            ):
                cutoff = (
                    kickoff
                    - timedelta(
                        hours=hours
                    )
                )

                # At decision time both the stored snapshot
                # and provider source update must already
                # have existed.
                if (
                    snapshot.captured_at
                    > cutoff
                ):
                    continue

                if (
                    snapshot.source_updated_at
                    > cutoff
                ):
                    continue

                # queryset is newest-first within match_id,
                # so first qualifying snapshot wins.
                mode_snapshots[
                    mode
                ].setdefault(
                    snapshot.match_id,
                    snapshot,
                )

        selected_match_ids = set()

        for mapping in (
            mode_snapshots.values()
        ):
            selected_match_ids.update(
                mapping.keys()
            )

        self.stdout.write(
            f"Finished-but-future anomalies excluded: "
            f"{anomaly_count}"
        )

        self.stdout.write(
            f"Valid snapshot rows: "
            f"{valid_snapshot_count}"
        )

        self.stdout.write(
            f"Valid 1X2 snapshot rows: "
            f"{valid_market_snapshot_count}"
        )

        for mode in MODES:
            self.stdout.write(
                f"{mode:5s} matches: "
                f"{len(mode_snapshots[mode])}"
            )

        self.stdout.write(
            "Loading chronological football history..."
        )

        targets = (
            build_post_holdout_targets(
                now
            )
        )

        self.stdout.write(
            f"Finished history targets: "
            f"{len(targets)}"
        )

        stats_by_match = (
            load_complete_fp4a_stats(
                end=now
            )
        )

        self.stdout.write(
            f"Complete FP4A source matches: "
            f"{len(stats_by_match)}"
        )

        # --------------------------------------------------
        # FAST REPLAY
        #
        # RichStatsFeatureState already inherits the entire FP3
        # state. Therefore maintaining a second ContextFeatureState
        # would duplicate almost all historical work.
        #
        # We replay history ONCE, collect feature rows only for the
        # matches that have odds, and run sklearn models in batches.
        # --------------------------------------------------

        rich_state = (
            RichStatsFeatureState(
                stats_by_match
            )
        )

        feature_rows = {}

        self.stdout.write(
            "Replaying history leakage-safe "
            "(feature extraction only)..."
        )

        for _, batch in (
            iter_kickoff_batches(
                targets
            )
        ):
            # --------------------------------------------------
            # READ phase.
            #
            # Every feature row at this kickoff is created before
            # any result from the same kickoff updates state.
            # --------------------------------------------------

            for target in batch:

                if (
                    target.match_id
                    not in selected_match_ids
                ):
                    continue

                # Explicitly call the FP3 implementation against
                # RichStatsFeatureState. This gives exactly the
                # 48 FP3 features without invoking the overridden
                # 100-feature RichStatsFeatureState.build().
                fp3_features = (
                    ContextFeatureState.build(
                        rich_state,
                        target,
                    )
                )

                rich_features = None

                if rich_state.is_eligible(
                    target
                ):
                    rich_features = (
                        rich_state.build(
                            target
                        )
                    )

                feature_rows[
                    target.match_id
                ] = (
                    target,
                    fp3_features,
                    rich_features,
                )

            # --------------------------------------------------
            # UPDATE phase.
            #
            # RichStatsFeatureState.update() also updates all FP3
            # state because it inherits ContextFeatureState.
            # --------------------------------------------------

            for target in batch:
                rich_state.update(
                    target
                )

        missing_matches = (
            selected_match_ids
            - set(
                feature_rows
            )
        )

        self.stdout.write(
            f"Feature rows built: "
            f"{len(feature_rows)}"
        )

        self.stdout.write(
            f"Odds matches missing from target replay: "
            f"{len(missing_matches)}"
        )

        selected_ids = list(
            feature_rows
        )

        if not selected_ids:
            raise CommandError(
                "No historical feature rows built"
            )

        # --------------------------------------------------
        # Batch FP3 predictions.
        # --------------------------------------------------

        self.stdout.write(
            "Batch predicting M2b/M3b/M4..."
        )

        fp3_x = np.asarray(
            [
                feature_rows[
                    match_id
                ][1]
                for match_id
                in selected_ids
            ],
            dtype=float,
        )

        lambda_home_2, lambda_away_2 = (
            predict_lambdas(
                m2,
                fp3_x,
            )
        )

        p2_matrix = (
            lambdas_to_probabilities(
                lambda_home_2,
                lambda_away_2,
            )
        )

        p3_matrix = (
            predict_m3b(
                m3,
                fp3_x,
            )
        )

        p4_matrix = (
            predict_m4(
                m4,
                fp3_x,
            )
        )

        # --------------------------------------------------
        # Batch FP4A predictions only for eligible targets.
        # --------------------------------------------------

        rich_positions = [
            index
            for index, match_id
            in enumerate(
                selected_ids
            )
            if (
                feature_rows[
                    match_id
                ][2]
                is not None
            )
        ]

        self.stdout.write(
            f"Rich eligible replay matches: "
            f"{len(rich_positions)}"
        )

        p5_by_match = {}
        p6_by_match = {}

        if rich_positions:

            self.stdout.write(
                "Batch predicting M5/M6..."
            )

            rich_x = np.asarray(
                [
                    feature_rows[
                        selected_ids[
                            index
                        ]
                    ][2]
                    for index
                    in rich_positions
                ],
                dtype=float,
            )

            p5_matrix = (
                predict_m5(
                    m5,
                    rich_x,
                )
            )

            (
                lambda_home_6,
                lambda_away_6,
            ) = predict_m6_lambdas(
                m6,
                rich_x,
            )

            p6_matrix = (
                lambdas_to_probabilities(
                    lambda_home_6,
                    lambda_away_6,
                )
            )

            for (
                rich_index,
                selected_index,
            ) in enumerate(
                rich_positions
            ):

                match_id = (
                    selected_ids[
                        selected_index
                    ]
                )

                p5_by_match[
                    match_id
                ] = np.asarray(
                    p5_matrix[
                        rich_index
                    ],
                    dtype=float,
                )

                p6_by_match[
                    match_id
                ] = np.asarray(
                    p6_matrix[
                        rich_index
                    ],
                    dtype=float,
                )

        # --------------------------------------------------
        # Assemble the same probability structure previously
        # returned by predict_five().
        # --------------------------------------------------

        predictions = {}

        for index, match_id in enumerate(
            selected_ids
        ):

            target = (
                feature_rows[
                    match_id
                ][0]
            )

            p2 = np.asarray(
                p2_matrix[
                    index
                ],
                dtype=float,
            )

            p3 = np.asarray(
                p3_matrix[
                    index
                ],
                dtype=float,
            )

            p4 = np.asarray(
                p4_matrix[
                    index
                ],
                dtype=float,
            )

            p5 = p5_by_match.get(
                match_id
            )

            p6 = p6_by_match.get(
                match_id
            )

            fp3_avg = (
                p2
                + p3
                + p4
            ) / 3.0

            rich_avg = None
            all5_avg = None

            if (
                p5 is not None
                and p6 is not None
            ):
                rich_avg = (
                    p5
                    + p6
                ) / 2.0

                all5_avg = (
                    p2
                    + p3
                    + p4
                    + p5
                    + p6
                ) / 5.0

            predictions[
                match_id
            ] = (
                target,
                {
                    "M2b": p2,
                    "M3b": p3,
                    "M4": p4,
                    "M5": p5,
                    "M6": p6,
                    "FP3_AVG": (
                        fp3_avg
                    ),
                    "RICH_AVG": (
                        rich_avg
                    ),
                    "ALL5_AVG": (
                        all5_avg
                    ),
                },
            )

        self.stdout.write(
            f"Batch predictions ready: "
            f"{len(predictions)}"
        )

        # --------------------------------------------------
        # Build candidate outcome rows.
        # --------------------------------------------------

        all_rows = []

        for mode in MODES:

            for (
                match_id,
                snapshot,
            ) in mode_snapshots[
                mode
            ].items():

                replay = predictions.get(
                    match_id
                )

                if replay is None:
                    continue

                target, probs = replay

                market = (
                    market_from_snapshot(
                        snapshot
                    )
                )

                if market is None:
                    continue

                p2 = probs["M2b"]
                p3 = probs["M3b"]
                p4 = probs["M4"]
                p5 = probs["M5"]
                p6 = probs["M6"]

                fp3_avg = probs[
                    "FP3_AVG"
                ]

                rich_avg = probs[
                    "RICH_AVG"
                ]

                all5_avg = probs[
                    "ALL5_AVG"
                ]

                actual = int(
                    target.outcome
                )

                available = {
                    "M2b": p2,
                    "M3b": p3,
                    "M4": p4,
                }

                if (
                    p5 is not None
                    and p6 is not None
                ):
                    available[
                        "M5"
                    ] = p5

                    available[
                        "M6"
                    ] = p6

                lead_hours = (
                    (
                        snapshot.kickoff
                        - snapshot.captured_at
                    ).total_seconds()
                    / 3600.0
                )

                for outcome in (
                    0,
                    1,
                    2,
                ):
                    odds = float(
                        market[
                            "odds"
                        ][
                            outcome
                        ]
                    )

                    band = candidate_band(
                        odds
                    )

                    if band is None:
                        continue

                    market_p = float(
                        market[
                            "market_p"
                        ][
                            outcome
                        ]
                    )

                    model_values = np.asarray(
                        [
                            float(
                                p[
                                    outcome
                                ]
                            )
                            for p
                            in available.values()
                        ],
                        dtype=float,
                    )

                    vote_count = sum(
                        int(
                            np.argmax(p)
                        )
                        == outcome
                        for p
                        in available.values()
                    )

                    market_rank_order = list(
                        np.argsort(
                            -np.asarray(
                                market[
                                    "market_p"
                                ],
                                dtype=float,
                            )
                        )
                    )

                    market_rank = (
                        market_rank_order
                        .index(
                            outcome
                        )
                        + 1
                    )

                    hit = (
                        actual
                        == outcome
                    )

                    profit = (
                        odds - 1.0
                        if hit
                        else -1.0
                    )

                    row = {
                        "mode": mode,

                        "match_id": (
                            match_id
                        ),

                        "kickoff": (
                            target.kickoff
                            .isoformat()
                        ),

                        "snapshot_id": (
                            snapshot.id
                        ),

                        "snapshot_captured_at": (
                            snapshot.captured_at
                            .isoformat()
                        ),

                        "hours_to_kickoff": (
                            lead_hours
                        ),

                        "outcome": outcome,

                        "outcome_key": (
                            OUTCOME_KEYS[
                                outcome
                            ]
                        ),

                        "actual_outcome": (
                            actual
                        ),

                        "hit": hit,

                        "odds": odds,

                        "odds_band": (
                            band
                        ),

                        "odds_bucket": (
                            odds_bucket(
                                odds
                            )
                        ),

                        "market_probability": (
                            market_p
                        ),

                        "market_rank": (
                            market_rank
                        ),

                        "is_market_favorite": (
                            market_rank
                            == 1
                        ),

                        "m2b_probability": float(
                            p2[
                                outcome
                            ]
                        ),

                        "m3b_probability": float(
                            p3[
                                outcome
                            ]
                        ),

                        "m4_probability": float(
                            p4[
                                outcome
                            ]
                        ),

                        "m5_probability": (
                            float(
                                p5[
                                    outcome
                                ]
                            )
                            if p5 is not None
                            else None
                        ),

                        "m6_probability": (
                            float(
                                p6[
                                    outcome
                                ]
                            )
                            if p6 is not None
                            else None
                        ),

                        "fp3_avg_probability": (
                            float(
                                fp3_avg[
                                    outcome
                                ]
                            )
                        ),

                        "rich_avg_probability": (
                            float(
                                rich_avg[
                                    outcome
                                ]
                            )
                            if rich_avg is not None
                            else None
                        ),

                        "all5_avg_probability": (
                            float(
                                all5_avg[
                                    outcome
                                ]
                            )
                            if all5_avg is not None
                            else None
                        ),

                        "rich_available": (
                            rich_avg
                            is not None
                        ),

                        "available_model_count": (
                            len(
                                available
                            )
                        ),

                        "vote_count": int(
                            vote_count
                        ),

                        "model_probability_mean": (
                            float(
                                np.mean(
                                    model_values
                                )
                            )
                        ),

                        "model_probability_std": (
                            float(
                                np.std(
                                    model_values
                                )
                            )
                        ),

                        "fp3_market_edge": (
                            float(
                                fp3_avg[
                                    outcome
                                ]
                                - market_p
                            )
                        ),

                        "rich_market_edge": (
                            float(
                                rich_avg[
                                    outcome
                                ]
                                - market_p
                            )
                            if rich_avg is not None
                            else None
                        ),

                        "all5_market_edge": (
                            float(
                                all5_avg[
                                    outcome
                                ]
                                - market_p
                            )
                            if all5_avg is not None
                            else None
                        ),

                        "profit_units": (
                            float(
                                profit
                            )
                        ),
                    }

                    row[
                        "fp3_edge_bucket"
                    ] = edge_bucket(
                        row[
                            "fp3_market_edge"
                        ]
                    )

                    row[
                        "rich_edge_bucket"
                    ] = (
                        edge_bucket(
                            row[
                                "rich_market_edge"
                            ]
                        )
                        if row[
                            "rich_market_edge"
                        ] is not None
                        else "NO_RICH"
                    )

                    all_rows.append(
                        row
                    )

        # --------------------------------------------------
        # Save raw rows.
        # --------------------------------------------------

        with gzip.open(
            rows_path,
            "wt",
            encoding="utf-8",
        ) as stream:

            for row in all_rows:
                stream.write(
                    json.dumps(
                        row,
                        sort_keys=True,
                    )
                    + "\n"
                )

        # --------------------------------------------------
        # Summary.
        # --------------------------------------------------

        report = {
            "generated_at": (
                now.isoformat()
            ),

            "warning": (
                "Exploratory retrospective replay. "
                "Not prospective validation."
            ),

            "freeze_sha256": (
                freeze_hash
            ),

            "finished_but_future_anomalies_excluded": (
                anomaly_count
            ),

            "valid_snapshot_rows": (
                valid_snapshot_count
            ),

            "valid_market_snapshot_rows": (
                valid_market_snapshot_count
            ),

            "missing_replay_matches": (
                len(
                    missing_matches
                )
            ),

            "modes": {},
        }

        for mode in MODES:

            rows = [
                row
                for row in all_rows
                if row[
                    "mode"
                ] == mode
            ]

            rich_rows = [
                row
                for row in rows
                if row[
                    "rich_available"
                ]
            ]

            report[
                "modes"
            ][
                mode
            ] = {
                "matches": (
                    len(
                        {
                            row[
                                "match_id"
                            ]
                            for row in rows
                        }
                    )
                ),

                "all_candidates": (
                    portfolio_summary(
                        rows
                    )
                ),

                "primary": (
                    portfolio_summary(
                        [
                            row
                            for row in rows
                            if row[
                                "odds_band"
                            ]
                            == "PRIMARY_140_250"
                        ]
                    )
                ),

                "shadow": (
                    portfolio_summary(
                        [
                            row
                            for row in rows
                            if row[
                                "odds_band"
                            ]
                            == "SHADOW_250_300"
                        ]
                    )
                ),

                "market_favorite": (
                    portfolio_summary(
                        [
                            row
                            for row in rows
                            if row[
                                "is_market_favorite"
                            ]
                        ]
                    )
                ),

                "non_favorite": (
                    portfolio_summary(
                        [
                            row
                            for row in rows
                            if not row[
                                "is_market_favorite"
                            ]
                        ]
                    )
                ),

                "rich_available": (
                    portfolio_summary(
                        rich_rows
                    )
                ),

                "by_odds_bucket": (
                    grouped_summary(
                        rows,
                        "odds_bucket",
                    )
                ),

                "by_market_rank": (
                    grouped_summary(
                        rows,
                        "market_rank",
                    )
                ),

                "by_available_models": (
                    grouped_summary(
                        rows,
                        "available_model_count",
                    )
                ),

                "by_vote_count": (
                    grouped_summary(
                        rows,
                        "vote_count",
                    )
                ),

                "by_fp3_edge": (
                    grouped_summary(
                        rows,
                        "fp3_edge_bucket",
                    )
                ),

                "by_rich_edge": (
                    grouped_summary(
                        rich_rows,
                        "rich_edge_bucket",
                    )
                ),
            }

        json_path.write_text(
            json.dumps(
                report,
                indent=2,
                sort_keys=True,
            )
            + "\n"
        )

        # --------------------------------------------------
        # Human-readable report.
        # --------------------------------------------------

        lines = [
            "=" * 122,
            (
                "MAGICSCORE CANDIDATE OUTCOME V2 "
                "— RETROSPECTIVE BACKTEST"
            ),
            "=" * 122,
            "",
            (
                "EXPLORATORY ONLY — "
                "NOT PROSPECTIVE VALIDATION"
            ),
            "",
            (
                "Finished-but-future anomalies excluded: "
                f"{anomaly_count}"
            ),
            (
                "Valid pre-match snapshot rows: "
                f"{valid_snapshot_count}"
            ),
            (
                "Valid 1X2 snapshot rows: "
                f"{valid_market_snapshot_count}"
            ),
            (
                "Replay missing matches: "
                f"{len(missing_matches)}"
            ),
            "",
        ]

        def add_summary(
            title,
            value,
        ):
            n = value[
                "n"
            ]

            if not n:
                lines.append(
                    f"{title:28s} N=0"
                )
                return

            lines.append(
                f"{title:28s} "
                f"N={n:6d} "
                f"HIT="
                f"{value['hit_rate']*100:6.2f}% "
                f"AVG_ODDS="
                f"{value['avg_odds']:.3f} "
                f"PROFIT="
                f"{value['profit_units']:+9.2f}u "
                f"ROI="
                f"{value['roi']*100:+7.2f}%"
            )

        for mode in MODES:

            data = (
                report[
                    "modes"
                ][
                    mode
                ]
            )

            lines.extend(
                [
                    "=" * 122,
                    (
                        f"{mode} "
                        f"({data['matches']} matches)"
                    ),
                    "=" * 122,
                ]
            )

            add_summary(
                "ALL candidates",
                data[
                    "all_candidates"
                ],
            )

            add_summary(
                "PRIMARY 1.40-2.49",
                data[
                    "primary"
                ],
            )

            add_summary(
                "SHADOW 2.50-3.00",
                data[
                    "shadow"
                ],
            )

            add_summary(
                "Market favorite",
                data[
                    "market_favorite"
                ],
            )

            add_summary(
                "Non-favorite",
                data[
                    "non_favorite"
                ],
            )

            add_summary(
                "Rich available",
                data[
                    "rich_available"
                ],
            )

            lines.extend(
                [
                    "",
                    "BY ODDS BUCKET",
                    "-" * 122,
                ]
            )

            for bucket in (
                name
                for _, _, name
                in ODDS_BUCKETS
            ):
                value = (
                    data[
                        "by_odds_bucket"
                    ]
                    .get(
                        bucket
                    )
                )

                if value:
                    add_summary(
                        bucket,
                        value,
                    )

            lines.extend(
                [
                    "",
                    "BY MODEL VOTE COUNT",
                    "-" * 122,
                ]
            )

            for vote_key in sorted(
                data[
                    "by_vote_count"
                ],
                key=int,
            ):
                add_summary(
                    f"votes={vote_key}",
                    data[
                        "by_vote_count"
                    ][
                        vote_key
                    ],
                )

            lines.extend(
                [
                    "",
                    "FP3_AVG - MARKET EDGE",
                    "-" * 122,
                ]
            )

            for _, _, bucket in (
                EDGE_BUCKETS
            ):
                value = (
                    data[
                        "by_fp3_edge"
                    ]
                    .get(
                        bucket
                    )
                )

                if value:
                    add_summary(
                        bucket,
                        value,
                    )

            lines.extend(
                [
                    "",
                    "RICH_AVG - MARKET EDGE",
                    "-" * 122,
                ]
            )

            for _, _, bucket in (
                EDGE_BUCKETS
            ):
                value = (
                    data[
                        "by_rich_edge"
                    ]
                    .get(
                        bucket
                    )
                )

                if value:
                    add_summary(
                        bucket,
                        value,
                    )

            lines.append("")

        text = "\n".join(
            lines
        ) + "\n"

        text_path.write_text(
            text
        )

        self.stdout.write(
            text
        )

        self.stdout.write(
            f"Rows:   {rows_path}"
        )

        self.stdout.write(
            f"JSON:   {json_path}"
        )

        self.stdout.write(
            f"Report: {text_path}"
        )
