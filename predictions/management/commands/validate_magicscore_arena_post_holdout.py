"""First frozen post-holdout Arena validation with real pre-match odds."""

import gzip
import hashlib
import json
import math
import os
from pathlib import Path

import joblib
import numpy as np

from django.core.management.base import BaseCommand, CommandError
from django.db.models import F
from django.utils import timezone

from predictions.models import ApiFootballOddsSnapshot
from predictions.management.commands.report_magicscore_v091 import (
    _predicted_outcome_median_odds,
)
from predictions.services.model_arena.config import (
    ARCHIVE_HOLDOUT_END,
    ARENA_VERSION,
)
from predictions.services.model_arena.post_holdout import (
    build_post_holdout_targets,
)
from predictions.services.model_arena.metrics import (
    summarize_predictions,
    validate_probability_vector,
)
from predictions.services.model_arena.replay import iter_kickoff_batches
from predictions.services.model_arena.models.context_features import (
    ContextFeatureState,
    FEATURE_NAMES,
)
from predictions.services.model_arena.models.poisson_context import (
    lambdas_to_probabilities,
    predict_lambdas,
)
from predictions.services.model_arena.models.direct_hgb_context import (
    predict_probabilities as predict_m3b,
)
from predictions.services.model_arena.models.two_stage import (
    predict_probabilities as predict_m4,
)


TIERS = {
    "CORE_090": 0.90,
    "ELITE_092": 0.92,
    "MAGIC_094": 0.94,
}

OUTCOME_KEYS = {
    0: "H",
    1: "D",
    2: "A",
}


def sha256(path):
    digest = hashlib.sha256()

    with path.open("rb") as stream:
        for chunk in iter(
            lambda: stream.read(1024 * 1024),
            b"",
        ):
            digest.update(chunk)

    return digest.hexdigest()


def atomic_json(path, payload):
    temporary = path.with_name(
        "." + path.name + ".tmp"
    )

    temporary.write_text(
        json.dumps(
            payload,
            indent=2,
            sort_keys=True,
        )
        + "\n"
    )

    os.replace(
        temporary,
        path,
    )


def load_verified(model_path, manifest_path):
    if not model_path.exists():
        raise CommandError(
            f"Missing model: {model_path}"
        )

    if not manifest_path.exists():
        raise CommandError(
            f"Missing manifest: {manifest_path}"
        )

    manifest = json.loads(
        manifest_path.read_text()
    )

    actual = sha256(model_path)
    expected = manifest.get(
        "model_sha256"
    )

    if actual != expected:
        raise CommandError(
            f"Artifact hash mismatch: {model_path}"
        )

    return joblib.load(
        model_path
    )


def wilson(correct, n):
    if not n:
        return None

    z = 1.959963984540054
    p = correct / n

    denominator = (
        1.0
        + z * z / n
    )

    centre = (
        p
        + z * z / (2.0 * n)
    )

    margin = (
        z
        * math.sqrt(
            (
                p * (1.0 - p)
                + z * z / (4.0 * n)
            )
            / n
        )
    )

    low = (
        centre - margin
    ) / denominator

    high = (
        centre + margin
    ) / denominator

    return (
        max(0.0, low),
        min(1.0, high),
    )


def build_post_holdout_features(
    targets,
    evaluation_start,
    as_of,
):
    state = ContextFeatureState()

    evaluation_targets = []
    evaluation_features = []

    for _, batch in iter_kickoff_batches(
        targets
    ):
        prepared = []

        # All features for a kickoff are calculated
        # before ANY result at that kickoff enters state.
        for target in batch:
            if (
                evaluation_start
                <= target.kickoff
                < as_of
            ):
                prepared.append(
                    (
                        target,
                        state.build(target),
                    )
                )

        for target, features in prepared:
            evaluation_targets.append(
                target
            )
            evaluation_features.append(
                features
            )

        # Historical state advances only after the
        # complete same-kickoff feature batch.
        for target in batch:
            state.update(target)

    return (
        evaluation_targets,
        np.asarray(
            evaluation_features,
            dtype=float,
        ),
    )


