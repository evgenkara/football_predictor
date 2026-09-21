"""Retrospective M15 Double Chance fixed-market-offset arena."""

from __future__ import annotations

from collections import Counter, defaultdict
from datetime import datetime
import gzip
import json
from pathlib import Path
from zoneinfo import ZoneInfo

import joblib
import numpy as np
from django.core.management.base import BaseCommand, CommandError
from django.db.models import F
from django.utils import timezone

from football.models import Match
from predictions.models import ApiFootballOddsSnapshot

from predictions.services.model_arena.btts_m13 import (
    replay_feature_rows,
    verify_model_hash,
    write_gzip_jsonl,
)
from predictions.services.model_arena.candidate_outcomes_v2 import (
    load_freeze,
)
from predictions.services.model_arena.double_chance_m15 import (
    CUTOFF,
    M15_FEATURES,
    TARGET_OUTCOMES,
    build_market_pairs,
    dc_hit,
    dc_probability,
    fit_offset,
    in_universe,
    poisson_dc_probability,
)
from predictions.services.model_arena.market_residual_m10 import (
    probability_metrics,
)
from predictions.services.model_arena.models.poisson_context import (
    predict_lambdas,
)
from predictions.services.model_arena.models.rich_stats_context import (
    RichStatsFeatureState,
    load_complete_fp4a_stats,
)
from predictions.services.model_arena.post_holdout import (
    build_post_holdout_targets,
)
from predictions.services.model_arena.prospective_v2 import (
    sha256,
)


DEFAULT_SOURCE = Path(
    "artifacts/model_arena/market_universe_audit_v1/"
    "normalized_market_inventory.jsonl.gz"
)
DEFAULT_OUTPUT = Path(
    "artifacts/model_arena/double_chance_m15_v1"
)

KYIV = ZoneInfo("Europe/Kyiv")

FLOORS = (
    0.55,
    0.60,
    0.65,
    0.70,
    0.75,
    0.80,
    0.85,
    0.90,
)

TOP_K = (
    1,
    3,
    5,
    10,
    20,
)

ODDS_BINS = (
    ("1.40-1.60", 1.40, 1.60),
    ("1.60-1.80", 1.60, 1.80),
    ("1.80-2.00", 1.80, 2.00),
    ("2.00-2.50", 2.00, 2.50),
    ("2.50-3.01", 2.50, 3.01),
)


def local_day(kickoff):
    if isinstance(kickoff, str):
        kickoff = datetime.fromisoformat(kickoff)

    return (
        kickoff
        .astimezone(KYIV)
        .date()
        .isoformat()
    )


def load_full_inventory(path):
    if not path.is_file():
        raise CommandError(
            f"Market inventory missing: {path}"
        )

    rows = []

    with gzip.open(
        path,
        "rt",
        encoding="utf-8",
    ) as stream:
        for line in stream:
            if line.strip():
                rows.append(
                    json.loads(line)
                )

    if not rows:
        raise CommandError(
            "Market inventory is empty"
        )

    return rows


def metric_table(rows):
    return {
        "MARKET": probability_metrics(
            rows,
            [
                row["market_probability"]
                for row in rows
            ],
        ),
        "M2B_DC": probability_metrics(
            rows,
            [
                row["m2b_dc_probability"]
                for row in rows
            ],
        ),
        "M15": probability_metrics(
            rows,
            [
                row["m15_probability"]
                for row in rows
            ],
        ),
    }


def metric_delta(a, b):
    result = {}

    for key in (
        "logloss",
        "brier",
        "roc_auc",
    ):
        av = a.get(key)
        bv = b.get(key)

        result[key] = (
            av - bv
            if av is not None
            and bv is not None
            else None
        )

    return result


def one_per_match(rows, probability_key):
    by_match = defaultdict(list)

    for row in rows:
        by_match[
            int(row["match_id"])
        ].append(row)

    ev_key = {
        "market_probability": "market_ev",
        "m2b_dc_probability": "m2b_ev",
        "m15_probability": "m15_ev",
    }[
        probability_key
    ]

    order = {
        "1X": 0,
        "12": 1,
        "X2": 2,
    }

    chosen = []

    for match_id in sorted(by_match):
        ranked = sorted(
            by_match[match_id],
            key=lambda row: (
                -float(
                    row[probability_key]
                ),
                -float(
                    row[ev_key]
                ),
                order[
                    row["outcome"]
                ],
            ),
        )

        chosen.append(
            ranked[0]
        )

    return chosen


