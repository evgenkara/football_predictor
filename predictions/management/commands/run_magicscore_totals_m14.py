"""M14 Total Goals 1.5 / 2.5 / 3.5 fixed-market-offset arenas."""

from __future__ import annotations

from collections import Counter, defaultdict
from datetime import datetime
import gzip
import json
from pathlib import Path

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

from predictions.services.model_arena.totals_m14 import (
    M14_FEATURES,
    TARGET_LINES,
    fit_offset,
    in_universe,
    pair_two_way_market,
    poisson_total_probability,
    total_result,
)


DEFAULT_SOURCE = Path(
    "artifacts/model_arena/market_universe_audit_v1/"
    "normalized_market_inventory.jsonl.gz"
)

DEFAULT_OUTPUT = Path(
    "artifacts/model_arena/totals_m14_v1"
)

CUTOFF = datetime.fromisoformat(
    "2026-09-15T00:00:00+00:00"
)

FLOORS = (0.50, 0.55, 0.60, 0.65, 0.70, 0.75)
TOP_K = (1, 3, 5, 10, 20)


def local_day(kickoff: str) -> str:
    from zoneinfo import ZoneInfo

    return (
        datetime.fromisoformat(kickoff)
        .astimezone(ZoneInfo("Europe/Kyiv"))
        .date()
        .isoformat()
    )


def metric_delta(a, b):
    return {
        key: a[key] - b[key]
        for key in ("logloss", "brier", "roc_auc")
    }


def selection_stats(rows, probability_key):
    if not rows:
        return {
            "n": 0,
            "accuracy": None,
            "mean_probability": None,
            "average_odds": None,
            "profit_units": 0.0,
            "roi": None,
        }

    profit = sum(
        row["median_odds"] - 1.0
        if row["hit"]
        else -1.0
        for row in rows
    )

    return {
        "n": len(rows),
        "accuracy": float(
            np.mean([row["hit"] for row in rows])
        ),
        "mean_probability": float(
            np.mean([row[probability_key] for row in rows])
        ),
        "average_odds": float(
            np.mean([row["median_odds"] for row in rows])
        ),
        "profit_units": float(profit),
        "roi": float(profit / len(rows)),
    }


def one_per_match(rows, probability_key):
    grouped = defaultdict(list)

    for row in rows:
        grouped[row["match_id"]].append(row)

    chosen = []

    outcome_order = {
        "OVER": 0,
        "UNDER": 1,
    }

    for match_id in sorted(grouped):
        candidates = grouped[match_id]

        candidates = sorted(
            candidates,
            key=lambda row: (
                -float(row[probability_key]),
                -float(
                    row[probability_key]
                    * row["median_odds"]
                    - 1.0
                ),
                outcome_order[row["outcome"]],
            ),
        )

        chosen.append(candidates[0])

    return chosen


def daily_top_k(rows, probability_key, k):
    by_day = defaultdict(list)

    for row in rows:
        by_day[row["local_date"]].append(row)

    selected = []
    weakest = []

    outcome_order = {
        "OVER": 0,
        "UNDER": 1,
    }

    for day in sorted(by_day):
        ranked = sorted(
            by_day[day],
            key=lambda row: (
                -float(row[probability_key]),
                -float(
                    row[probability_key]
                    * row["median_odds"]
                    - 1.0
                ),
                int(row["match_id"]),
                outcome_order[row["outcome"]],
            ),
        )

        picks = ranked[:k]
        selected.extend(picks)

        if picks:
            weakest.append(
                min(
                    float(row[probability_key])
                    for row in picks
                )
            )

    return selected, weakest


def policy_report(rows, probability_key):
    one = one_per_match(rows, probability_key)

    floors = {}

    for floor in FLOORS:
        picks = [
            row
            for row in one
            if float(row[probability_key]) >= floor
        ]

        floors[f"{floor:.2f}"] = selection_stats(
            picks,
            probability_key,
        )

    top_k = {}

    for k in TOP_K:
        picks, weakest = daily_top_k(
            one,
            probability_key,
            k,
        )

        item = selection_stats(
            picks,
            probability_key,
        )

        item["days"] = len(
            {
                row["local_date"]
                for row in picks
            }
        )

        item["mean_weakest_probability"] = (
            float(np.mean(weakest))
            if weakest
            else None
        )

        item["median_weakest_probability"] = (
            float(np.median(weakest))
            if weakest
            else None
        )

        top_k[str(k)] = item

    return {
        "floors": floors,
        "top_k": top_k,
    }