def model_metrics(
    targets,
    probabilities,
):
    rows = []

    for target, probability in zip(
        targets,
        probabilities,
    ):
        probability = (
            validate_probability_vector(
                probability
            )
        )

        rows.append(
            {
                "outcome": target.outcome,
                "probabilities": probability,
            }
        )

    return summarize_predictions(
        rows
    )


def tier_rows(
    targets,
    p2,
    p3,
    threshold,
):
    selected = []

    for target, a, b in zip(
        targets,
        p2,
        p3,
    ):
        pred_a = int(
            np.argmax(a)
        )

        pred_b = int(
            np.argmax(b)
        )

        if pred_a != pred_b:
            continue

        conf_a = float(
            np.max(a)
        )

        conf_b = float(
            np.max(b)
        )

        if min(
            conf_a,
            conf_b,
        ) < threshold:
            continue

        consensus_probability = (
            float(
                a[pred_a]
                + b[pred_b]
            )
            / 2.0
        )

        selected.append(
            {
                "match_id": (
                    target.match_id
                ),
                "kickoff": (
                    target.kickoff
                ),
                "actual": (
                    target.outcome
                ),
                "pred": pred_a,
                "min_confidence": (
                    min(
                        conf_a,
                        conf_b,
                    )
                ),
                "consensus_probability": (
                    consensus_probability
                ),
            }
        )

    return selected


def summarize_selection(rows):
    if not rows:
        return {
            "n": 0,
            "correct": 0,
            "accuracy": None,
            "ci95": None,
        }

    correct = sum(
        row["pred"]
        == row["actual"]
        for row in rows
    )

    interval = wilson(
        correct,
        len(rows),
    )

    return {
        "n": len(rows),
        "correct": correct,
        "errors": (
            len(rows) - correct
        ),
        "accuracy": (
            correct / len(rows)
        ),
        "ci95": (
            list(interval)
            if interval
            else None
        ),
    }


def summarize_priced(rows):
    if not rows:
        return {
            "n": 0,
            "accuracy": None,
            "ci95": None,
            "mean_odds": None,
            "median_odds": None,
            "flat_roi_proxy": None,
        }

    correct = sum(
        row["correct"]
        for row in rows
    )

    odds = np.asarray(
        [
            row["odds"]
            for row in rows
        ],
        dtype=float,
    )

    profit = np.asarray(
        [
            (
                row["odds"] - 1.0
                if row["correct"]
                else -1.0
            )
            for row in rows
        ],
        dtype=float,
    )

    interval = wilson(
        correct,
        len(rows),
    )

    return {
        "n": len(rows),
        "correct": correct,
        "errors": (
            len(rows) - correct
        ),
        "accuracy": (
            correct / len(rows)
        ),
        "ci95": (
            list(interval)
            if interval
            else None
        ),
        "mean_odds": float(
            np.mean(odds)
        ),
        "median_odds": float(
            np.median(odds)
        ),
        "flat_roi_proxy": float(
            np.mean(profit)
        ),
    }


def pct(value):
    if value is None:
        return "n/a"

    return (
        f"{value * 100:.2f}%"
    )


def ci_text(ci):
    if not ci:
        return "n/a"

    return (
        f"{ci[0] * 100:.2f}"
        f"–"
        f"{ci[1] * 100:.2f}%"
    )