def selection_stats(
    rows,
    probability_key,
):
    if not rows:
        return {
            "n": 0,
            "accuracy": None,
            "mean_probability": None,
            "average_odds": None,
            "profit_units": 0.0,
            "roi": None,
            "over_1x": 0,
            "over_12": 0,
            "over_x2": 0,
        }

    profit = sum(
        (
            float(row["median_odds"])
            - 1.0
        )
        if int(row["hit"])
        else -1.0
        for row in rows
    )

    return {
        "n": len(rows),
        "accuracy": float(
            np.mean(
                [
                    row["hit"]
                    for row in rows
                ]
            )
        ),
        "mean_probability": float(
            np.mean(
                [
                    row[probability_key]
                    for row in rows
                ]
            )
        ),
        "average_odds": float(
            np.mean(
                [
                    row["median_odds"]
                    for row in rows
                ]
            )
        ),
        "profit_units": float(
            profit
        ),
        "roi": float(
            profit
            / len(rows)
        ),
        "over_1x": sum(
            row["outcome"] == "1X"
            for row in rows
        ),
        "over_12": sum(
            row["outcome"] == "12"
            for row in rows
        ),
        "over_x2": sum(
            row["outcome"] == "X2"
            for row in rows
        ),
    }


def top_k_by_day(
    rows,
    probability_key,
    k,
):
    by_day = defaultdict(list)

    for row in rows:
        by_day[
            row["local_date"]
        ].append(row)

    ev_key = {
        "market_probability": "market_ev",
        "m2b_dc_probability": "m2b_ev",
        "m15_probability": "m15_ev",
    }[
        probability_key
    ]

    outcome_order = {
        "1X": 0,
        "12": 1,
        "X2": 2,
    }

    selected = []
    weakest = []
    full_days = 0

    for day in sorted(by_day):
        ranked = sorted(
            by_day[day],
            key=lambda row: (
                -float(
                    row[probability_key]
                ),
                -float(
                    row[ev_key]
                ),
                int(
                    row["match_id"]
                ),
                outcome_order[
                    row["outcome"]
                ],
            ),
        )

        picks = ranked[:k]

        if len(picks) == k:
            full_days += 1

        selected.extend(
            picks
        )

        if picks:
            weakest.append(
                min(
                    float(
                        row[probability_key]
                    )
                    for row in picks
                )
            )

    return (
        selected,
        weakest,
        full_days,
    )


def policies(
    rows,
    probability_key,
):
    one = one_per_match(
        rows,
        probability_key,
    )

    floor_report = {}

    for floor in FLOORS:
        picks = [
            row
            for row in one
            if float(
                row[probability_key]
            )
            >= floor
        ]

        floor_report[
            f"{floor:.2f}"
        ] = selection_stats(
            picks,
            probability_key,
        )

    top_report = {}

    for k in TOP_K:
        (
            picks,
            weakest,
            full_days,
        ) = top_k_by_day(
            one,
            probability_key,
            k,
        )

        item = selection_stats(
            picks,
            probability_key,
        )

        item[
            "days_full_k"
        ] = full_days

        item[
            "median_weakest_probability"
        ] = (
            float(
                np.median(
                    weakest
                )
            )
            if weakest
            else None
        )

        top_report[
            str(k)
        ] = item

    return {
        "floors": floor_report,
        "top_k": top_report,
    }


def calibration_by_outcome(rows):
    result = {}

    for outcome in TARGET_OUTCOMES:
        group = [
            row
            for row in rows
            if row["outcome"]
            == outcome
        ]

        if not group:
            result[
                outcome
            ] = {
                "n": 0,
            }
            continue

        result[
            outcome
        ] = {
            "n": len(group),
            "hit_rate": float(
                np.mean(
                    [
                        row["hit"]
                        for row in group
                    ]
                )
            ),
            "market_mean": float(
                np.mean(
                    [
                        row[
                            "market_probability"
                        ]
                        for row in group
                    ]
                )
            ),
            "m2b_mean": float(
                np.mean(
                    [
                        row[
                            "m2b_dc_probability"
                        ]
                        for row in group
                    ]
                )
            ),
            "m15_mean": float(
                np.mean(
                    [
                        row[
                            "m15_probability"
                        ]
                        for row in group
                    ]
                )
            ),
        }

    return result