def quality_table(rows):
    fields = {
        "MARKET": "market_probability",
        "M2B_TOTAL": "m2b_total_probability",
        "M14": "m14_probability",
    }

    return {
        name: probability_metrics(
            rows,
            [row[key] for row in rows],
        )
        for name, key in fields.items()
    }


def report_text(report):
    lines = [
        "MAGICSCORE M14 TOTALS ARENA v1",
        "RETROSPECTIVE DEVELOPMENT / NOT FRESH VALIDATION",
        "",
        "SOURCE",
        f"Inventory: {report['source']['path']}",
        f"SHA256: {report['source']['sha256']}",
        f"Replay matches: {report['source']['replay_matches']}",
        "",
    ]

    for key in ("1.5", "2.5", "3.5"):
        arena = report["arenas"][key]

        lines += [
            "=" * 76,
            f"O/U {key}",
            "=" * 76,
            (
                f"TRAIN {arena['counts']['train_rows']} rows / "
                f"{arena['counts']['train_matches']} matches"
            ),
            (
                f"VALIDATION {arena['counts']['validation_rows']} rows / "
                f"{arena['counts']['validation_matches']} matches"
            ),
            (
                "OPTIMIZER "
                f"iterations={arena['optimizer']['iterations']} "
                f"objective={arena['optimizer']['objective']:.6f}"
            ),
            "",
            "PROBABILITY QUALITY",
            "MODEL        N     HIT    MEAN_P      CAL       LL      BRIER     AUC",
        ]

        for model_name in (
            "MARKET",
            "M2B_TOTAL",
            "M14",
        ):
            item = arena["quality"][model_name]

            auc = (
                f"{item['roc_auc']:.4f}"
                if item["roc_auc"] is not None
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

        delta = arena["delta_vs_market"]

        lines += [
            "",
            (
                "M14 - MARKET: "
                f"LL {delta['logloss']:+.6f} | "
                f"Brier {delta['brier']:+.6f} | "
                f"AUC {delta['roc_auc']:+.6f}"
            ),
            (
                "PRIMARY CRITERIA: "
                + (
                    "PASS"
                    if arena["primary_pass"]
                    else "FAIL"
                )
            ),
            "",
            "OUTCOME CALIBRATION",
        ]

        for outcome in ("OVER", "UNDER"):
            group = arena["outcome_calibration"][outcome]

            lines.append(
                f"{outcome}: N={group['n']} "
                f"HIT={group['hit_rate']:.4f} "
                f"MARKET={group['market_mean']:.4f} "
                f"M2B={group['m2b_mean']:.4f} "
                f"M14={group['m14_mean']:.4f}"
            )

        lines += [
            "",
            "FIXED PROBABILITY FLOORS",
        ]

        for floor, item in arena["policies"]["floors"].items():
            lines.append(
                f"P>={floor}: "
                f"N={item['n']} "
                f"ACC={item['accuracy']} "
                f"P={item['mean_probability']} "
                f"ODDS={item['average_odds']} "
                f"ROI={item['roi']}"
            )

        lines += [
            "",
            "FIXED DAILY TOP-K",
        ]

        for k, item in arena["policies"]["top_k"].items():
            lines.append(
                f"TOP{k}: "
                f"N={item['n']} "
                f"ACC={item['accuracy']} "
                f"P={item['mean_probability']} "
                f"ODDS={item['average_odds']} "
                f"ROI={item['roi']} "
                f"WEAKEST_MED={item['median_weakest_probability']}"
            )

        lines += [
            "",
            "TOP STANDARDIZED RESIDUAL COEFFICIENTS",
        ]

        for name, value in arena["coefficients"]:
            lines.append(
                f"{name:<28} {value:+.6f}"
            )

        lines.append("")

    return "\n".join(lines) + "\n"


class Command(BaseCommand):
    help = (
        "Run isolated retrospective M14 "
        "O/U 1.5, 2.5 and 3.5 arenas."
    )

    def add_arguments(self, parser):
        parser.add_argument(
            "--source",
            default=str(DEFAULT_SOURCE),
        )
        parser.add_argument(
            "--output-dir",
            default=str(DEFAULT_OUTPUT),
        )
        parser.add_argument(
            "--candidate-root",
            default="artifacts/model_arena/candidate_outcome_v2",
        )

    def handle(self, *args, **options):
        source = (
            Path(options["source"])
            .expanduser()
            .resolve()
        )

        output = (
            Path(options["output_dir"])
            .expanduser()
            .resolve()
        )

        output.mkdir(
            parents=True,
            exist_ok=True,
        )

        audit_manifest_path = (
            source.parent / "manifest.json"
        )

        if not source.is_file():
            raise CommandError(
                f"Market inventory missing: {source}"
            )

        if not audit_manifest_path.is_file():
            raise CommandError(
                f"Market audit manifest missing: {audit_manifest_path}"
            )

        # IMPORTANT:
        # Do not reuse btts_m13.read_inventory() here.
        # That helper is BTTS-specific. M14 needs the complete
        # normalized market inventory so TOTAL_GOALS rows survive.
        inventory = []

        with gzip.open(
            source,
            "rt",
            encoding="utf-8",
        ) as stream:
            for raw_line in stream:
                if not raw_line.strip():
                    continue
                inventory.append(
                    json.loads(raw_line)
                )

        if not inventory:
            raise CommandError(
                "Market inventory is empty"
            )

        candidate_root = (
            Path(options["candidate_root"])
            .expanduser()
            .resolve()
        )

        freeze, freeze_hash = load_freeze(
            candidate_root
        )

        m2info = freeze["models"]["M2b"]

        verify_model_hash(m2info)

        m2 = joblib.load(
            m2info["path"]
        )

        pairs_by_line = {
            line: pair_two_way_market(
                inventory,
                line,
            )
            for line in TARGET_LINES
        }

        all_match_ids = {
            int(pair["match_id"])
            for pairs in pairs_by_line.values()
            for pair in pairs
        }

        snapshots = {
            row["match_id"]: row
            for row in (
                ApiFootballOddsSnapshot.objects
                .filter(
                    snapshot_label="T24",
                    match_id__in=all_match_ids,
                    available=True,
                    captured_at__lt=F("kickoff"),
                    source_updated_at__lt=F("kickoff"),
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
            row["id"]: row
            for row in (
                Match.objects
                .filter(
                    id__in=all_match_ids,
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

        eligible_by_line = {}

        selected_ids = set()

        for line, pairs in pairs_by_line.items():
            eligible = {}

            for pair in pairs:
                match_id = int(pair["match_id"])

                snapshot = snapshots.get(match_id)
                match = matches.get(match_id)

                if snapshot is None:
                    source_quality[
                        f"{line}_missing_valid_snapshot"
                    ] += 1
                    continue

                if match is None:
                    source_quality[
                        f"{line}_missing_final_score"
                    ] += 1
                    continue

                if (
                    snapshot["kickoff"].isoformat()
                    != pair["over"]["kickoff"]
                    or match["start_timestamp"]
                    != snapshot["kickoff"]
                ):
                    source_quality[
                        f"{line}_kickoff_mapping_mismatch"
                    ] += 1
                    continue

                eligible[match_id] = pair

                if any(
                    in_universe(
                        pair[side]["median_odds"],
                        "SHADOW",
                    )
                    for side in (
                        "over",
                        "under",
                    )
                ):
                    selected_ids.add(match_id)

            eligible_by_line[line] = eligible

        now = timezone.now()

        targets = build_post_holdout_targets(
            now
        )

        stats_by_match = load_complete_fp4a_stats(
            end=now
        )

        replay = replay_feature_rows(
            targets,
            selected_ids,
            RichStatsFeatureState(
                stats_by_match
            ),
        )

        missing_replay = (
            selected_ids - set(replay)
        )

        source_quality[
            "missing_replay_features"
        ] = len(missing_replay)

        replay_ids = sorted(
            selected_ids & set(replay)
        )

        if not replay_ids:
            raise CommandError(
                "No M14 matches with "
                "leakage-safe replay features"
            )

        fp3_x = np.asarray(
            [
                replay[mid][1]
                for mid in replay_ids
            ],
            dtype=float,
        )

        lambda_home, lambda_away = (
            predict_lambdas(
                m2,
                fp3_x,
            )
        )

        lambdas = {
            mid: (
                float(lambda_home[i]),
                float(lambda_away[i]),
            )
            for i, mid in enumerate(
                replay_ids
            )
        }

        replay_rows = [
            {
                "match_id": mid,
                "kickoff": (
                    replay[mid][0]
                    .kickoff
                    .isoformat()
                ),
                "m2b_lambda_home": (
                    lambdas[mid][0]
                ),
                "m2b_lambda_away": (
                    lambdas[mid][1]
                ),
            }
            for mid in replay_ids
        ]

        all_validation_rows = []
        arena_reports = {}
        model_files = []

        for line in TARGET_LINES:
            candidates = []

            eligible = eligible_by_line[line]

            for match_id in sorted(
                set(eligible) & set(lambdas)
            ):
                target = replay[match_id][0]

                lh, la = lambdas[match_id]

                actual = total_result(
                    target.home_score,
                    target.away_score,
                    line,
                )

                pair = eligible[match_id]

                for outcome, key in (
                    ("OVER", "over"),
                    ("UNDER", "under"),
                ):
                    source_row = pair[key]

                    odds = float(
                        source_row["median_odds"]
                    )

                    if not in_universe(
                        odds,
                        "SHADOW",
                    ):
                        continue

                    market_probability = (
                        pair[
                            "market_probability_over"
                        ]
                        if outcome == "OVER"
                        else pair[
                            "market_probability_under"
                        ]
                    )

                    m2_probability = (
                        poisson_total_probability(
                            lh,
                            la,
                            line,
                            outcome,
                        )
                    )

                    candidates.append(
                        {
                            "match_id": match_id,
                            "kickoff": (
                                target.kickoff
                                .isoformat()
                            ),
                            "local_date": local_day(
                                target.kickoff
                                .isoformat()
                            ),
                            "line": line,
                            "outcome": outcome,
                            "hit": int(
                                actual == outcome
                            ),
                            "median_odds": odds,
                            "best_odds": float(
                                source_row[
                                    "best_odds"
                                ]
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
                            "m2b_total_probability": float(
                                m2_probability
                            ),
                        }
                    )

            candidates.sort(
                key=lambda row: (
                    row["kickoff"],
                    row["match_id"],
                    0
                    if row["outcome"] == "OVER"
                    else 1,
                )
            )

            primary = [
                row
                for row in candidates
                if in_universe(
                    row["median_odds"],
                    "PRIMARY",
                )
            ]

            train = [
                row
                for row in primary
                if datetime.fromisoformat(
                    row["kickoff"]
                ) < CUTOFF
            ]

            validation = [
                row
                for row in primary
                if datetime.fromisoformat(
                    row["kickoff"]
                ) >= CUTOFF
            ]

            if not train or not validation:
                raise CommandError(
                    f"M14 line {line} "
                    "empty train/validation split"
                )

            train_matches = {
                row["match_id"]
                for row in train
            }

            validation_matches = {
                row["match_id"]
                for row in validation
            }

            if (
                train_matches
                & validation_matches
            ):
                raise CommandError(
                    f"M14 line {line} "
                    "train/validation match overlap"
                )

            model = fit_offset(
                train,
                line,
            )

            predictions = (
                model.predict_proba(
                    validation
                )
            )

            for row, probability in zip(
                validation,
                predictions,
            ):
                row["m14_probability"] = float(
                    probability
                )

                row["m14_ev"] = float(
                    probability
                    * row["median_odds"]
                    - 1.0
                )

            quality = quality_table(
                validation
            )

            delta = metric_delta(
                quality["M14"],
                quality["MARKET"],
            )

            primary_pass = (
                delta["logloss"] < 0.0
                and delta["brier"] < 0.0
            )

            outcome_calibration = {}

            for outcome in (
                "OVER",
                "UNDER",
            ):
                rows = [
                    row
                    for row in validation
                    if row["outcome"] == outcome
                ]

                outcome_calibration[
                    outcome
                ] = {
                    "n": len(rows),
                    "hit_rate": float(
                        np.mean(
                            [
                                row["hit"]
                                for row in rows
                            ]
                        )
                    ),
                    "market_mean": float(
                        np.mean(
                            [
                                row[
                                    "market_probability"
                                ]
                                for row in rows
                            ]
                        )
                    ),
                    "m2b_mean": float(
                        np.mean(
                            [
                                row[
                                    "m2b_total_probability"
                                ]
                                for row in rows
                            ]
                        )
                    ),
                    "m14_mean": float(
                        np.mean(
                            [
                                row[
                                    "m14_probability"
                                ]
                                for row in rows
                            ]
                        )
                    ),
                }

            policies = policy_report(
                validation,
                "m14_probability",
            )

            coefficients = [
                (name, float(value))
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

            line_key = f"{line:.1f}"

            arena_reports[line_key] = {
                "counts": {
                    "all_shadow_rows": len(
                        candidates
                    ),
                    "primary_rows": len(
                        primary
                    ),
                    "train_rows": len(train),
                    "validation_rows": len(
                        validation
                    ),
                    "train_matches": len(
                        train_matches
                    ),
                    "validation_matches": len(
                        validation_matches
                    ),
                },
                "optimizer": {
                    "success": (
                        model.optimizer_success
                    ),
                    "iterations": (
                        model.optimizer_iterations
                    ),
                    "objective": (
                        model.optimizer_objective
                    ),
                },
                "quality": quality,
                "delta_vs_market": delta,
                "primary_pass": (
                    primary_pass
                ),
                "outcome_calibration": (
                    outcome_calibration
                ),
                "policies": policies,
                "coefficients": (
                    coefficients[:10]
                ),
            }

            model_name = (
                f"m14_{str(line).replace('.', '')}_model.joblib"
            )

            joblib.dump(
                model,
                output / model_name,
            )

            model_files.append(
                model_name
            )

            all_validation_rows.extend(
                validation
            )

        all_validation_rows.sort(
            key=lambda row: (
                row["kickoff"],
                row["match_id"],
                row["line"],
                0
                if row["outcome"] == "OVER"
                else 1,
            )
        )

        report = {
            "experiment": (
                "totals_m14_v1"
            ),
            "warning": (
                "RETROSPECTIVE DEVELOPMENT "
                "/ NOT FRESH VALIDATION"
            ),
            "source": {
                "path": str(source),
                "sha256": sha256(source),
                "replay_matches": len(
                    replay_ids
                ),
                "selected_matches": len(
                    selected_ids
                ),
            },
            "cutoff": CUTOFF.isoformat(),
            "arenas": arena_reports,
            "data_quality": dict(
                source_quality
            ),
        }

        write_gzip_jsonl(
            output
            / "m14_replay_features.jsonl.gz",
            replay_rows,
        )

        write_gzip_jsonl(
            output
            / "m14_validation_predictions.jsonl.gz",
            all_validation_rows,
        )

        report_path = (
            output
            / "m14_time_validation.json"
        )

        report_path.write_text(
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
            / "m14_time_validation.txt"
        ).write_text(
            text,
            encoding="utf-8",
        )

        artifact_names = (
            model_files
            + [
                "m14_replay_features.jsonl.gz",
                "m14_validation_predictions.jsonl.gz",
                "m14_time_validation.json",
                "m14_time_validation.txt",
            ]
        )

        manifest = {
            "experiment": (
                "totals_m14_v1"
            ),
            "markets": [
                "TOTAL_GOALS_1.5",
                "TOTAL_GOALS_2.5",
                "TOTAL_GOALS_3.5",
            ],
            "independent_line_models": True,
            "source_inventory_path": str(
                source
            ),
            "source_inventory_sha256": (
                sha256(source)
            ),
            "source_audit_manifest_sha256": (
                sha256(
                    audit_manifest_path
                )
            ),
            "m2b_artifact": m2info,
            "candidate_freeze_sha256": (
                freeze_hash
            ),
            "feature_names": list(
                M14_FEATURES
            ),
            "cutoff": CUTOFF.isoformat(),
            "market_representative_price": (
                "median bookmaker odds"
            ),
            "market_probability": (
                "two-way normalized no-vig"
            ),
            "market_logit_coefficient": (
                1.0
            ),
            "l2_lambda": 1.0,
            "random_split": False,
            "hyperparameter_search": False,
            "threshold_search": False,
            "uses_market_data": True,
            "warning": report["warning"],
            "data_quality": dict(
                source_quality
            ),
            "artifacts_sha256": {
                name: sha256(
                    output / name
                )
                for name in artifact_names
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

        self.stdout.write(text)