class Command(BaseCommand):
    help = (
        "Run first frozen post-holdout "
        "Arena validation with real "
        "pre-match API-Football odds."
    )

    def add_arguments(
        self,
        parser,
    ):
        parser.add_argument(
            "--arena-version",
            default=ARENA_VERSION,
        )

        parser.add_argument(
            "--output-root",
            default="artifacts/model_arena",
        )

    def handle(
        self,
        *args,
        **options,
    ):
        version = options[
            "arena_version"
        ]

        if version != ARENA_VERSION:
            raise CommandError(
                f"Unsupported Arena version: {version}"
            )

        root = (
            Path(
                options["output_root"]
            )
            .expanduser()
            .resolve()
            / version
        )

        json_path = (
            root
            / "post_holdout_validation_first.json"
        )

        text_path = (
            root
            / "post_holdout_validation_first.txt"
        )

        predictions_path = (
            root
            / (
                "post_holdout_validation_first_"
                "predictions.jsonl.gz"
            )
        )

        # This result is intentionally immutable.
        existing = [
            path
            for path in (
                json_path,
                text_path,
                predictions_path,
            )
            if path.exists()
        ]

        if existing:
            raise CommandError(
                "FIRST post-holdout validation "
                "already exists. Refusing to overwrite: "
                + ", ".join(
                    str(path)
                    for path in existing
                )
            )

        as_of = timezone.now()

        evaluation_start = (
            ARCHIVE_HOLDOUT_END
        )

        self.stdout.write(
            "Loading frozen Arena models..."
        )

        m2 = load_verified(
            root
            / "models"
            / "m2b_poisson_context"
            / "models.joblib",
            root
            / "models"
            / "m2b_poisson_context"
            / "manifest.json",
        )

        m3 = load_verified(
            root
            / "models"
            / "m3b_direct_hgb_context"
            / "model.joblib",
            root
            / "models"
            / "m3b_direct_hgb_context"
            / "manifest.json",
        )

        m4 = load_verified(
            root
            / "models"
            / "m4_two_stage"
            / "models.joblib",
            root
            / "models"
            / "m4_two_stage"
            / "manifest.json",
        )

        self.stdout.write(
            "Replaying football history "
            "chronologically..."
        )

        targets = (
            build_post_holdout_targets(
                as_of
            )
        )

        (
            evaluation_targets,
            evaluation_x,
        ) = build_post_holdout_features(
            targets,
            evaluation_start,
            as_of,
        )

        if not len(
            evaluation_targets
        ):
            raise CommandError(
                "No finished post-holdout targets"
            )

        if (
            evaluation_x.shape[1]
            != len(FEATURE_NAMES)
        ):
            raise CommandError(
                "FP3 width mismatch"
            )

        self.stdout.write(
            "Finished post-holdout targets: "
            f"{len(evaluation_targets)}"
        )

        self.stdout.write(
            "Predicting frozen M2b..."
        )

        (
            lambda_home,
            lambda_away,
        ) = predict_lambdas(
            m2,
            evaluation_x,
        )

        p2 = lambdas_to_probabilities(
            lambda_home,
            lambda_away,
        )

        self.stdout.write(
            "Predicting frozen M3b..."
        )

        p3 = predict_m3b(
            m3,
            evaluation_x,
        )

        self.stdout.write(
            "Predicting frozen M4..."
        )

        p4 = predict_m4(
            m4,
            evaluation_x,
        )

        metrics = {
            "M2b": model_metrics(
                evaluation_targets,
                p2,
            ),
            "M3b": model_metrics(
                evaluation_targets,
                p3,
            ),
            "M4": model_metrics(
                evaluation_targets,
                p4,
            ),
        }

        # ------------------------------------------------------
        # Reconstruct frozen tiers.
        # ------------------------------------------------------

        tiers = {}

        all_selected_ids = set()

        for tier_name, threshold in TIERS.items():
            rows = tier_rows(
                evaluation_targets,
                p2,
                p3,
                threshold,
            )

            tiers[tier_name] = {
                "threshold": threshold,
                "rows": rows,
                "selection": (
                    summarize_selection(
                        rows
                    )
                ),
            }

            all_selected_ids.update(
                row["match_id"]
                for row in rows
            )

        # ------------------------------------------------------
        # Strictly pre-match odds only.
        # ------------------------------------------------------

        self.stdout.write(
            "Loading strictly pre-match odds..."
        )

        odds_qs = (
            ApiFootballOddsSnapshot.objects
            .filter(
                snapshot_label="T24",
                match_id__in=all_selected_ids,
                available=True,
                captured_at__lt=F(
                    "kickoff"
                ),
                source_updated_at__lt=F(
                    "kickoff"
                ),
            )
            .order_by(
                "match_id",
                "-captured_at",
            )
        )

        odds_by_match = {}

        for snapshot in odds_qs.iterator(
            chunk_size=1000
        ):
            if (
                snapshot.match_id
                not in odds_by_match
            ):
                odds_by_match[
                    snapshot.match_id
                ] = snapshot

        # ------------------------------------------------------
        # Odds audit.
        # ------------------------------------------------------

        for tier_name in TIERS:
            tier = tiers[
                tier_name
            ]

            priced = []

            for row in tier["rows"]:
                snapshot = (
                    odds_by_match.get(
                        row["match_id"]
                    )
                )

                if snapshot is None:
                    continue

                outcome_key = (
                    OUTCOME_KEYS[
                        row["pred"]
                    ]
                )

                odds = (
                    _predicted_outcome_median_odds(
                        snapshot,
                        outcome_key,
                    )
                )

                if odds is None:
                    continue

                try:
                    odds = float(
                        odds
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

                priced.append(
                    {
                        **row,
                        "odds": odds,
                        "correct": (
                            row["pred"]
                            == row["actual"]
                        ),
                        "captured_at": (
                            snapshot.captured_at
                        ),
                        "source_updated_at": (
                            snapshot.source_updated_at
                        ),
                        "hours_to_kickoff": (
                            snapshot.hours_to_kickoff
                        ),
                    }
                )

            main = [
                row
                for row in priced
                if row["odds"] >= 1.40
            ]

            express = [
                row
                for row in priced
                if (
                    1.15
                    <= row["odds"]
                    < 1.40
                )
            ]

            low = [
                row
                for row in priced
                if row["odds"] < 1.15
            ]

            tier_n = (
                tier[
                    "selection"
                ]["n"]
            )

            tier["odds"] = {
                "available_n": (
                    len(priced)
                ),
                "coverage": (
                    len(priced)
                    / tier_n
                    if tier_n
                    else None
                ),
                "all_priced": (
                    summarize_priced(
                        priced
                    )
                ),
                "odds_gte_1_40": (
                    summarize_priced(
                        main
                    )
                ),
                "odds_1_15_1_39": (
                    summarize_priced(
                        express
                    )
                ),
                "odds_below_1_15": (
                    summarize_priced(
                        low
                    )
                ),
            }

        # ------------------------------------------------------
        # Persist exact prediction record.
        # ------------------------------------------------------

        with gzip.open(
            predictions_path,
            "wt",
            encoding="utf-8",
        ) as stream:

            for (
                target,
                a,
                b,
                c,
            ) in zip(
                evaluation_targets,
                p2,
                p3,
                p4,
            ):
                stream.write(
                    json.dumps(
                        {
                            "match_id": (
                                target.match_id
                            ),
                            "kickoff": (
                                target.kickoff.isoformat()
                            ),
                            "actual_outcome": (
                                target.outcome
                            ),
                            "m2b": [
                                float(x)
                                for x in a
                            ],
                            "m3b": [
                                float(x)
                                for x in b
                            ],
                            "m4": [
                                float(x)
                                for x in c
                            ],
                        },
                        sort_keys=True,
                    )
                    + "\n"
                )

        # Remove raw rows before JSON report.
        clean_tiers = {}

        for name, tier in tiers.items():
            clean_tiers[name] = {
                key: value
                for key, value
                in tier.items()
                if key != "rows"
            }

        report = {
            "label": (
                "FIRST FROZEN "
                "POST-HOLDOUT VALIDATION"
            ),
            "arena_version": version,
            "as_of": (
                as_of.isoformat()
            ),
            "evaluation_start": (
                evaluation_start.isoformat()
            ),
            "finished_target_count": (
                len(
                    evaluation_targets
                )
            ),
            "frozen_rules": {
                "consensus_models": [
                    "M2b",
                    "M3b",
                ],
                "thresholds": TIERS,
                "thresholds_modified_after_holdout": False,
                "m4_veto": False,
            },
            "odds_semantics": {
                "source": (
                    "API-Football"
                ),
                "price": (
                    "median bookmaker "
                    "Match Winner odds"
                ),
                "requires_available": True,
                "requires_captured_before_kickoff": True,
                "requires_source_updated_before_kickoff": True,
                "roi_note": (
                    "Flat ROI is a descriptive "
                    "median-price proxy, not a "
                    "single-bookmaker executable backtest."
                ),
            },
            "model_metrics": metrics,
            "tiers": clean_tiers,
        }

        atomic_json(
            json_path,
            report,
        )

        # ------------------------------------------------------
        # Human-readable report.
        # ------------------------------------------------------

        lines = [
            "=" * 110,
            (
                "MAGICSCORE MODEL ARENA — "
                "FIRST FROZEN POST-HOLDOUT VALIDATION"
            ),
            "=" * 110,
            "",
            (
                "Evaluation start: "
                f"{evaluation_start.isoformat()}"
            ),
            (
                "Frozen at:       "
                f"{as_of.isoformat()}"
            ),
            (
                "Finished matches: "
                f"{len(evaluation_targets)}"
            ),
            "",
            "MODEL PERFORMANCE",
            "-" * 110,
        ]

        for name in (
            "M2b",
            "M3b",
            "M4",
        ):
            m = metrics[name]

            lines.append(
                f"{name:4s} "
                f"ACC={m['accuracy']*100:6.2f}% "
                f"LL={m['multiclass_logloss']:.6f} "
                f"BR={m['multiclass_brier']:.6f} "
                f"DRAW_AUC={m['draw']['roc_auc']:.6f} "
                f"HA_AUC={m['home_away']['roc_auc']:.6f}"
            )

        lines.extend(
            [
                "",
                "FROZEN CONSENSUS TIERS",
                "-" * 110,
            ]
        )

        for tier_name in (
            "CORE_090",
            "ELITE_092",
            "MAGIC_094",
        ):
            tier = clean_tiers[
                tier_name
            ]

            selection = tier[
                "selection"
            ]

            lines.append(
                f"{tier_name:10s} "
                f"N={selection['n']:4d} "
                f"ACC={pct(selection['accuracy']):>7s} "
                f"95%CI={ci_text(selection['ci95'])}"
            )

        lines.extend(
            [
                "",
                "REAL PRE-MATCH ODDS",
                "-" * 110,
            ]
        )

        for tier_name in (
            "CORE_090",
            "ELITE_092",
            "MAGIC_094",
        ):
            odds = clean_tiers[
                tier_name
            ]["odds"]

            lines.append("")
            lines.append(
                tier_name
            )

            lines.append(
                "  odds available: "
                f"{odds['available_n']} "
                f"coverage="
                f"{pct(odds['coverage'])}"
            )

            for label, key in (
                (
                    "ALL PRICED",
                    "all_priced",
                ),
                (
                    "ODDS >=1.40",
                    "odds_gte_1_40",
                ),
                (
                    "ODDS 1.15-1.39",
                    "odds_1_15_1_39",
                ),
                (
                    "ODDS <1.15",
                    "odds_below_1_15",
                ),
            ):
                row = odds[
                    key
                ]

                if not row["n"]:
                    lines.append(
                        f"  {label:17s} N=0"
                    )
                    continue

                lines.append(
                    f"  {label:17s} "
                    f"N={row['n']:4d} "
                    f"ACC={row['accuracy']*100:6.2f}% "
                    f"CI={ci_text(row['ci95'])} "
                    f"AVG={row['mean_odds']:.3f} "
                    f"MED={row['median_odds']:.3f} "
                    f"ROI_PROXY="
                    f"{row['flat_roi_proxy']*100:+7.2f}%"
                )

        lines.extend(
            [
                "",
                (
                    "Thresholds 0.90 / 0.92 / 0.94 "
                    "were frozen before this evaluation."
                ),
                (
                    "M4 is monitored but is NOT used "
                    "as a selection veto."
                ),
                (
                    "Odds must satisfy both "
                    "captured_at < kickoff and "
                    "source_updated_at < kickoff."
                ),
            ]
        )

        text_path.write_text(
            "\n".join(lines)
            + "\n"
        )

        self.stdout.write("")
        self.stdout.write(
            "\n".join(lines)
        )

        self.stdout.write("")
        self.stdout.write(
            f"Frozen report: {text_path}"
        )