def odds_breakdown(rows):
    result = {}

    for label, low, high in ODDS_BINS:
        group = [
            row
            for row in rows
            if low
            <= float(
                row["median_odds"]
            )
            < high
        ]

        if not group:
            result[label] = {
                "n": 0,
            }
            continue

        quality = metric_table(
            group
        )

        result[label] = {
            "n": len(group),
            "accuracy": float(
                np.mean(
                    [
                        row["hit"]
                        for row in group
                    ]
                )
            ),
            "average_odds": float(
                np.mean(
                    [
                        row["median_odds"]
                        for row in group
                    ]
                )
            ),
            "market_logloss": (
                quality[
                    "MARKET"
                ][
                    "logloss"
                ]
            ),
            "m2b_logloss": (
                quality[
                    "M2B_DC"
                ][
                    "logloss"
                ]
            ),
            "m15_logloss": (
                quality[
                    "M15"
                ][
                    "logloss"
                ]
            ),
        }

    return result


def report_text(report):
    lines = [
        "MAGICSCORE M15 DOUBLE CHANCE ARENA v1",
        "RETROSPECTIVE DEVELOPMENT / NOT FRESH VALIDATION",
        "",
        "HARD ODDS POLICY",
        "PRIMARY: 1.40 <= median_odds < 2.50",
        "SHADOW:  1.40 <= median_odds <= 3.00",
        "",
        "SOURCE",
        f"Inventory: {report['source']['path']}",
        f"SHA256: {report['source']['sha256']}",
        (
            f"Complete market matches: "
            f"{report['source']['complete_market_matches']}"
        ),
        (
            f"Replay matches: "
            f"{report['source']['replay_matches']}"
        ),
        "",
        "TRAIN / VALIDATION",
        (
            f"TRAIN: {report['counts']['train_rows']} rows / "
            f"{report['counts']['train_matches']} matches"
        ),
        (
            f"VALIDATION: {report['counts']['validation_rows']} rows / "
            f"{report['counts']['validation_matches']} matches"
        ),
        (
            f"SHADOW VALIDATION: "
            f"{report['counts']['shadow_validation_rows']} rows"
        ),
        "",
        "OUTCOME COUNTS — PRIMARY VALIDATION",
    ]

    for outcome in TARGET_OUTCOMES:
        lines.append(
            f"{outcome}: "
            f"{report['counts']['validation_outcomes'].get(outcome, 0)}"
        )

    lines += [
        "",
        "PROBABILITY QUALITY",
        (
            "MODEL        N     HIT   MEAN_P      CAL       "
            "LL      BRIER     AUC"
        ),
    ]

    for model_name in (
        "MARKET",
        "M2B_DC",
        "M15",
    ):
        item = report[
            "quality"
        ][
            model_name
        ]

        auc = (
            f"{item['roc_auc']:.4f}"
            if item[
                "roc_auc"
            ] is not None
            else "n/a"
        )

        lines.append(
            f"{model_name:<11} "
            f"{item['n']:5d} "
            f"{item['actual_hit_rate']:7.4f} "
            f"{item['mean_predicted_probability']:8.4f} "
            f"{item['calibration_gap']:+8.4f} "
            f"{item['logloss']:8.5f} "
            f"{item['brier']:8.5f} "
            f"{auc:>7}"
        )

    d = report[
        "delta_vs_market"
    ]

    lines += [
        "",
        (
            "M15 - MARKET: "
            f"LL {d['logloss']:+.6f} | "
            f"Brier {d['brier']:+.6f} | "
            f"AUC "
            + (
                f"{d['roc_auc']:+.6f}"
                if d["roc_auc"] is not None
                else "n/a"
            )
        ),
        (
            "PRIMARY CRITERIA: "
            + (
                "PASS"
                if report[
                    "primary_pass"
                ]
                else "FAIL"
            )
        ),
        "",
        "OUTCOME CALIBRATION",
    ]

    for outcome in TARGET_OUTCOMES:
        item = report[
            "outcome_calibration"
        ][
            outcome
        ]

        if not item.get(
            "n"
        ):
            lines.append(
                f"{outcome}: N=0"
            )
            continue

        lines.append(
            f"{outcome}: "
            f"N={item['n']} "
            f"HIT={item['hit_rate']:.4f} "
            f"MARKET={item['market_mean']:.4f} "
            f"M2B={item['m2b_mean']:.4f} "
            f"M15={item['m15_mean']:.4f}"
        )

    lines += [
        "",
        "PROBABILITY FLOORS — ONE PICK PER MATCH",
    ]

    for model in (
        "MARKET",
        "M2B_DC",
        "M15",
    ):
        lines.append(
            model
        )

        for floor, item in report[
            "policies"
        ][
            model
        ][
            "floors"
        ].items():
            lines.append(
                f"  P>={floor}: "
                f"N={item['n']} "
                f"ACC={item['accuracy']} "
                f"P={item['mean_probability']} "
                f"ODDS={item['average_odds']} "
                f"ROI={item['roi']} "
                f"[1X={item['over_1x']} "
                f"12={item['over_12']} "
                f"X2={item['over_x2']}]"
            )

    lines += [
        "",
        "DAILY TOP-K — ONE PICK PER MATCH",
    ]

    for model in (
        "MARKET",
        "M2B_DC",
        "M15",
    ):
        lines.append(
            model
        )

        for k, item in report[
            "policies"
        ][
            model
        ][
            "top_k"
        ].items():
            lines.append(
                f"  TOP{k}: "
                f"N={item['n']} "
                f"ACC={item['accuracy']} "
                f"P={item['mean_probability']} "
                f"ODDS={item['average_odds']} "
                f"ROI={item['roi']} "
                f"FULL={item['days_full_k']} "
                f"WEAK_MED={item['median_weakest_probability']}"
            )

    lines += [
        "",
        "ODDS BREAKDOWN — PRIMARY + SHADOW VALIDATION",
    ]

    for label, item in report[
        "odds_breakdown"
    ].items():
        lines.append(
            f"{label}: {item}"
        )

    lines += [
        "",
        "TOP STANDARDIZED RESIDUAL COEFFICIENTS",
    ]

    for name, value in report[
        "coefficients"
    ]:
        lines.append(
            f"{name:<28} "
            f"{value:+.6f}"
        )

    return "\n".join(
        lines
    ) + "\n"


class Command(BaseCommand):
    help = (
        "Run retrospective M15 Double Chance arena."
    )

    def add_arguments(
        self,
        parser,
    ):
        parser.add_argument(
            "--source",
            default=str(
                DEFAULT_SOURCE
            ),
        )

        parser.add_argument(
            "--output-dir",
            default=str(
                DEFAULT_OUTPUT
            ),
        )

        parser.add_argument(
            "--candidate-root",
            default=(
                "artifacts/model_arena/"
                "candidate_outcome_v2"
            ),
        )

    def handle(
        self,
        *args,
        **options,
    ):
        source = (
            Path(
                options["source"]
            )
            .expanduser()
            .resolve()
        )

        audit_manifest_path = (
            source.parent
            / "manifest.json"
        )

        if not audit_manifest_path.is_file():
            raise CommandError(
                "Market audit manifest missing"
            )

        inventory = load_full_inventory(
            source
        )

        (
            market_pairs,
            market_quality,
        ) = build_market_pairs(
            inventory
        )

        if not market_pairs:
            raise CommandError(
                "No complete Double Chance + 1X2 markets"
            )

        candidate_root = (
            Path(
                options[
                    "candidate_root"
                ]
            )
            .expanduser()
            .resolve()
        )

        freeze, freeze_hash = (
            load_freeze(
                candidate_root
            )
        )

        m2info = freeze[
            "models"
        ][
            "M2b"
        ]

        verify_model_hash(
            m2info
        )

        m2b = joblib.load(
            m2info[
                "path"
            ]
        )

        all_ids = set(
            market_pairs
        )

        snapshots = {
            int(row["match_id"]): row
            for row in (
                ApiFootballOddsSnapshot.objects
                .filter(
                    snapshot_label="T24",
                    match_id__in=all_ids,
                    available=True,
                    captured_at__lt=F(
                        "kickoff"
                    ),
                    source_updated_at__lt=F(
                        "kickoff"
                    ),
                )
                .values(
                    "match_id",
                    "kickoff",
                    "captured_at",
                    "source_updated_at",
                )
            )
        }

        matches = {
            int(row["id"]): row
            for row in (
                Match.objects
                .filter(
                    id__in=all_ids,
                    status="finished",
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

        source_quality = Counter()
        eligible = {}

        for match_id, pair in (
            market_pairs.items()
        ):
            snapshot = snapshots.get(
                match_id
            )

            match = matches.get(
                match_id
            )

            if snapshot is None:
                source_quality[
                    "missing_valid_snapshot"
                ] += 1
                continue

            if match is None:
                source_quality[
                    "missing_final_score"
                ] += 1
                continue

            if (
                snapshot[
                    "kickoff"
                ].isoformat()
                != pair[
                    "kickoff"
                ]
            ):
                source_quality[
                    "snapshot_market_kickoff_mismatch"
                ] += 1
                continue

            if (
                match[
                    "start_timestamp"
                ]
                != snapshot[
                    "kickoff"
                ]
            ):
                source_quality[
                    "match_snapshot_kickoff_mismatch"
                ] += 1
                continue

            eligible[
                match_id
            ] = pair

        selected_ids = {
            match_id
            for match_id, pair
            in eligible.items()
            if any(
                in_universe(
                    row[
                        "median_odds"
                    ],
                    "SHADOW",
                )
                for row
                in pair[
                    "dc"
                ].values()
            )
        }

        if not selected_ids:
            raise CommandError(
                "No finished Double Chance matches "
                "inside shadow odds universe"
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

        source_quality[
            "missing_replay_features"
        ] = len(
            selected_ids
            - set(replay)
        )

        replay_ids = sorted(
            selected_ids
            & set(replay)
        )

        if not replay_ids:
            raise CommandError(
                "No M15 matches with leakage-safe replay features"
            )

        fp3_x = np.asarray(
            [
                replay[mid][1]
                for mid in replay_ids
            ],
            dtype=float,
        )

        (
            lambda_home,
            lambda_away,
        ) = predict_lambdas(
            m2b,
            fp3_x,
        )

        lambda_by_match = {
            mid: (
                float(
                    lambda_home[index]
                ),
                float(
                    lambda_away[index]
                ),
            )
            for index, mid
            in enumerate(
                replay_ids
            )
        }

        replay_rows = []

        for mid in replay_ids:
            target = replay[
                mid
            ][0]

            lh, la = (
                lambda_by_match[
                    mid
                ]
            )

            replay_rows.append(
                {
                    "match_id": mid,
                    "kickoff": (
                        target.kickoff
                        .isoformat()
                    ),
                    "m2b_lambda_home": lh,
                    "m2b_lambda_away": la,
                }
            )

        candidates = []

        for mid in replay_ids:
            target = replay[
                mid
            ][0]

            pair = eligible[
                mid
            ]

            lh, la = (
                lambda_by_match[
                    mid
                ]
            )

            for outcome in (
                TARGET_OUTCOMES
            ):
                source_row = (
                    pair[
                        "dc"
                    ].get(
                        outcome
                    )
                )

                if source_row is None:
                    continue

                odds = float(
                    source_row[
                        "median_odds"
                    ]
                )

                if not in_universe(
                    odds,
                    "SHADOW",
                ):
                    continue

                market_probability = (
                    dc_probability(
                        pair["p_home"],
                        pair["p_draw"],
                        pair["p_away"],
                        outcome,
                    )
                )

                m2b_probability = (
                    poisson_dc_probability(
                        lh,
                        la,
                        outcome,
                    )
                )

                row = {
                    "match_id": mid,
                    "kickoff": (
                        target.kickoff
                        .isoformat()
                    ),
                    "local_date": (
                        local_day(
                            target.kickoff
                        )
                    ),
                    "outcome": outcome,
                    "hit": dc_hit(
                        target.home_score,
                        target.away_score,
                        outcome,
                    ),
                    "median_odds": odds,
                    "best_odds": float(
                        source_row.get(
                            "best_odds",
                            odds,
                        )
                    ),
                    "bookmaker_count": int(
                        source_row[
                            "bookmaker_count"
                        ]
                    ),
                    "market_probability": float(
                        market_probability
                    ),
                    "m2b_lambda_home": lh,
                    "m2b_lambda_away": la,
                    "m2b_dc_probability": float(
                        m2b_probability
                    ),
                    "m2b_market_edge": float(
                        m2b_probability
                        - market_probability
                    ),
                }

                row[
                    "market_ev"
                ] = float(
                    market_probability
                    * odds
                    - 1.0
                )

                row[
                    "m2b_ev"
                ] = float(
                    m2b_probability
                    * odds
                    - 1.0
                )

                candidates.append(
                    row
                )

        outcome_order = {
            "1X": 0,
            "12": 1,
            "X2": 2,
        }

        candidates.sort(
            key=lambda row: (
                row["kickoff"],
                row["match_id"],
                outcome_order[
                    row["outcome"]
                ],
            )
        )

        primary = [
            row
            for row in candidates
            if in_universe(
                row[
                    "median_odds"
                ],
                "PRIMARY",
            )
        ]

        cutoff = datetime.fromisoformat(
            CUTOFF
        )

        train = [
            row
            for row in primary
            if datetime.fromisoformat(
                row["kickoff"]
            )
            < cutoff
        ]

        validation = [
            row
            for row in primary
            if datetime.fromisoformat(
                row["kickoff"]
            )
            >= cutoff
        ]

        shadow_validation = [
            row
            for row in candidates
            if datetime.fromisoformat(
                row["kickoff"]
            )
            >= cutoff
        ]

        if not train:
            raise CommandError(
                "M15 training set empty"
            )

        if not validation:
            raise CommandError(
                "M15 validation set empty"
            )

        train_match_ids = {
            row["match_id"]
            for row in train
        }

        validation_match_ids = {
            row["match_id"]
            for row in validation
        }

        overlap = (
            train_match_ids
            & validation_match_ids
        )

        if overlap:
            raise CommandError(
                "M15 train/validation match overlap"
            )

        model = fit_offset(
            train
        )

        predictions = (
            model.predict_proba(
                shadow_validation
            )
        )

        for row, probability in zip(
            shadow_validation,
            predictions,
        ):
            row[
                "m15_probability"
            ] = float(
                probability
            )

            row[
                "m15_ev"
            ] = float(
                probability
                * row[
                    "median_odds"
                ]
                - 1.0
            )

        primary_validation = [
            row
            for row in shadow_validation
            if in_universe(
                row[
                    "median_odds"
                ],
                "PRIMARY",
            )
        ]

        quality = metric_table(
            primary_validation
        )

        delta = metric_delta(
            quality[
                "M15"
            ],
            quality[
                "MARKET"
            ],
        )

        primary_pass = (
            delta[
                "logloss"
            ] is not None
            and delta[
                "brier"
            ] is not None
            and delta[
                "logloss"
            ] < 0.0
            and delta[
                "brier"
            ] < 0.0
        )

        policy_report = {
            "MARKET": policies(
                primary_validation,
                "market_probability",
            ),
            "M2B_DC": policies(
                primary_validation,
                "m2b_dc_probability",
            ),
            "M15": policies(
                primary_validation,
                "m15_probability",
            ),
        }

        coefficients = [
            (
                name,
                float(value),
            )
            for name, value
            in sorted(
                zip(
                    model.feature_names,
                    model.coefficients,
                ),
                key=lambda item: (
                    -abs(
                        item[1]
                    ),
                    item[0],
                ),
            )
        ]

        report = {
            "experiment": (
                "double_chance_m15_v1"
            ),
            "warning": (
                "RETROSPECTIVE DEVELOPMENT / "
                "NOT FRESH VALIDATION"
            ),
            "source": {
                "path": str(
                    source
                ),
                "sha256": sha256(
                    source
                ),
                "complete_market_matches": (
                    market_quality.get(
                        "complete_market_matches",
                        0,
                    )
                ),
                "selected_shadow_matches": (
                    len(
                        selected_ids
                    )
                ),
                "replay_matches": (
                    len(
                        replay_ids
                    )
                ),
            },
            "counts": {
                "all_shadow_rows": (
                    len(
                        candidates
                    )
                ),
                "primary_rows": (
                    len(
                        primary
                    )
                ),
                "train_rows": (
                    len(
                        train
                    )
                ),
                "validation_rows": (
                    len(
                        primary_validation
                    )
                ),
                "shadow_validation_rows": (
                    len(
                        shadow_validation
                    )
                ),
                "train_matches": (
                    len(
                        train_match_ids
                    )
                ),
                "validation_matches": (
                    len(
                        validation_match_ids
                    )
                ),
                "validation_outcomes": dict(
                    Counter(
                        row["outcome"]
                        for row
                        in primary_validation
                    )
                ),
            },
            "optimizer": (
                model.optimizer
            ),
            "quality": quality,
            "delta_vs_market": delta,
            "primary_pass": (
                primary_pass
            ),
            "outcome_calibration": (
                calibration_by_outcome(
                    primary_validation
                )
            ),
            "policies": (
                policy_report
            ),
            "odds_breakdown": (
                odds_breakdown(
                    shadow_validation
                )
            ),
            "coefficients": (
                coefficients[:15]
            ),
            "data_quality": {
                "market": (
                    market_quality
                ),
                "source": dict(
                    source_quality
                ),
            },
        }

        output = (
            Path(
                options[
                    "output_dir"
                ]
            )
            .expanduser()
            .resolve()
        )

        output.mkdir(
            parents=True,
            exist_ok=True,
        )

        joblib.dump(
            model,
            output
            / "m15_model.joblib",
        )

        write_gzip_jsonl(
            output
            / "m15_replay_features.jsonl.gz",
            replay_rows,
        )

        write_gzip_jsonl(
            output
            / "m15_validation_predictions.jsonl.gz",
            primary_validation,
        )

        write_gzip_jsonl(
            output
            / "m15_shadow_validation_predictions.jsonl.gz",
            shadow_validation,
        )

        (
            output
            / "m15_time_validation.json"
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
            / "m15_time_validation.txt"
        ).write_text(
            text,
            encoding="utf-8",
        )

        artifact_names = [
            "m15_model.joblib",
            "m15_replay_features.jsonl.gz",
            "m15_validation_predictions.jsonl.gz",
            "m15_shadow_validation_predictions.jsonl.gz",
            "m15_time_validation.json",
            "m15_time_validation.txt",
        ]

        manifest = {
            "experiment": (
                "double_chance_m15_v1"
            ),
            "market": (
                "DOUBLE_CHANCE"
            ),
            "outcomes": list(
                TARGET_OUTCOMES
            ),
            "primary_odds": {
                "minimum_inclusive": (
                    1.40
                ),
                "maximum_exclusive": (
                    2.50
                ),
            },
            "shadow_odds": {
                "minimum_inclusive": (
                    1.40
                ),
                "maximum_inclusive": (
                    3.00
                ),
            },
            "source_inventory_path": (
                str(
                    source
                )
            ),
            "source_inventory_sha256": (
                sha256(
                    source
                )
            ),
            "source_audit_manifest_sha256": (
                sha256(
                    audit_manifest_path
                )
            ),
            "m2b_artifact": (
                m2info
            ),
            "candidate_freeze_sha256": (
                freeze_hash
            ),
            "feature_names": list(
                M15_FEATURES
            ),
            "cutoff": CUTOFF,
            "market_probability": (
                "derived from normalized no-vig "
                "H/D/A median odds: "
                "1X=H+D; 12=H+A; X2=D+A"
            ),
            "bet_price": (
                "real Double Chance median bookmaker odds"
            ),
            "market_logit_coefficient": (
                1.0
            ),
            "l2_lambda": 1.0,
            "random_split": False,
            "hyperparameter_search": False,
            "threshold_search": False,
            "uses_market_data": True,
            "hard_minimum_odds": 1.40,
            "warning": (
                report[
                    "warning"
                ]
            ),
            "train_validation_n": (
                report[
                    "counts"
                ]
            ),
            "artifacts_sha256": {
                name: sha256(
                    output
                    / name
                )
                for name
                in artifact_names
            },
        }

        (
            output
            / "manifest.json"
        ).write_text(
            json.dumps(
                manifest,
                indent=2,
                sort_keys=True,
            )
            + "\n",
            encoding="utf-8",
        )

        self.stdout.write(
            text
        )
